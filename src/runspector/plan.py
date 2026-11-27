"""Proposals: a session the athlete has SEEN and can say yes to.

`propose` builds a session (pure, `planning.py`), writes it to
`~/.runspector/proposals/<id>.json` and returns the preview. Nothing reaches
Garmin. `apply` is the one function in this codebase that changes the
athlete's Garmin account - upload, schedule, push to the watch - and it runs
only after a human said yes: in the app that is a click on the proposal card,
in a Claude Code session it is the athlete's answer in the conversation. The
coach's unattended card runs cannot call it at all (`web/agent.py` passes
`--disallowedTools` for it, and the child server refuses through
`RUNSPECTOR_UNATTENDED` - configuration twice, not a promise in a prompt).

A proposal is a PACKAGE: `items` holds one session ("intervals for my 10 km")
or a whole week (`propose_week`), applied after ONE yes. `replaces` names
calendar entries the apply removes first - the readiness swap, an easy run in
place of the hard session the calendar had.

Three rules, each of them learned from something that went wrong:

* Read back what was written and compare it with what was meant. An upload
  that "succeeded" once carried a heart-rate target on the recovery jog; the
  only way to know is to ask Garmin what it stored.
* The app deletes nothing it did not create. `runcoach_workouts` is the
  record of what it created. Replacing a calendar entry UNSCHEDULES it - the
  workout stays in the athlete's library.
* **What the summary claims is read from what happened, never from the text
  of a warning.** Every step writes a flag on its item; `describe_result`
  reads the flags. The version that matched substrings told an athlete his
  hard session had been taken off the calendar in the same breath as the
  warning saying it had not.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import secrets
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from . import garmin, habits, logic, paths, planning
from .store import Store

log = logging.getLogger(__name__)

#: A proposal nobody applied for this long is stale: the readiness it was
#: built on is gone, and so is the week it was meant for.
TTL_DAYS = 7
#: The same window the sync mirrors; a scheduled day outside it would be
#: invisible on the Today tab until the window moves.
CALENDAR_WINDOW = (7, 14)
#: Warnings kept on a proposal. A resume APPENDS to the ones already there -
#: a mismatch found on Monday must not disappear because Tuesday's retry went
#: through - so the list needs an end.
MAX_WARNINGS = 40

#: Exception names that prove Garmin created nothing: it refused the request,
#: or the connection never carried one. Anything else - above all a read
#: timeout, where the request landed and the answer did not - leaves the claim
#: in place, because a retry is what would put the session on the watch twice.
#: Matched on the exception's NAME, not its class: the vendor library defines
#: its own hierarchy (`GarminConnectConnectionError` and friends inherit from
#: plain `Exception`, not from the builtin `ConnectionError`), and `requests`
#: has a third. A name is the one thing all three agree on.
#: `InvalidFileFormat` is in here because a rejected workout is a decision the
#: server made about the request, not a lost answer - nothing was created.
_CREATED_NOTHING_HINTS = ("ConnectionRefused", "ConnectionError", "NameResolution",
                          "ConnectTimeout", "TooManyRequests", "Authentication",
                          "Unauthorized", "Forbidden", "SSLError", "InvalidFileFormat",
                          "gaierror", "NewConnectionError")
#: Names that settle it at whatever level of the chain they appear: the request
#: never went out, or the server refused it.
_NOTHING_SENT = ("ConnectionRefused", "NameResolution", "gaierror", "ConnectTimeout",
                 "NewConnectionError", "SSLError", "TooManyRequests", "Authentication",
                 "Unauthorized", "Forbidden", "InvalidFileFormat")
#: urllib3 / http.client names for a line that broke after the request went out.
_LOST_AFTER_SENDING = {"ProtocolError", "RemoteDisconnected", "IncompleteRead",
                       "ChunkedEncodingError"}


#: The shape of a proposal id, in ONE place. It guards three entrances - the
#: MCP tool's parameter, the field a card run may write, and the HTTP route the
#: click uses - and a shape that only mostly agrees across three copies is a
#: path-traversal check with a hole in it.
PROPOSAL_ID_PATTERN = r"^p-[0-9]{8}-[0-9]{6}-[0-9a-f]{4}$"
#: Always `fullmatch`: `match` with `$` lets a trailing newline through.
PROPOSAL_ID_RE = re.compile(PROPOSAL_ID_PATTERN)


def _now() -> datetime:
    return datetime.now(UTC)


#: An HTTP status in the vendor's message ("API Error 502 - ...").
_STATUS_RE = re.compile(r"(?:API Error|HTTP)\s*\(?(\d{3})")
#: 4xx answers that do NOT prove a refusal: a 404 mid-write, a request timeout
#: and a conflict (which can mean "it exists already") say nothing either way.
_AMBIGUOUS_4XX = {404, 408, 409}


def _http_status(exc: BaseException) -> int | None:
    code = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(code, int):
        return code
    m = _STATUS_RE.search(str(exc))
    return int(m.group(1)) if m else None


def _why(exc: BaseException) -> str:
    """The reason in a warning: the guard's own words for a refusal it made,
    the exception class for anything else (a vendor message may hold ids)."""
    from .write_guard import Denied
    return f"refused: {exc}" if isinstance(exc, Denied) else type(exc).__name__


def _created_nothing(exc: BaseException, _depth: int = 0) -> bool:
    """`True` only when the failure PROVES Garmin created nothing.

    Read TOP-DOWN through the cause chain, and the first decisive level wins.
    garminconnect wraps `requests`, which wraps urllib3, which wraps the socket
    error, and only some levels say anything: a status, or a class whose name
    settles where the request got to. A level that says nothing (the vendor's
    "Connection error: ...", `MaxRetryError`) hands the question down.

    A status decides first: garminconnect raises `GarminConnectConnectionError`
    for every HTTP status of 400 and above except 404, so a 502 that followed a
    successful create carried the same class name as a refused connection - and
    read by name it released the claim and invited the second write. A 4xx is
    the server refusing the request; a 5xx says nothing about what came before.

    A connection that was never made (refused, unresolved, connect timeout, TLS)
    proves nothing was sent. A line that broke afterwards - reset, aborted,
    `RemoteDisconnected`, a read timeout - may follow a request Garmin read and
    filed, so it proves nothing.

    A `write_guard.Denied` is decisive: the guard raises it before the effect
    is attempted, or (conditional cancellation) when the provider declined to
    act - either way nothing changed on Garmin (R1-01A: it was read as an
    "unclear" network failure).

    A `write_guard.IncompleteReceipt` is decisive the other way: Garmin
    answered, but without the id of what it created - it may have acted
    (R2-01). Checked before anything else.

    A `write_guard.AmbiguousOutcome` ANYWHERE in the cause chain is decisive
    the same way (R3-01): the provider's answer to a cancellation was neither
    yes nor no, so no wrapper, message or nested cause makes it a no-op.
    Checked before anything else, the whole chain down."""
    from .write_guard import Denied, IncompleteReceipt
    if _depth == 0 and _ambiguous_in_chain(exc):
        return False
    if isinstance(exc, IncompleteReceipt):
        return False
    if isinstance(exc, Denied):
        return True
    status = _http_status(exc)
    if status is not None:
        return 400 <= status < 500 and status not in _AMBIGUOUS_4XX
    name = type(exc).__name__
    if isinstance(exc, ConnectionRefusedError) or any(h in name for h in _NOTHING_SENT):
        return True
    if ("ReadTimeout" in name or name in _LOST_AFTER_SENDING
            or isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError))):
        return False
    cause = exc.__cause__ or exc.__context__
    if cause is not None and cause is not exc and _depth < 8:
        return _created_nothing(cause, _depth + 1)
    # The bottom of the chain, and nothing decisive on the way down.
    if name == "Timeout" or isinstance(exc, TimeoutError):
        return False
    # The bare base class ("could not connect") keeps its verdict; its
    # subclasses were told apart above.
    if type(exc) is ConnectionError:
        return True
    if isinstance(exc, ConnectionError):
        return False
    return any(h in name for h in _CREATED_NOTHING_HINTS)


def _ambiguous_in_chain(exc: BaseException) -> bool:
    """True when `exc` or any cause/context below it is a
    `write_guard.AmbiguousOutcome` (R3-01)."""
    from .write_guard import AmbiguousOutcome
    seen: set[int] = set()
    todo: list[BaseException] = [exc]
    while todo and len(seen) < 32:
        e = todo.pop()
        if id(e) in seen:
            continue
        seen.add(id(e))
        if isinstance(e, AmbiguousOutcome):
            return True
        todo += [c for c in (e.__cause__, e.__context__) if c is not None]
    return False


def _cancel_unresolved(store: Store, r: dict) -> bool:
    """The cancellation of replaces entry `r` went out and its outcome is
    still open (`write_guard.cancellation_unresolved`, R3-01)."""
    try:
        return _write_guard.cancellation_unresolved(store, int(r["schedule_id"]))
    except (KeyError, TypeError, ValueError):
        return False


def _depends_on(p: dict, idx: int, entries: list[dict]) -> bool:
    """Session `idx` takes the place of one of `entries` (replaces entries):
    the one it was filed for (`for_item`), or one on its own day. A plain
    swap (`propose(..., replaces=...)`) records no relation, so each of its
    sessions may be what replaces the entry (R3-02)."""
    if not entries:
        return False
    if p.get("change") is not True:
        return True
    items = p.get("items") or []
    day = items[idx].get("day") if idx < len(items) else None
    return any(r.get("for_item") == idx or (day and r.get("day") == day) for r in entries)


def _replacement_groups(p: dict) -> list[list[dict]]:
    """R1-01A AF-02: the replaces entries of `p` grouped by the sessions that
    take their place (`_depends_on`, the relation the dependent decision
    uses): two entries are in one group when one session depends on both,
    and transitively. An entry no session depends on (a plain removal) is
    a group of its own. Read-only."""
    entries = list(p.get("replaces") or [])
    group = list(range(len(entries)))

    def root(i: int) -> int:
        while group[i] != i:
            i = group[i]
        return i
    for idx in range(len(p.get("items") or [])):
        deps = [j for j, r in enumerate(entries) if _depends_on(p, idx, [r])]
        for j in deps[1:]:
            group[root(j)] = root(deps[0])
    out: dict[int, list[dict]] = {}
    for j, r in enumerate(entries):
        out.setdefault(root(j), []).append(r)
    return list(out.values())


def _removals_elsewhere(store: Store, proposal_id: str, days: set[str]) -> dict[str, list[dict]]:
    """R3-02 (Owner decision, Option A, as narrowed by the R3 final review
    F-2/F-3): the calendar entries that OTHER proposals take off on `days`
    and that are not confirmed off although their removal WAS ATTEMPTED -
    refused, failed or unsettled. `{day: [{proposal, schedule_id, title,
    state, day_source}]}`. A session another proposal adds on such a day
    waits for that removal, so splitting a replacement over two proposals is
    never proof of independence. A removal that was never approved or never
    tried holds nothing: a day with no attempted removal is independent.

    Two sources, deduplicated:
    - the proposal files: not undone; an entry put back by an undo
      (`restored`) is not a removal; "attempted" = a step changed the entry
      (`rev` > 0), its outcome is unclear/unsettled, or the writer ledger
      holds an `unschedule` event for it. R3 re-review N-3 (CTO decision):
      the proposal's TTL does not matter - such an entry holds until ITS day
      has passed (`_held_until_its_day`), and `cleanup` keeps the file until
      then, so the hold is date-bounded and never permanent;
    - the writer ledger (F-3), whatever became of the file and its TTL: every
      apply-side cancellation whose outcome is still unresolved
      (`write_guard.cancellation_unresolved`, never a proven no-op). Its day
      is the one Garmin's own row named in the event's evidence; failing
      that, the confirmed schedule receipt of that entry, then the app's
      record of the workout; failing all, every requested day (fail closed).
      `day_source` says which.

    NOT read-only: `read(..., store)` reconciles each file, which replays
    confirmed cancellations into the store (`_replay_confirmed_cancellations`)."""
    if not days:
        return {}
    ahead = paths.today().isoformat()
    out: dict[str, list[dict]] = {}
    seen: set[tuple[str, int | None]] = set()

    def add(day: str, entry: dict) -> None:
        try:
            key = (str(entry["proposal"]), int(entry["schedule_id"]))
        except (TypeError, ValueError):
            key = (str(entry["proposal"]), None)
        if (key, day) in seen:
            return
        seen.add((key, day))
        out.setdefault(day, []).append(entry)

    later = _last_schedule_of_workout(store, for_others=True)
    for f in sorted(paths.proposals_dir().glob("p-*.json")):
        if f.stem == proposal_id:
            continue
        d = read(f.stem, store)
        if not d or d.get("status") == "undone" or d.get("undone_at"):
            continue
        for r in d.get("replaces") or []:
            day = str(r.get("day") or "")
            if day not in days or day < ahead:
                continue
            # R4-01: one positive-evidence rule - only an ESTABLISHED removal
            # frees the day; an attempted one that ended removed=False holds
            # it as `NOT_REMOVED` until its day has passed (N-3).
            state = _hold_state(store, d["id"], r, own=False, tried=_tried(store, d["id"], r),
                                later=later)
            if state is None:
                continue                 # established, put back, or never tried
            entry = {"proposal": d["id"], "schedule_id": r.get("schedule_id"),
                     "title": r.get("title"), "day_source": "proposal", "state": state}
            if state == NOT_REMOVED:
                # RV4-13: its hold ends early only by an undo of that change.
                entry["undoable"] = can_be_undone(store, d)
            add(day, entry)
    for e in _unsettled_removals(store):
        if e["proposal"] == proposal_id:
            continue
        for day in ([e["day"]] if e["day"] else sorted(days)):
            if day in days:
                add(day, {"proposal": e["proposal"], "schedule_id": e["schedule_id"],
                          "title": e["title"], "day_source": e["day_source"],
                          "state": "unsettled"})
    return out


def _tried(store: Store | None, proposal_id: str, r: dict) -> bool:
    """The writer ledger holds an apply-side `unschedule` of this proposal for
    replaces entry `r`, any outcome. Read-only."""
    if store is None:
        return False
    try:
        return (str(proposal_id), int(r.get("schedule_id"))) in _unschedule_attempts(store)
    except (TypeError, ValueError):
        return False


def _own_cancel_unproven(store: Store, proposal_id: str, schedule_id: int) -> bool:
    """R1-01A AJ-05, read-only: this proposal sent an apply-side cancellation
    of `schedule_id` whose outcome is `unknown` and not a `Denied` - a
    class-name hint included. It may have taken the entry off."""
    for e in _ledger_rows(store, "proposal=? AND action='apply' AND operation='unschedule' "
                                 "AND outcome='unknown'", (str(proposal_id),)):
        try:
            if int(e["evidence"]["schedule_id"]) != int(schedule_id):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        f = e["evidence"].get("failure")
        if not (isinstance(f, dict) and f.get("class") == "Denied"):
            return True
    return False


def _unschedule_attempts(store: Store) -> set[tuple[str, int]]:
    """`(proposal, schedule id)` of every apply-side `unschedule` writer event,
    any outcome: the removal was attempted. Read-only."""
    out = set()
    for r in _ledger_rows(store, "operation='unschedule' AND action='apply'"):
        try:
            out.add((str(r["proposal"]), int(r["evidence"]["schedule_id"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _unsettled_removals(store: Store) -> list[dict]:
    """R3 final review F-3: every apply-side cancellation whose outcome is
    still unresolved in the writer ledger (`write_guard.cancellation_unresolved`
    - an 'unknown' event, not superseded, not a proven no-op), from the
    ledger alone: `[{proposal, schedule_id, title, day, day_source}]`. `day`
    is None when no source names it (the caller fails closed). Read-only."""
    latest: dict[int, dict] = {}
    for r in _ledger_rows(store, "operation='unschedule' AND action='apply' AND outcome='unknown'"):
        try:
            latest[int(r["evidence"]["schedule_id"])] = r
        except (KeyError, TypeError, ValueError):
            continue
    if not latest:
        return []
    receipts: dict[tuple[int, int], str] = {}
    for r in _ledger_rows(store, "operation='schedule' AND outcome='confirmed'"):
        try:
            receipts[(int(r["evidence"]["provider_schedule_id"]),
                      int(r["evidence"]["workout_id"]))] = str(r["evidence"]["day"])[:10]
        except (KeyError, TypeError, ValueError):
            continue
    records = {w["workout_id"]: w for w in store.own_workouts()}
    out = []
    for sid, r in latest.items():
        if not _write_guard.cancellation_unresolved(store, sid):
            continue
        ev = r["evidence"]
        remote = ev.get("remote") if isinstance(ev.get("remote"), dict) else {}
        day, source = str(remote.get("date") or "")[:10], "Garmin's calendar row"
        try:
            wid = int(ev.get("workout_id"))
        except (TypeError, ValueError):
            wid = None
        if not _is_iso_day(day):
            day, source = receipts.get((sid, wid), ""), "the schedule receipt"
        if not _is_iso_day(day):
            rec = records.get(wid) or {}
            day, source = str(rec.get("scheduled_day") or "")[:10], "the app's workout record"
        if not _is_iso_day(day):
            day, source = None, "no source names the day - every day held"
        out.append({"proposal": str(r["proposal"]), "schedule_id": sid,
                    "title": remote.get("title") or (records.get(wid) or {}).get("name")
                    or "a calendar entry",
                    "day": day, "day_source": source})
    return out


def _is_iso_day(day) -> bool:
    try:
        date.fromisoformat(str(day))
    except ValueError:
        return False
    return True


def foreign_dependencies(store: Store | None, p: dict) -> dict[str, list[dict]]:
    """R3 final review F-2: at FILING time, the removals of other proposals
    that a session of `p` would wait for (`_removals_elsewhere`), by day -
    disclosed in the preview and the change lines before anyone approves."""
    if store is None:
        return {}
    days = {str(it.get("day")) for it in p.get("items") or [] if it.get("day")}
    return _removals_elsewhere(store, p.get("id") or "", days)


def dependency_lines(p: dict) -> list[str]:
    """What the approval says about order (R3-02, Owner decision 4): each
    session that takes the place of an entry goes on Garmin only once that
    entry is CONFIRMED off; if it does not come off, the session is not put
    on. Never a promise that it is added regardless."""
    replaces = p.get("replaces") or []
    out = []
    for i, it in enumerate(p.get("items") or []):
        out += [f"{it['day']} \"{(it.get('spec') or {}).get('name') or 'Session'}\" "
                + foreign_wait_words(o, it["day"]) for o in it.get("foreign_deps") or []]
        deps = [r for r in replaces if _depends_on(p, i, [r])]
        if not deps:
            continue
        name = (it.get("spec") or {}).get("name") or "Session"
        out.append(f"{it['day']} \"{name}\" goes on Garmin only after "
                   + ", ".join(f"\"{r.get('title') or '?'}\" ({r.get('day')})" for r in deps)
                   + " is confirmed off - if it does not come off, this session is not put on")
    return out


def foreign_wait_words(o: dict, day: str) -> str:
    """F-2: the one wording, for the preview, the change lines and the card."""
    return (f"waits until \"{o.get('title') or '?'}\" ({o.get('day') or day}, other proposal) "
            f"is confirmed off - not added otherwise")


def _path(proposal_id: str) -> Path:
    if not isinstance(proposal_id, str) or not PROPOSAL_ID_RE.fullmatch(proposal_id):
        raise ValueError(f"not a proposal id: {proposal_id!r}")
    return paths.contained(paths.proposals_dir(), f"{proposal_id}.json")


def new_id() -> str:
    return f"p-{_now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"


def read(proposal_id: str, store: Store | None = None) -> dict | None:
    """The proposal as it stands. WITH a store, reconciled against the claim
    table first - and every surface that reports on proposals passes one.

    Without it, a process that died between recording an upload and saving the
    file leaves a proposal that still reads "open": the card offers to write a
    session that is already on Garmin, and `runspector doctor` answers "0 applied
    only in part" about exactly the state it exists to find."""
    if not PROPOSAL_ID_RE.fullmatch(proposal_id):
        return None
    d = paths.read_json(_path(proposal_id))
    # A file that parses but is not a proposal is not a proposal. `_finish`
    # used to be able to write a stub, and one of those reaching the page made
    # every `/api/state` a 500 - the whole dashboard, not just that card.
    if not isinstance(d, dict) or not isinstance(d.get("items"), list):
        return None
    # Empty only as the athlete's change that takes a session off.
    if not d["items"] and not (d.get("change") is True and isinstance(d.get("replaces"), list)
                               and d["replaces"]):
        return None
    return _reconcile(store, d) if store is not None else d


def open_proposals(store: Store | None = None) -> list[dict]:
    """Newest first, unapplied, not expired - reconciled when a store is given,
    so one that was applied but never saved does not count as waiting."""
    cutoff = (_now() - timedelta(days=TTL_DAYS)).isoformat(timespec="seconds")
    out = []
    for f in sorted(paths.proposals_dir().glob("p-*.json"), reverse=True):
        d = read(f.stem, store)
        if d and d.get("status") == "open" and d.get("created", "") >= cutoff:
            out.append(d)
    return out


def changes_on_calendar(store: Store, *, filed_by: str = "athlete", limit: int = 3) -> list[dict]:
    """The athlete's changes to the week that are on the calendar now -
    something placed, or something taken off and not put back - newest first.
    The week strip shows them with their undo, so a change outlives the panel
    it was made in (review: closed or reloaded, its undo was gone).

    R3 re-review N-4: also every change whose file `cleanup` keeps past the
    TTL (`_unsettled_file`, `_held_until_its_day`), with `kept_days` naming
    the days it still concerns - the surface that makes the kept file seen."""
    cutoff = (_now() - timedelta(days=TTL_DAYS)).isoformat(timespec="seconds")
    out = []
    for f in sorted(paths.proposals_dir().glob("p-*.json"), reverse=True):
        d = read(f.stem, store)
        if not d or d.get("change") is not True or d.get("filed_by", "athlete") != filed_by:
            continue
        # R3 re-review N-4: a file `cleanup` keeps past the TTL - an unsettled
        # cancellation or put-back, or an attempted removal whose day has not
        # passed - stays in view, its day named, for as long as it is kept.
        kept = _unsettled_file(store, d) or _held_until_its_day(store, d)
        if str(d.get("created") or "") < cutoff and not kept:
            continue
        ahead = paths.today().isoformat()
        if not kept and not any(str(x.get("day") or "") >= ahead
                                for x in d["items"] + list(d.get("replaces") or [])):
            continue                     # all in the past: nothing to undo there (round 2)
        # Moved on by a later change, or its new day has had its day: its undo
        # would put the old day back beside the session (iter). A kept file
        # stays in view regardless (R3 final review L-1); undo keeps its own
        # preflight refusals.
        if not kept and any(it.get("taken_off_by") or (it.get("schedule_id") and str(it.get("day")) < ahead)
                            for it in d["items"]):
            continue
        # R1-01A review J3: and while an undo is not complete - a day may
        # still hold a session of it, so the change stays in view.
        if kept:
            d["kept_days"] = sorted({str(x) for x in d.get("uncertain_days") or []}
                                    | {str(r.get("day")) for r in _attempted_entries(store, d)
                                       if r.get("day")})
        if kept or any(it.get("schedule_id") for it in d["items"]) or d.get("uncertain_days") or any(
                (r.get("removed") and not r.get("restored")) or r.get("unclear")
                for r in d.get("replaces") or []):
            out.append(d)
        if len(out) >= limit:
            break
    return out


def cleanup(store: Store | None = None) -> int:
    from .write_guard import lock_for
    with lock_for(paths.db_path()):
        return _cleanup_locked(store)

def _cleanup_locked(store: Store | None = None) -> int:
    """Forget proposals older than the TTL - applied ones too: what they put on
    Garmin is recorded in `runcoach_workouts` and `proposal_items`, which are
    not swept. Only the preview and the card's button go.

    R3 final review F-3: never one that still carries an unsettled
    cancellation or put-back (`_unsettled_file`) - its file is what names the
    entry and the day to the athlete and the operator: `changes_on_calendar`
    lists every kept file with `kept_days` (R3 re-review N-4). N-3: nor one
    whose attempted, not-confirmed removal is on a day that has not passed
    (`_held_until_its_day`); after that day it may go."""
    cutoff = (_now() - timedelta(days=TTL_DAYS)).isoformat(timespec="seconds")
    n = 0
    for f in paths.proposals_dir().glob("p-*.json"):
        d = paths.read_json(f)
        if isinstance(d, dict) and d.get("created", "") < cutoff and not _unsettled_file(store, d) \
                and not _held_until_its_day(store, d):
            f.unlink(missing_ok=True)
            n += 1
    return n


def _attempted_entries(store: Store | None, d: dict) -> list[dict]:
    """The replaces entries of `d` whose removal was attempted and is not
    confirmed off and not put back: a step changed it (`rev` > 0), its outcome
    is unclear/unsettled, or (with a store) the writer ledger holds an
    `unschedule` event for it. Read-only."""
    later = _last_schedule_of_workout(store) if store is not None else {}
    return [r for r in d.get("replaces") or [] if isinstance(r, dict) and _hold_state(
        store, str(d.get("id")), r, own=False, tried=_tried(store, str(d.get("id")), r),
        later=later) is not None]


def _held_until_its_day(store: Store | None, d: dict) -> bool:
    """R3 re-review N-3 (CTO decision): a proposal not undone that still has an
    attempted removal - refused or failed, not confirmed off - on a day that
    has not passed. It holds same-day additions of other proposals until that
    day, whatever its TTL, and `cleanup` keeps its file until then. Read-only."""
    if d.get("status") == "undone" or d.get("undone_at"):
        return False
    ahead = paths.today().isoformat()
    return any(str(r.get("day") or "") >= ahead for r in _attempted_entries(store, d))


def _unsettled_file(store: Store | None, d: dict) -> bool:
    """The proposal still carries a cancellation or a put-back whose outcome is
    open: in the file itself, or (with a store) in the writer ledger and the
    restore claim - or (RV4-01) a scheduling claim `sending`/`unknown` with no
    `schedule` writer event, whose day only this file records. Read-only."""
    reps = [r for r in d.get("replaces") or [] if isinstance(r, dict)]
    if d.get("put_back_unresolved") or any(
            r.get("cancel_unresolved") or r.get("unclear") or r.get("restored") == "unknown"
            for r in reps):
        return True
    if store is None or not isinstance(d.get("id"), str):
        return False
    ids = [r.get("schedule_id") for r in reps] + [
        it.get("schedule_id") for it in d.get("items") or [] if isinstance(it, dict)]
    ids += [ev.get("schedule_id") for action, op, ev in _write_guard.uncertain_effects(store, d["id"])
            if op == "unschedule"]
    return any(_write_guard.cancellation_unresolved(store, sid) for sid in ids if sid) \
        or _put_back_unresolved(store, d["id"]) or _eventless_schedule_claim(store, d)


#: Fixed, not `strftime("%a")`: the preview must not change with the locale.
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _item(day: date, spec: planning.SessionSpec) -> dict:
    return {"day": day.isoformat(), "spec": planning.to_json(spec),
            "preview": planning.describe(spec),
            # Filled by `apply`, one per step of the write. `None` means "not
            # attempted"; these are what `describe_result` reports.
            "workout_id": None, "schedule_id": None, "pushed": None, "verified": None}


def _file(items: list[dict], *, replaces: list[dict], assumptions: list[str], zones: dict,
          calendar: list[str] | None = None, notes: list[str] | None = None,
          store: Store | None = None, filed_by: str | None = None) -> dict:
    from .write_guard import lock_for
    with lock_for(store.path if store is not None else paths.db_path()):
        return _file_locked(items,replaces=replaces,assumptions=assumptions,zones=zones,
                            calendar=calendar,notes=notes,store=store,filed_by=filed_by)


def _file_locked(items: list[dict], *, replaces: list[dict], assumptions: list[str], zones: dict,
          calendar: list[str] | None = None, notes: list[str] | None = None,
          store: Store | None = None, filed_by: str | None = None) -> dict:
    """Write a proposal - one session or a week's package - and return it.
    `items` is the truth; `day`/`days`/`preview` at the top summarise it for
    the card. `notes` makes it the athlete's change to the week
    (`propose_change`): every session dated, the coach's word on it kept with
    it - and it may hold nothing to upload, only a session to take off."""
    # A package names each session's day: the athlete is asked for ONE yes to
    # the whole week, and "4 sessions, 2026-09-22 onwards" is not a week anyone
    # can agree to. A single session carries its day in "planned for ...".
    def dated(day: str) -> str:
        return f"{WEEKDAYS[date.fromisoformat(day).weekday()]} {day}"

    if len(items) > 1 or (items and notes is not None):
        preview = "\n\n".join(f"{dated(it['day'])}: {it['preview']}" for it in items)
    else:
        preview = items[0]["preview"] if items else ""
    if replaces and items:
        preview += "\n\nreplaces on the calendar: " + "; ".join(
            f"{r['day']} \"{r['title'] or '?'}\" (schedule {r['schedule_id']})" for r in replaces)
    elif replaces:
        preview = "Takes off the calendar: " + "; ".join(
            f"{dated(r['day'])} \"{r['title'] or '?'}\" (schedule {r['schedule_id']})"
            for r in replaces)
    if calendar:
        preview += "\n" + "\n".join(f"  calendar: {c}" for c in calendar)
    if assumptions:
        preview += "\n" + "\n".join(f"  assumption: {a}" for a in assumptions)
    if notes:
        preview += "\n" + "\n".join(f"  coach: {n}" for n in notes)
    proposal = {
        "id": new_id(),
        "created": _now().isoformat(timespec="seconds"),
        "day": items[0]["day"] if items else replaces[0]["day"], "days": len(items),
        "items": items, "replaces": replaces,
        "preview": preview,
        "zones_as_of": zones.get("as_of_day"),
        "status": "open", "applied_at": None, "warnings": [],
    }
    if notes is not None:
        proposal["change"], proposal["notes"] = True, list(notes)
    if filed_by is not None:
        # R1-01A AJ-01 (two-write review): in the proposal's ONE write - a
        # second write after it could die and leave a coach's change filed
        # as the athlete's own.
        proposal["filed_by"] = filed_by
    # R3 final review F-2: a session added on a day where another proposal's
    # attempted removal is not confirmed off waits for it - said before the
    # approval, not discovered at apply time.
    for day, others in foreign_dependencies(store, proposal).items():
        for it in items:
            if it.get("day") == day:
                it["foreign_deps"] = [{"proposal": o["proposal"], "schedule_id": o["schedule_id"],
                                       "title": o.get("title"), "day": day, "state": o["state"]}
                                      for o in others]
    deps = dependency_lines(proposal)
    if deps:
        proposal["preview"] += "\n" + "\n".join(f"  depends: {d}" for d in deps)
    if store is not None:
        from . import write_guard
        try:
            write_guard.seal(store, proposal)
        except write_guard.Denied as exc:
            proposal['authority_error'] = str(exc)
    cleanup(store)
    paths.write_authority_json(_path(proposal["id"]), proposal,
                               store.path if store is not None else None)
    return proposal


#: The claim index the CALENDAR step of a proposal takes, kept clear of the
#: session indices (0, 1, 2 …) so both can live in one table.
REPLACES_CLAIM_INDEX = -1
#: ...and the index space for "the SCHEDULING of session i", used when a resume
#: finishes a session that was uploaded but never got a day.
SCHEDULE_CLAIM_BASE = -1000
#: ...and for putting back, on undo, what the proposal's swap took off.
RESTORE_CLAIM_INDEX = -2

#: Per-item facts `apply` learns and `describe_result` reports. Merged onto the
#: file at the end, so a concurrent apply cannot erase them.
#: Why an undone proposal is not applied or undone again (R1-01A D4).
UNDONE_WORDS = ("this change was undone on {when} and is closed - it is not applied again. "
                "Ask for it again to get a new proposal to approve")

_ITEM_FACTS = ("workout_id", "schedule_id", "pushed", "verified", "upload_unknown",
               "schedule_unknown")


def _reconcile(store: Store, p: dict) -> dict:
    """Fill the proposal from the claim table, which is what actually reached
    Garmin. A proposal with an uploaded session is `applied`, whatever the file
    says - two applies writing the same file can otherwise lose each other's
    ids and leave a card offering to write a session that is already there."""
    claimed = store.proposal_items(p["id"])
    scheduled = {w["workout_id"]: w["schedule_id"] for w in store.own_workouts()}
    for idx, it in enumerate(p["items"]):
        if claimed.get(idx) and not it.get("workout_id"):
            it["workout_id"] = claimed[idx]
        # In BOTH directions for a workout the database knows: after an undo
        # the day is gone, and a merge that only ever fills in a missing value
        # would hand the stale one back from the file.
        if it.get("workout_id") in scheduled:
            it["schedule_id"] = scheduled[it["workout_id"]]
    if p.get("id"):
        _replay_confirmed_cancellations(store, p)
        _refresh_foreign_undoable(store, p)
        # R1-01A AI-01: recomputed on every reconciled read, never trusted
        # from the file - a confirmed placement the app's record lost.
        lost = _placed_unrecorded(store, p)
        for idx, it in enumerate(p["items"]):
            if idx in lost:
                it["placed_unrecorded"] = True
            else:
                it.pop("placed_unrecorded", None)
        _derive_item_evidence(store, p)
    # R1-01A review C/J: the days that may still hold a session of this
    # proposal unseen, for every surface that reads it (card, strip, route) -
    # recomputed on each reconciled read, never trusted from the file.
    days = _uncertain_days(store, p["id"], p) if p.get("id") else []
    if p.get("undone_at") and not days:
        # R1-01A D4: a confirmed, complete undo is terminal. Nothing the claims
        # or entries say afterwards makes the proposal executable again.
        # R1-01A R4-FA F3: accepted as terminal only while no unknown remains
        # for the proposal (an upload, a scheduling, a cancellation or a
        # put-back with an open outcome). A stored `undone` written on
        # cancellation evidence alone (an earlier build) with one open is
        # read as NOT terminal below - still closed to every write
        # (`undone_at`), its uncertain days and unknown sessions kept.
        p["status"] = "undone"
        p.pop("uncertain_days", None)
        p.pop("interrupted_undo", None)
        return p
    if days:
        p["uncertain_days"] = days
    else:
        p.pop("uncertain_days", None)
    # R1-01A R4-T3-notice: an unfinished undo (AJ-01, UNRESOLVED), derived
    # from the ledger on every reconciled read - transient, never saved.
    cut = interrupted_undo(store, p)
    if cut:
        p["interrupted_undo"] = cut
    else:
        p.pop("interrupted_undo", None)
    # R1-01A review O: and whether a put-back may have happened unseen, which
    # holds the replacement back (`_held_by_unclear_restore`).
    if p.get("id") and _put_back_unresolved(store, p["id"]):
        p["put_back_unresolved"] = True
    else:
        p.pop("put_back_unresolved", None)
    # R3-01: an entry whose cancellation went out with an open outcome - from
    # the writer ledger, so a crash before the file was saved still counts.
    for r in p.get("replaces") or []:
        if r.get("removed") is not True and _cancel_unresolved(store, r):
            r["cancel_unresolved"] = True
        else:
            r.pop("cancel_unresolved", None)
    if not p["items"]:
        # A change that only takes sessions off has nothing to upload: it is
        # applied while an entry it took off is off, and open again once undo
        # put them back - so it can be made again (review).
        if p.get("replaces"):
            # Only a put-back that HAPPENED reopens it: one that is unclear or
            # on a past day leaves it applied, never offered as if nothing
            # had been done (iter).
            p["status"] = "applied" if any(r.get("removed") and r.get("restored") is not True
                                           for r in p["replaces"]) else "open"
    elif any(it.get("workout_id") for it in p["items"]):
        # "applied" = this proposal has touched Garmin, which is what decides
        # whether a second apply may upload. Whether every session also got a
        # day is `pending_of`, and the card reads both.
        p["status"] = "applied"
    if p.get("undone_at") and p.get("status") == "undone":
        # R1-01A R4-FA F3: a stored `undone` with an open outcome is not
        # terminal - it touched Garmin; `undone_at` keeps it closed.
        p["status"] = "applied"
    return p


def item_effects(store: Store, p: dict, idx: int) -> dict:
    """R1-01A AJ-03/T5, PURE (reads only): the per-EFFECT facts of session
    `idx` of the (reconciled) proposal `p`, from the claims, the ordered
    writer ledger and the app's record - never from a flag in the file.
    An item's history is not one status: it can have a confirmed upload and
    an unknown scheduling, a placement a later cancellation superseded, or a
    put-back of its replaced entry blocked by another proposal.

    - `upload`: `confirmed` (a workout id from the claim/record), `unknown`
      (the upload claim is `sending`/`unknown`: the request may have been
      sent), or `none`.
    - `schedule`: `confirmed` (on record with its calendar id, or Garmin's
      confirmed receipt whose record was lost), `unknown` (the scheduling
      claim is `sending`/`unknown`, or the ledger holds an open scheduling of
      the workout), `superseded` (a confirmed scheduling of it was cancelled
      by a confirmed cancellation after it), or `none`.
    - `association`: `complete` (the record holds the calendar id), `lost`
      (Garmin confirmed it, the record lost the id - never inferred back),
      or `none`.
    - `cancelled_by`: the proposals whose CONFIRMED cancellation took it off
      after its last scheduling (ledger order).
    - `dependent`: whether placing it is `permitted`, `blocked` (a removal it
      depends on ended not removed) or `unresolved` (a removal or a put-back
      it depends on has no settled outcome)."""
    it = p["items"][idx]
    pid = p["id"]
    wid = it.get("workout_id")
    out = {"upload": "none", "schedule": "none", "association": "none", "cancelled_by": [],
           "dependent": "permitted"}
    if wid:
        out["upload"] = "confirmed"
    elif store.claim_state(pid, idx) in ("sending", "unknown"):
        out["upload"] = "unknown"
    if wid:
        rows = [e for e in _ledger_rows(store, "operation IN ('schedule','unschedule')")
                if str(e["evidence"].get("workout_id")) == str(wid)]
        last_sched = max((e["seq"] for e in rows if e["operation"] == "schedule"
                          and e["outcome"] == "confirmed"), default=None)
        if last_sched is not None:
            out["cancelled_by"] = sorted({e["proposal"] for e in rows
                                          if e["operation"] == "unschedule"
                                          and e["outcome"] == "confirmed"
                                          and e["seq"] > last_sched})
        if _is_placed(it):
            out["schedule"], out["association"] = "confirmed", "complete"
        elif it.get("placed_unrecorded"):
            out["schedule"], out["association"] = "confirmed", "lost"
        elif store.claim_state(pid, SCHEDULE_CLAIM_BASE - idx) in ("sending", "unknown") \
                or _open_scheduling_of(store, int(wid)):
            out["schedule"] = "unknown"
        elif out["cancelled_by"]:
            out["schedule"] = "superseded"
    held = [h for h in it.get("held_by") or [] if isinstance(h, dict)]
    if _refused(it, pid, p.get("stuck_by") or ()) or any(h.get("state") == NOT_REMOVED
                                                         for h in held):
        out["dependent"] = "blocked"
    elif held or _held_by_unclear_restore(p, idx):
        out["dependent"] = "unresolved"
    return out


def interrupted_undo(store: Store, p: dict) -> list[dict]:
    """R1-01A R4-T3-notice (AJ-01 / T3 stays UNRESOLVED): READ-ONLY. The
    sessions of `p` that an undo of `p` took off Garmin while `p` is still
    `applied` - the undo did not finish (its terminal save never landed, or
    it ended part way). Evidence, all existing: the LAST confirmed calendar
    event of the session's workout in the writer ledger is a confirmed
    `unschedule` written under an `undo` approval of this proposal, and the
    session is not placed now. Writes nothing; changes no decision of
    `apply` or `undo` - only what the surfaces say and offer."""
    if p.get("undone_at") or p.get("status") != "applied" or not p.get("id"):
        return []
    want = {int(it["workout_id"]): i for i, it in enumerate(p.get("items") or [])
            if isinstance(it.get("workout_id"), int) and not _is_placed(it)
            and not it.get("placed_unrecorded")}
    if not want:
        return []
    last: dict[int, dict] = {}
    for e in _ledger_rows(store, "operation IN ('schedule','unschedule') AND outcome='confirmed'"):
        try:
            wid = int(e["evidence"].get("workout_id"))
        except (TypeError, ValueError):
            continue
        if wid in want:
            last[wid] = e
    out = []
    for wid, idx in sorted(want.items(), key=lambda x: x[1]):
        e = last.get(wid)
        if e and e["operation"] == "unschedule" and e["action"] == "undo" \
                and e["proposal"] == p["id"]:
            it = p["items"][idx]
            out.append({"index": idx, "day": str(it.get("day") or "")[:10],
                        "name": str((it.get("spec") or {}).get("name") or "session")[:80],
                        "workout_id": wid})
    return out


def interrupted_undo_words(p: dict) -> str:
    """The one sentence every surface uses for `interrupted_undo` - names the
    sessions, gives no advice to write."""
    cut = [x for x in (p.get("interrupted_undo") or []) if isinstance(x, dict)]
    if not cut:
        return ""
    names = ", ".join(f"{x.get('day')} \"{x.get('name')}\"" for x in cut)
    return (f"An undo of this change did not finish: it took {names} off Garmin, and the "
            f"change was not closed (R1-01A AJ-01, an open finding). That is not a missing "
            f"session: it is not counted as missing and not offered again. Check Garmin "
            f"Connect.")


def _derive_item_evidence(store: Store, p: dict) -> None:
    """R1-01A AJ-03/T5: the flags every projection reads, from
    `item_effects` (claims and ledger) on every reconciled read - also when
    the process died before the proposal file recorded the step (a SIGKILL
    inside an upload or a scheduling leaves the claim `sending` and the event
    `unknown`, and no flag in the file). A flag is only ever ADDED here (fail
    closed); the facts themselves ride along as the transient `effects`,
    never saved (`_finish`)."""
    effects = []
    for idx, it in enumerate(p["items"]):
        e = item_effects(store, p, idx)
        effects.append(e)
        if e["upload"] == "unknown":
            it["upload_unknown"] = True
        if e["schedule"] == "unknown":
            it["schedule_unknown"] = True
    p["effects"] = effects


#: RV4-13: set while `_refresh_foreign_undoable` reads another proposal, so
#: that read does not refresh in turn (two changes can hold each other).
_REFRESHING = contextvars.ContextVar("plan_refreshing_undoable", default=False)


def _refresh_foreign_undoable(store: Store, p: dict) -> None:
    """RV4-13: a session held by ANOTHER proposal's `NOT_REMOVED` removal is
    pending only while that change can be undone (`can_be_undone`, the
    predicate `undo` itself uses). `p["stuck_by"]` names the holders whose
    hold an undo cannot end - it then lasts until the day has passed, so the
    session is refused (`_refused`). Re-evaluated on every reconciled read,
    so the card and `describe_result` follow the holder's current state (it
    may have placed something since, or been undone). The hold decision
    itself is the apply's, unchanged."""
    if _REFRESHING.get():
        return
    token = _REFRESHING.set(True)
    try:
        stuck: set[str] = set()
        for it in p.get("items") or []:
            for h in (it.get("held_by") or []) if isinstance(it, dict) else []:
                if not isinstance(h, dict) or h.get("state") != NOT_REMOVED \
                        or h.get("proposal") == p["id"]:
                    continue
                pid = str(h.get("proposal"))
                try:
                    other = read(pid, store)
                except ValueError:
                    other = None
                # Undone, or its file gone (kept until its day has passed,
                # N-3): that change holds the day no more - not stuck.
                if other is None or other.get("status") == "undone" or other.get("undone_at"):
                    continue
                if not can_be_undone(store, other):
                    stuck.add(pid)
        if stuck:
            p["stuck_by"] = sorted(stuck)
        else:
            p.pop("stuck_by", None)
    finally:
        _REFRESHING.reset(token)


def _ledger_rows(store: Store, where: str, args: tuple = ()) -> list:
    """`writer_events` rows (seq, proposal, action, operation, outcome,
    evidence as a dict) matching `where`, in ledger order. Read-only."""
    with store._conn() as c:
        if not c.execute("SELECT name FROM sqlite_master WHERE type='table' "
                         "AND name='writer_events'").fetchone():
            return []
        rows = list(c.execute("SELECT seq, proposal, action, operation, outcome, evidence "
                              f"FROM writer_events WHERE {where} ORDER BY seq", args))
    out = []
    for r in rows:
        try:
            ev = json.loads(r["evidence"] or "{}")
        except ValueError:
            ev = {}
        out.append({"seq": r["seq"], "proposal": r["proposal"], "action": r["action"],
                    "operation": r["operation"], "outcome": r["outcome"],
                    "evidence": ev if isinstance(ev, dict) else {}})
    return out


def _confirmed_cancellations(store: Store, proposal_id: str) -> list[tuple[str, int, int, int]]:
    """`(action, schedule id, workout id, seq)` of every CONFIRMED `unschedule`
    writer event of this proposal, in ledger order. Read-only."""
    out = []
    for r in _ledger_rows(store, "proposal=? AND operation='unschedule' AND outcome='confirmed'",
                          (proposal_id,)):
        try:
            ev = r["evidence"]
            out.append((r["action"], int(ev["schedule_id"]), int(ev["workout_id"]), int(r["seq"])))
        except (ValueError, TypeError, KeyError):
            continue
    return out


def _last_confirmed_schedule(store: Store) -> dict[tuple[int, int], int]:
    """R3 final review F-1: `{(schedule id, workout id): seq}` of the LATEST
    confirmed `schedule` writer event (a placement or a restoration, any
    proposal) that put that workout on the calendar under that id. Read-only."""
    out: dict[tuple[int, int], int] = {}
    for r in _ledger_rows(store, "operation='schedule' AND outcome='confirmed'"):
        try:
            key = (int(r["evidence"]["provider_schedule_id"]), int(r["evidence"]["workout_id"]))
        except (KeyError, TypeError, ValueError):
            continue
        out[key] = max(out.get(key, -1), int(r["seq"]))
    return out


def _last_schedule_of_workout(store: Store, *, for_others: bool = False) -> dict[int, int]:
    """`{workout id: seq}` of the LATEST `schedule` writer event (a placement
    or a restoration, any proposal) whose outcome is confirmed OR unknown -
    an unknown one may have put the workout on the calendar (R4-03, invariant
    B: loss of evidence never grants more). Read-only.

    `for_others` (R1-01A AF-04): for the hold on ANOTHER proposal's session
    (`_removals_elsewhere`) only, an event that provably scheduled nothing
    (`_scheduled_nothing`: a declined conditional put-back) is left out - the
    workout is provably still off, so it does not hold someone else's day.
    The proposal's own undo, apply and replay keep the strict rule (RV4-05:
    a new undo still does not put it back)."""
    out: dict[int, int] = {}
    for r in _ledger_rows(store, "operation='schedule' AND outcome IN ('confirmed','unknown')"):
        try:
            wid = int(r["evidence"]["workout_id"])
        except (KeyError, TypeError, ValueError):
            continue
        if for_others and _scheduled_nothing(r):
            continue
        out[wid] = max(out.get(wid, -1), int(r["seq"]))
    return out


def _scheduled_nothing(e: dict) -> bool:
    """R1-01A AF-04: an 'unknown' `schedule` writer event whose recorded
    failure PROVES nothing was scheduled - the provider declined the
    conditional scheduling with exactly `False` (`write_guard.effect` sets
    `nothing_sent` only for that). It put nothing on the calendar, so it is
    no placement for ANOTHER proposal's undo (R4-02) and does not hold
    another proposal's session (`_last_schedule_of_workout(for_others=True)`).
    Every other unknown event still counts. Read-only."""
    f = e["evidence"].get("failure") if isinstance(e.get("evidence"), dict) else None
    return e.get("outcome") == "unknown" and isinstance(f, dict) and f.get("nothing_sent") is True


def _removal_established(store: Store | None, proposal_id: str, r: dict,
                         later: dict[int, int] | None = None) -> bool:
    """R4-01, the ONE positive-evidence rule for "this replaced entry is off".
    True only when ALL hold:

    (a) the file says `removed is True`;
    (b) it is not put back, nor is a put-back pending or unknown (`restored`
        falsy - `"unknown"` is truthy);
    (c) the writer ledger holds a CONFIRMED apply-side `unschedule` of THIS
        proposal for exactly this (schedule id, workout id);
    (d) no `schedule` event of that workout, confirmed or unknown, any
        proposal, comes after it in the ledger (it may be back).

    Everything else is NOT established: removed False or None, a changed or
    missing identity, a skipped, refused, unknown or interrupted removal, no
    ledger event (fail closed), a ledger that contradicts the file. Read-only."""
    if store is None or r.get("removed") is not True or r.get("restored"):
        return False
    try:
        sid, wid = int(r["schedule_id"]), int(r["workout_id"])
    except (KeyError, TypeError, ValueError):
        return False
    off = [seq for action, s, w, seq in _confirmed_cancellations(store, proposal_id)
           if action == "apply" and s == sid and w == wid]
    if not off:
        return False
    later = _last_schedule_of_workout(store) if later is None else later
    return later.get(wid, -1) < max(off)


#: R4-01: a dependent whose required removal ended `removed=False` (the
#: calendar no longer held the approved target, the day was skipped, or it
#: went without our cancellation) can no longer be made as approved.
NOT_REMOVED = "not removed - file a new change"


def _hold_state(store: Store | None, proposal_id: str, r: dict, *, own: bool,
                tried: bool = False, later: dict[int, int] | None = None) -> str | None:
    """R4-01: why replaces entry `r` of `proposal_id` still holds a session
    that takes its place - "unsettled", "not confirmed off" or `NOT_REMOVED`
    - or None when its removal is established (`_removal_established`).

    `own`: the session belongs to the same proposal. For ANOTHER proposal's
    session (Option A), an entry put back by an undo is not a removal, and a
    removal never attempted holds nothing (F-2); "attempted" = a step changed
    the entry (`rev` > 0), its outcome is unclear, or `tried` (the ledger
    holds an `unschedule` for it). Read-only."""
    if not own and r.get("restored"):
        return None
    if not own and r.get("removed") is False and (r.get("withheld") or r.get("target_gone")) \
            and not tried and not r.get("unclear") and not r.get("cancel_unresolved"):
        # R1-01A AF-03 (and AF-02's withheld entries): this change wrote
        # nothing and asked nothing for it - its target was gone at the first
        # look, or it was never sent because its replacement could not be
        # made as approved. No cancellation was refused or failed, so it
        # holds no OTHER change's session; a removal that was refused or
        # failed still holds its day until it has passed (N-3).
        return None
    if _removal_established(store, proposal_id, r, later):
        return None
    removed = r.get("removed")
    if store is None and removed is True:
        return None                       # no ledger at hand (cleanup without a store)
    if r.get("cancel_unresolved") or r.get("unclear"):
        return "unsettled"
    attempted = own or tried or int(r.get("rev") or 0) > 0
    if removed is False:
        return NOT_REMOVED if attempted else None
    if removed is True:
        return "not confirmed off"        # the file says off, the ledger does not
    return "not confirmed off" if attempted else None


def _replay_plan(store: Store, p: dict) -> list[tuple[str, int, int, int]]:
    """R4-03: the replay steps the ledger permits NOW, without changing
    anything: `(action, index, schedule id, workout id)`, index into
    `replaces` (apply) or `items` (undo). Only steps that would change
    something. A confirmed cancellation is never replayed over a LATER
    scheduling of the same workout, confirmed or unknown (F-1, R4-03)."""
    events = _confirmed_cancellations(store, p["id"])
    if not events:
        return []
    placed = _last_confirmed_schedule(store)
    later = _last_schedule_of_workout(store)
    steps = []
    for action, sid, wid, seq in events:
        if placed.get((sid, wid), -1) > seq or later.get(wid, -1) > seq:
            continue
        if action == "apply":
            for i, r in enumerate(p.get("replaces") or []):
                if r.get("removed") is True or r.get("restored"):
                    continue
                try:
                    match = int(r["schedule_id"]) == sid and int(r.get("workout_id")) == wid
                except (KeyError, TypeError, ValueError):
                    match = False
                if match:
                    steps.append(("apply", i, sid, wid))
        elif action == "undo":
            for idx, it in enumerate(p.get("items") or []):
                if it.get("workout_id") != wid:
                    continue
                if it.get("schedule_id") == sid or _orphaned_schedule_claim(store, p["id"], idx, wid):
                    steps.append(("undo", idx, sid, wid))
    return steps


def _orphaned_schedule_claim(store: Store, proposal_id: str, idx: int, wid: int) -> bool:
    """AF-01, read-only: the undo's record write happened but its claim
    release did not (a crash between the two). Called only for a CONFIRMED
    undo-side cancellation of `wid` with no `schedule` event of `wid`,
    confirmed or unknown, after it (`_replay_plan`). Read from the store NOW,
    never from the proposal copy: the app's record holds no calendar id for
    `wid`, and the scheduling claim of session `idx` is still 'done' for
    `wid`. Such a claim is the one that cancellation took off: a newer
    scheduling of `wid` cannot be 'done' without a later `schedule` event
    (`effect` commits it before the request), and none could even be
    claimed while this claim stands. The release that follows is the same
    compare-and-delete, so a claim in any other state is never touched."""
    rec = {w["workout_id"]: w["schedule_id"] for w in store.own_workouts()}
    if wid not in rec or rec[wid] is not None:
        return False
    return store.schedule_claim_holder(proposal_id, idx) == ("done", wid)


def _replay_confirmed_cancellations(store: Store, p: dict) -> None:
    """R3 review F1: a cancellation the ledger CONFIRMED is a fact, also when
    the process died before the proposal file recorded it. Ledger proof only,
    never a calendar read, never a provider call. Matched on the schedule id
    AND the workout id. Idempotent.

    - apply: the replaces entry is removed (and the app's record of where its
      workout sits follows, as `_after_removal` does);
    - undo: the session's calendar id is cleared and its scheduling claim
      released, as the undo loop does.

    R4-03: the decision and its writes form ONE critical section under the
    writer lock (`write_guard.lock_for`, re-entrant for apply/undo, which
    already hold it). The check before the lock only finds candidates; the
    ledger is read AGAIN inside the lock and that decision is the one acted
    on - the linearization point. A reader that does not hold the lock never
    waits for it (`blocking=False`): when another apply, undo or process
    holds it, nothing is replayed this time and nothing changes; the next
    read, or the apply itself, replays. A claim is released only while it is
    still the one this cancellation took off ('done' for this workout)."""
    if not _replay_plan(store, p):
        return
    try:
        with _write_guard.lock_for(store.path, blocking=False) as held:
            if not held:
                return
            for action, i, sid, wid in _replay_plan(store, p):
                # AF-05: never while the writer is locked for operator
                # recovery (the external anchor disagrees). Raises Denied,
                # handled below: nothing is replayed. Under the lock, so
                # the answer holds for every step of this decision.
                _write_guard.refuse_in_recovery(store)
                if action == "apply":
                    r = p["replaces"][i]
                    r.update(removed=True, restored=None)
                    r.pop("unclear", None)
                    r.pop("cancel_unresolved", None)
                    try:
                        store.set_workout_schedule(wid, None, None, only_if=sid)
                    except Exception as exc:  # noqa: BLE001 — Garmin is right; the record lags
                        log.warning("replaying removal of %s: record not updated: %r", sid, exc)
                else:
                    it = p["items"][i]
                    it["schedule_id"] = None
                    it["pushed"] = None
                    try:
                        store.set_workout_schedule(wid, None, None, only_if=sid)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("replaying undo of %s: record not updated: %r", sid, exc)
                    # Compare-and-delete: only the claim this cancellation
                    # took off ('done' for this workout), never a newer one.
                    store.release_schedule_claim(p["id"], i, only_done_for=wid)
    except _write_guard.Denied as exc:
        # The lock cannot be taken here (configuration, ownership): no replay,
        # no change - never a replay without it.
        log.warning("ledger replay skipped for %s: %s", p.get("id"), exc)


def _finish(store: Store, proposal_id: str, local: dict, warnings: list[str], *,
            terminal=None) -> dict:
    """Save the outcome on top of whatever the file holds NOW.

    Not the copy this call started with: a second apply running at the same
    time may have written its own ids in between, and blindly saving a stale
    copy over them was how the loser of that race erased the winner's work. So
    the file is re-read, the facts THIS call learned are merged in, and the
    warnings are appended to the ones already recorded - a mismatch found on
    Monday must survive Tuesday's retry.

    The merge is itself read-modify-write, so two applies running at the same
    instant can still lose one WARNING to each other. They cannot lose a
    workout id: that comes from the claim table, which is where the truth about
    Garmin lives. A note is worth a file, an id is not.

    R1-01A AJ-01: `terminal(merged) -> bool` (undo only): when it holds, the
    SAME write closes the proposal (`undone_at`, `status`). Written as a
    second file write, a death between the two left a complete undo that
    read `applied` and could be applied again."""
    fresh = read(proposal_id)
    if fresh is None:            # cleaned up or deleted mid-apply: do not recreate it
        out = {**local, "warnings": warnings}
        if terminal is not None and terminal(out):
            out.update(undone_at=_now().isoformat(timespec="seconds"), status="undone")
        return out
    _reconcile(store, fresh)
    for idx, it in enumerate(fresh["items"]):
        if idx < len(local.get("items", [])):
            for key in _ITEM_FACTS:
                if it.get(key) is None and local["items"][idx].get(key) is not None:
                    it[key] = local["items"][idx][key]
            # R3-02: what holds a session is the latest apply's decision.
            if "held_by" in local["items"][idx]:
                if local["items"][idx]["held_by"] and not _is_placed(it):
                    it["held_by"] = local["items"][idx]["held_by"]
                else:
                    it.pop("held_by", None)
    for i, r in enumerate(fresh.get("replaces", [])):
        if i >= len(local.get("replaces", [])):
            continue
        mine = local["replaces"][i]
        # A step that CHANGED the entry (removed, or put back) carries a higher
        # `rev` and wins whole: filling only empty keys could never turn a
        # "removed" back into "not removed" once an undo had put it back.
        if int(mine.get("rev") or 0) > int(r.get("rev") or 0):
            fresh["replaces"][i] = dict(mine)
        elif r.get("removed") is None:
            r["removed"] = mine.get("removed")
    seen, merged = set(), []
    for w in list(fresh.get("warnings") or []) + list(warnings):
        if w not in seen:
            seen.add(w)
            merged.append(w)
    fresh["warnings"] = merged[-MAX_WARNINGS:]
    # Again, now that what this call took off or put back is merged in: the
    # status of a removal-only change follows its entries (round 2).
    _reconcile(store, fresh)
    if terminal is not None and terminal(fresh):
        # In the same, one file write (AJ-01).
        fresh["undone_at"] = _now().isoformat(timespec="seconds")
        fresh["status"] = "undone"
        fresh.pop("uncertain_days", None)
    if fresh.get("status") == "applied" and not fresh.get("applied_at"):
        fresh["applied_at"] = _now().isoformat(timespec="seconds")
    # T5: derived on every read (`item_effects`) - never saved as state; nor
    # the R4-T3-notice (`interrupted_undo`).
    saved = {k: v for k, v in fresh.items() if k not in ("effects", "interrupted_undo")}
    paths.write_authority_json(_path(proposal_id), saved, store.path)
    return fresh


def _scheduled_workout_id(store: Store, schedule_id: int, *, today: date) -> int | None:
    """What the mirror currently has behind a calendar id, `None` if it is gone.

    A proposal may sit for days before anyone says yes, and `replaces` was
    checked when it was written. Garmin hands out calendar ids again, so
    unscheduling one on trust is how the app would delete an entry the athlete
    made in the meantime."""
    lo = today - timedelta(days=CALENDAR_WINDOW[0])
    for e in store.get_scheduled_workouts(lo, today + timedelta(days=CALENDAR_WINDOW[1])):
        if int(e["schedule_id"]) == int(schedule_id):
            return e.get("workout_id")
    return None


def _scheduled_day(store: Store, schedule_id: int, *, today: date) -> str | None:
    """R1-01A AG-02: the day the mirror currently shows for a calendar id,
    `None` if it is gone. An entry the athlete MOVED to another day keeps
    its calendar id in the provider double; it is not the approved target."""
    lo = today - timedelta(days=CALENDAR_WINDOW[0])
    for e in store.get_scheduled_workouts(lo, today + timedelta(days=CALENDAR_WINDOW[1])):
        if int(e["schedule_id"]) == int(schedule_id):
            return str(e.get("day") or "")[:10]
    return None


def _target_as_approved(store: Store, r: dict, *, today: date) -> bool:
    """The positive check before a replaces entry is cancelled: the mirror
    still shows the approved workout under the approved calendar id ON THE
    APPROVED DAY (AG-02). Unknown is not permission."""
    now_is = _scheduled_workout_id(store, int(r["schedule_id"]), today=today)
    if now_is is None or r.get("workout_id") is None or now_is != r.get("workout_id"):
        return False
    return _scheduled_day(store, int(r["schedule_id"]), today=today) == str(r.get("day") or "")[:10]


def _refuse_unless_removable(store: Store, entry: dict) -> None:
    """A proposal may only promise to take off an entry the native writer
    placed itself and holds a schedule receipt for (write_guard.removable):
    apply would refuse any other, after the new session had gone up - two
    sessions on one day (R1-01A). Checked after the reasons a caller gives
    first (a past day, no workout behind it), so those keep their words."""
    from . import write_guard
    if not garmin.can_cancel_safely():
        # R1-01A D2: known before any approval is asked for. Never turned into
        # an additional session instead of the swap that was asked for.
        raise ValueError(f"{garmin.CANNOT_CANCEL}. Take \"{entry.get('title')}\" on "
                         f"{entry.get('day')} off or move it in Garmin Connect yourself")
    if not write_guard.removable(store, int(entry["schedule_id"]), entry.get("workout_id")):
        raise ValueError(f"schedule {entry['schedule_id']} (\"{entry.get('title')}\" on "
                         f"{entry.get('day')}) was not put on the calendar by this app, so the "
                         f"app cannot take it off - change it in Garmin Connect yourself")


def _calendar_entries(store: Store, schedule_ids: list[int], *, today: date) -> list[dict]:
    """The calendar entries a proposal may replace: only ids the MIRROR knows,
    so the coach cannot unschedule something it merely claims is there."""
    if not schedule_ids:
        return []
    window = {int(e["schedule_id"]): e for e in
              store.get_scheduled_workouts(today - timedelta(days=CALENDAR_WINDOW[0]),
                                           today + timedelta(days=CALENDAR_WINDOW[1]))}
    out = []
    for sid in schedule_ids:
        if int(sid) not in window:
            raise ValueError(f"schedule {sid} is not on the calendar the app knows - sync first, "
                             f"then use the id get_training_readiness prints")
        e = window[int(sid)]
        out.append({"schedule_id": int(sid), "workout_id": e.get("workout_id"),
                    "title": e.get("title"), "day": e.get("day"), "removed": None})
    return out


def spacing_notes(store: Store, day: date, kind: str, *, today: date) -> list[str]:
    """What the calendar and the training record say against putting THIS kind
    on THIS day. Advisory, never a refusal - the athlete decides.

    `build_week` enforces 48 hours between hard sessions and keeps the day
    before the long run clear, in code. The single moved session went through
    `propose_workout`, where the same two rules existed only as a sentence in
    the coach's prompt asking it to do the arithmetic itself - one of two paths
    carrying the same promise, and the one a red morning actually uses. These
    notes ride along with the proposal, so the preview says it whatever the
    model worked out."""
    if kind not in planning.HARD_KINDS:
        return []
    notes: list[str] = []
    # The app's OWN decision for the day, not the model's reading of it. The
    # template tells the coach to file the lighter session on a red day; that
    # is a sentence in a prompt, and the guarantee it carries is weaker than
    # the one two lines below - which is the same promise, annotated in code.
    # So this one is annotated too: the preview says what the day decided,
    # whatever the coach concluded.
    if day == today:
        from . import tools

        decision = tools._decide(store, today)
        if decision.get("decision") in ("easy", "rest"):
            notes.append(f"the app's decision for today is {decision['decision'].upper()} - "
                         f"\"{decision.get('sentence', '')}\"")
    last_hard = store.last_hard_day(today)
    if last_hard is not None and (day - last_hard).days < logic.HARD_SPACING_DAYS:
        notes.append(f"only {(day - last_hard).days} day(s) after your last hard session "
                     f"({last_hard}) - hard stimuli sit {logic.HARD_SPACING_DAYS * 24} hours apart")
    own = {w["workout_id"]: w["kind"] for w in store.own_workouts() if w["workout_id"]}
    for e in store.get_scheduled_workouts(day + timedelta(days=1), day + timedelta(days=1)):
        recorded = own.get(e.get("workout_id"))
        if recorded == "long":
            notes.append(f"the day before your long run on {e['day']} - that is the week's "
                         f"other hard session")
        elif recorded is None and "long" in str(e.get("title") or "").lower():
            notes.append(f"the day before \"{e['title']}\" on {e['day']}, which looks like a "
                         f"long run - judged from its name, so check it")
    return notes


def _check_day(day: date, *, today: date) -> None:
    """A session is only worth writing where the athlete will see it: not in the
    past, and inside the window the app mirrors - beyond it the entry exists on
    Garmin but never appears on the Today tab."""
    if day < today:
        raise ValueError(f"{day} is in the past - a workout cannot be scheduled backwards")
    latest = today + timedelta(days=CALENDAR_WINDOW[1])
    if day > latest:
        raise ValueError(f"{day} is beyond {latest}, the last day this app mirrors from the "
                         f"Garmin calendar - plan it closer to the day")


def propose(store: Store, kind: str, *, distance_km: float | None = None,
            duration_min: int | None = None, day: date | None = None,
            name: str | None = None, replaces: list[int] | None = None,
            today: date | None = None) -> dict:
    """Build and file a proposal. Raises `ValueError` with a sentence the
    caller can show ("10 km is too short for …"). `replaces` names calendar
    entries (schedule ids) that `apply` unschedules first."""
    from . import snapshot

    anchor = today or paths.today()
    _check_day(day or anchor, today=anchor)
    zones = snapshot.assemble(store, today=anchor).get("zones") or {}
    spec = planning.with_fallback(planning.build_session(
        kind, distance_km=distance_km, duration_min=duration_min, zones=zones, name=name,
        today=anchor))
    target = day or anchor
    # The athlete's word holds sessions back in code, not only in the coach's
    # prompt: the day rule would call these off anyway (`logic.check_in_blocks`,
    # the gate the week planner asks too).
    said = snapshot.check_in_state(store, anchor)
    blocked = logic.check_in_blocks(said, anchor, target, hard=kind in planning.HARD_KINDS)
    if blocked:
        raise ValueError(f"{blocked}: {logic.check_in_words(said, anchor)}"
                         + (" - nothing is filed while it holds"
                            if blocked == logic.NO_RUN_TODAY else ""))
    swapped = _calendar_entries(store, list(replaces or []), today=anchor)
    for entry in swapped:
        _refuse_unless_removable(store, entry)
    return _file([_item(target, spec)],
                 replaces=swapped,
                 assumptions=spacing_notes(store, target, kind, today=anchor), zones=zones, store=store)


def propose_week(store: Store, *, start: date | None = None, days_per_week: int | None = None,
                 long_run_day: str | None = None, today: date | None = None) -> dict:
    """A week as ONE proposal: up to six sessions under one id, applied after
    one yes. Profile values fill what the caller leaves out, the athlete's
    history what the profile leaves out (`habits`), and only then a default;
    the last two are listed as assumptions with their evidence."""
    from . import snapshot

    anchor = today or paths.today()
    if start is None:
        start = anchor + timedelta(days=(7 - anchor.weekday()) % 7)   # next Monday, or today
    _check_day(start, today=anchor)
    _check_day(start + timedelta(days=6), today=anchor)
    profile = snapshot.load_profile()
    known = athlete_habits(store, anchor)
    days_per_week, long_run_day, assumptions = habits.resolve(
        days_per_week=days_per_week, long_run_day=long_run_day, profile=profile, habits=known)
    week = habits.week(profile, known)
    if week.preferred_line:
        assumptions.append(week.preferred_line)
    snap = snapshot.assemble(store, today=anchor)
    zones = snap.get("zones") or {}
    budget, basis, mode = _week_plan(store, anchor, start)
    assumptions += basis
    if week.avoid_line and mode != "return":
        assumptions.append(week.avoid_line)
    cap, cap_line = _session_cap(store, anchor)
    # A measurement week puts the steady block in the threshold slot; a
    # three-day week has only one slot, and that week it is the measurement -
    # the next one is VO2max again. The rule is `logic.measurement_due`, read
    # from the snapshot so the Today tab, the readiness tool and this proposal
    # cannot disagree about whether it is due.
    measurement = (snap.get("vo2max") or {}).get("measurement") or {}
    quality: tuple[str, ...] = planning.DEFAULT_QUALITY
    measuring = False
    if mode == "return":
        quality = ()
    elif measurement.get("due"):
        # Three days have one quality slot: the measurement takes it only once
        # the Z5 stimulus is set - the same order the day's stimulus follows.
        if int(days_per_week) <= 3:
            if (snap.get("next_stimulus") or {}).get("kind") == "steady":
                measuring, quality = True, ("steady",)
        else:
            measuring, quality = True, ("vo2max", "steady")
    # Alternate the rep structure week by week (5x4, then 4x4): no state, the
    # week count decides, and the same session every week is how a planner
    # gets switched off.
    # When the week holds ONE quality session - three days or fewer, or a gym
    # day leaving room for only one - it is the one the history says is due:
    # VO2max until the Z5 stimulus is set, then threshold, or in a measurement
    # week the steady block. Without this a gym runner got VO2max every week,
    # and a measurement week cut to one slot dropped its steady block in silence.
    stim = (snap.get("next_stimulus") or {}).get("kind")
    if measurement.get("due"):
        quality_one = "steady" if stim == "steady" else "vo2max"
    else:
        quality_one = stim if stim in ("vo2max", "threshold") else "vo2max"
    variant = planning.week_variant(start - timedelta(days=start.weekday()))
    sessions, notes = planning.build_week(start, days_per_week=int(days_per_week),
                                          long_run_day=str(long_run_day), zones=zones,
                                          total_minutes=budget, quality=quality,
                                          variant=variant, long_run=mode != "return",
                                          today=anchor, max_session_min=cap,
                                          quality_one=quality_one if quality else None,
                                          preferred=week.preferred, avoid_hard=week.avoid_hard,
                                          off_days=week.off_days,
                                          day_caps=known.short_days if mode != "return" else None)
    if any(n.startswith("kept to your short days") for n in notes) and known.evidence.get("short"):
        notes.append(known.evidence["short"])
    # What the athlete's word allows, asked of the same gate a single proposal
    # asks (`logic.check_in_blocks`): no run today while ill or in pain, no
    # hard session before the earliest day it may come back. A week planned now
    # gives the watch nothing the day's decision would call off. (One applied
    # from an older proposal is the day rule's to swap.)
    said = snapshot.check_in_state(store, anchor)

    def blocked(day, spec):
        return logic.check_in_blocks(said, anchor, day, hard=spec.kind in planning.HARD_KINDS)

    gone = [f"{d:%a} {s.name}" for d, s in sessions if blocked(d, s) == logic.NO_RUN_TODAY]
    if gone:
        sessions = [(d, s) for d, s in sessions if blocked(d, s) != logic.NO_RUN_TODAY]
        notes.append(f"no run today: {logic.check_in_words(said, anchor)} - {'; '.join(gone)} "
                     f"not planned")
    sessions, eased = planning.easy_where(sessions, lambda d, s: blocked(d, s) is not None,
                                          zones=zones, budget=budget)
    if eased:
        notes.append(f"easy until {logic.check_in_hard_from(said, anchor):%a %d %b}: "
                     f"{logic.check_in_words(said, anchor)} - {'; '.join(eased)}")
    # The day's own decision holds today the same way. Live use: the light was
    # REST (HRV status LOW), the card on today said rest, and a week planned
    # from today put an easy run on it - its card could only say "leave today's
    # run undone", with the run already on the watch. No run on a REST day,
    # nothing hard on an EASY one; the days after are tomorrow's call.
    call = (snap.get("decision_today") or {}).get("decision")
    if call == "rest":
        gone = [f"{d:%a} {s.name}" for d, s in sessions if d == anchor]
        if gone:
            sessions = [(d, s) for d, s in sessions if d != anchor]
            notes.append(f"no run today: the day's decision is REST - {'; '.join(gone)} not planned")
    elif call == "easy":
        sessions, eased = planning.easy_where(sessions, lambda d, s: d == anchor,
                                              zones=zones, budget=budget)
        if eased:
            notes.append(f"easy today: the day's decision is EASY - {'; '.join(eased)}")
    if cap_line and any(n.startswith("sessions capped") for n in notes):
        notes = [cap_line if n.startswith("sessions capped") else n for n in notes]
    # Fitted to the calendar, never stacked on it: the athlete's plan wins.
    busy = store.get_scheduled_workouts(start, start + timedelta(days=6))
    own = {w["workout_id"]: w["kind"] for w in store.own_workouts() if w["workout_id"]}
    sessions, fitted = planning.fit_week_to_calendar(sessions, busy, own_kinds=own, zones=zones)
    # Said only if a steady block survived the calendar: a measurement week
    # whose steady block became an easy run is not one.
    if measuring and any(s.kind == "steady" for _, s in sessions):
        if int(days_per_week) <= 3:
            what = "it takes the week's one quality slot"
        elif any(s.kind == "vo2max" for _, s in sessions):
            what = "the steady block takes the threshold slot, the VO2max session stays"
        else:
            what = "the steady block takes the threshold slot"
        assumptions.append(f"measurement week: {measurement['reason']}; {what}")
    if not sessions:
        raise ValueError("the calendar already holds this week ("
                         + "; ".join(f"{e['day']} \"{e['title'] or '?'}\"" for e in busy[:7])
                         + ") - nothing to add without doubling a day or breaking the spacing")
    return _file([_item(d, s) for d, s in sessions], replaces=[],
                 assumptions=assumptions + notes, zones=zones, calendar=fitted, store=store)


def athlete_habits(store: Store, today: date) -> habits.Habits:
    """The athlete's habits as of `today`. In a pause, and in the four weeks
    after one, they are read from the weeks BEFORE it: the return weeks are
    the planner's easy weeks, not the athlete's rhythm, and a pause has none."""
    from . import snapshot

    cb = snapshot.comeback_state(store, today)
    until = None
    if cb and (cb["phase"] == "pause" or (cb.get("first_back") is not None and (
            today - cb["first_back"]).days < planning.DOWN_WEEK_EVERY * 7)):
        until = cb["last_before"]
    acts = store.activity_days(today - timedelta(weeks=habits.LOOKBACK_WEEKS + 1), today)
    return habits.derive(acts, today=today, until=until)


#: How far back the budget looks: eight rolling weeks. The base is the median
#: of the running weeks among the last four; the four before are only the
#: base of a return week, when the last ones are empty.
BUDGET_LOOKBACK_WEEKS = 8
BUDGET_MEDIAN_WEEKS = 4
#: How many weeks back a held or stepped week is checked against the plan
#: before it (each recomputed with its own floor and cap).
LOOKBACK_WEEKS = 4
#: Back from a pause, the athlete is rebuilding until the last seven days are
#: back to this share of the level before it - for at most this many weeks.
REBUILT_SHARE = 0.8
REBUILD_MAX_WEEKS = 12
#: A step never goes more than this over the bigger of the last two weeks: a
#: median of four can be dominated by big weeks the athlete no longer runs.
RECENT_CAP = 1.10


def _median(xs: list[int]) -> int:
    s = sorted(xs)
    return s[len(s) // 2] if len(s) % 2 else (s[len(s) // 2 - 1] + s[len(s) // 2]) // 2


def _rolling_weeks(store: Store, today: date, n: int) -> list[int]:
    """Running minutes in `n` rolling 7-day windows ending on `today`
    (inclusive), oldest first. Rolling, not Monday-aligned: planned on a
    Sunday, the week just run is the last window, and planned on a Tuesday the
    last window is the seven days that really happened."""
    start = today - timedelta(days=7 * n - 1)
    by_day = store.running_seconds_by_day(start, today)
    out = []
    for i in range(n):
        lo = start + timedelta(days=7 * i)
        out.append(sum(by_day.get(lo + timedelta(days=d), 0) for d in range(7)) // 60)
    return out


def _week_budget(store: Store, today: date, start: date | None = None
                 ) -> tuple[int | None, list[str]]:
    """How many running minutes the week from `start` may hold, and the lines
    that say why. See `_week_plan`."""
    budget, lines, _ = _week_plan(store, today, start)
    return budget, lines


def _week_plan(store: Store, today: date, start: date | None = None, *,
               _depth: int = 0) -> tuple[int | None, list[str], str]:
    """The week's size from the athlete's own running, read against the
    history - and its mode: `step`, `hold`, `unload`, `down`, `return` or
    `default`. A return week holds no hard session (the caller builds it).

    The base is the median of the running weeks among the last four rolling
    weeks (the last eight if fewer than two of those had a run); a step goes
    +10 % on it but never more than +10 % over the bigger of the last two
    weeks; in the four weeks after a comeback the base is the last seven days
    instead, because the weeks since are climbing. Then the rules: a pause, or
    a week starting within the first days
    back (`logic.comeback`, the same state the day's decision reads), makes a
    return week - 70 %, or 50 % after more than three weeks, of the weeks
    BEFORE the pause; the load ratio holds or unloads; every fourth week is a
    down week, but not in the four weeks after a comeback. The most
    restrictive one sizes the week and the others are named as "also". Each
    one is a line on the proposal - none of them is the prompt's discretion."""
    from . import snapshot

    if start is None:
        start = today + timedelta(days=(7 - today.weekday()) % 7)
    monday = start - timedelta(days=start.weekday())
    weeks = _rolling_weeks(store, today, BUDGET_LOOKBACK_WEEKS)
    cb = snapshot.comeback_state(store, today)
    signals = store.get_readiness(today).get("signals") or {}
    f_brake, brake_line = planning.brake(signals.get("acwr"), signals.get("acwr_source"))

    returning = bool(cb) and (cb["phase"] == "pause"
                              or cb["runs_back"] < logic.RETURN_PHASE_RUNS
                              or cb["first_back"] + timedelta(days=logic.RETURN_PHASE_DAYS) > start)
    if returning:
        factor, line = planning.return_week_due(cb["pause_days"])
        before = [m for m in _rolling_weeks(store, cb["last_before"], BUDGET_MEDIAN_WEEKS) if m > 0]
        base = _median(before) if before else planning.RETURN_FLOOR_MIN
        if cb["pause_days"] > planning.LONG_PAUSE_FLOOR_DAYS:
            budget = max(1, min(planning.RETURN_FLOOR_MIN, int(round(base * factor))))
            lines = [f"week sized at ~{budget} min: return week after {cb['pause_days']} days "
                     f"without running - too long ago for the weeks before to be a base, and "
                     f"never more than half of them; easy running only, the hard sessions come "
                     f"back the week after"]
        else:
            budget = max(1, int(round(base * factor)))
            lines = [f"week sized at ~{budget} min from your running weeks before the pause "
                     f"({', '.join(str(m) for m in before)} min, median {base}): {line}"]
        if brake_line:
            lines.append(f"also: {brake_line}")
        return budget, lines, "return"

    shown = f"oldest first, the last ending {today.isoformat()}"
    span = weeks[-BUDGET_MEDIAN_WEEKS:]
    ran = [m for m in span if m > 0]
    if len(ran) < 2:
        span = weeks
        ran = [m for m in weeks if m > 0]
    if len(ran) < 2:
        return None, ["week sized from the built-in defaults - fewer than two weeks of running "
                      "on record to scale to"], "default"
    # Back from a pause the athlete REBUILDS: at least the first four weeks,
    # and on until the last seven days are back to most of the level before
    # the pause (at most twelve weeks). While rebuilding the step grows from
    # the last seven days, because a median of climbing weeks lags behind the
    # week just run (96 -> 72 after a full return week; later ~5 % a week
    # instead of 10), and there is no down week: a down week relieves a full
    # load, and a rebuild has none (synthetic athletes, a 25-day pause: 68 %
    # of the old weeks after eight with both lags in place).
    first_back = cb.get("first_back") if cb else None
    recently_back = first_back is not None and \
        (start - first_back).days < planning.DOWN_WEEK_EVERY * 7
    level = 0
    if first_back is not None and (start - first_back).days < REBUILD_MAX_WEEKS * 7:
        before = [m for m in _rolling_weeks(store, cb["last_before"], BUDGET_MEDIAN_WEEKS) if m > 0]
        level = _median(before) if before else 0
    # Once a week since the return reached most of the old level, the rebuild
    # is over for good: the down week that follows dips under it again, and
    # re-checking each week made that dip a "rebuild" once more.
    since_back = [m for i, m in enumerate(reversed(weeks))
                  if today - timedelta(days=7 * i) >= first_back + timedelta(days=6)] \
        if first_back is not None else []
    rebuilt = bool(level) and any(m >= REBUILT_SHARE * level for m in since_back)
    rebuilding = recently_back or bool(level and not rebuilt)
    if rebuilding and weeks[-1] > 0:
        base = weeks[-1]
        basis = (f"from your last 7 days ({base} min): rebuilding after a pause since "
                 f"{first_back.isoformat()}"
                 + (f" toward the ~{level} min a week before it" if level else "")
                 + " - the weeks are climbing and a median of them would lag behind the one "
                   "just run")
    else:
        base = _median(ran)
        basis = (f"from your last {len(span)} weeks of running "
                 f"({', '.join(str(m) for m in span)} min, {shown}; median of the running weeks "
                 f"{base} - a down week or taper among them pulls it down with them)")

    rules: list[tuple[float, str, str]] = []
    if brake_line:
        rules.append((f_brake, brake_line, "unload" if f_brake < planning.WEEK_HOLD else "hold"))
    f_mono, mono_line = planning.monotony_brake(snapshot.monotony_state(store, today))
    if mono_line:
        rules.append((f_mono, mono_line, "hold"))
    # The athlete's word: ill or in pain, now or just behind them - no step up.
    said = snapshot.check_in_state(store, today)
    stopped = said and (said.get("after") or any(
        c["kind"] in logic.STOPS_RUNNING for c in said.get("open") or []))
    if stopped:
        rules.append((planning.WEEK_HOLD, f"hold: {logic.check_in_words(said, today)} - no step "
                                          f"up the week of it", "hold"))
    due, line = planning.down_week_due(monday)
    if due and not rebuilding:
        rules.append((planning.WEEK_DOWN, line, "down"))
    rules.sort(key=lambda r: r[0])
    step, mode = (rules[0][0], rules[0][2]) if rules else (planning.WEEK_STEP, "step")
    budget = int(round(base * step))
    cap = int(round(RECENT_CAP * max(weeks[-1], weeks[-2])))
    capped = cap > 0 and budget > cap
    if capped:
        budget = cap
    if not rules:
        lines = [f"week sized at ~{budget} min {basis} plus 10 % - the 10 % step is a "
                 f"convention, not a finding"]
    else:
        lines = [f"week sized at ~{budget} min {basis}: {rules[0][1]}"]
        lines += [f"also: {r[1]}" for r in rules[1:]]
    if capped:
        lines.append(f"capped at 10 % over the bigger of your last two weeks "
                     f"({weeks[-2]}, {weeks[-1]} min): the median holds weeks you no longer run")
    if due and rebuilding:
        lines.append("no down week while rebuilding after the pause - a down week relieves a full "
                     "load, and this is not one yet")
    # A step is a step UP: never smaller than the week planned before it. When
    # the base switches - four weeks after a comeback, from the last seven days
    # back to the median of the climbing weeks - the median lags, and a week
    # labelled a step came out smaller than the one before (153 -> 145 for a
    # synthetic athlete). Still within the cap: what was planned and not run
    # does not lift the floor.
    # The week before is recomputed WITH its own floor and cap - down to
    # LOOKBACK_WEEKS weeks - or a chain of held weeks lets the third one grow
    # again (275, 275, 325 in review).
    if mode == "step" and _depth < LOOKBACK_WEEKS:
        before, _, _ = _week_plan(store, today - timedelta(days=7), start - timedelta(days=7),
                                  _depth=_depth + 1)
        floor = min(before or 0, cap) if cap > 0 else 0
        if floor > budget:
            budget = floor
            lines.append(f"no smaller than the ~{floor} min planned a week ago: a step does not "
                         f"go down")
    # Held or unloaded means no bigger than the week planned before it. The
    # median it holds rises with every week run ABOVE plan - which is exactly
    # what raised the ratio - so holding the median grew the plan (424 -> 448
    # for the synthetic overreacher). The week before is recomputed, not
    # stored: the same rules on the history as it stood a week ago.
    # A down week is not the yardstick - it is smaller on purpose - so the week
    # before it is: skipping the comparison instead let a held week jump past
    # the last regular one (293 -> down 240 -> "hold" 353, synthetic `daily_even`).
    # Down weeks never come two in a row, so one more week back is enough.
    if mode in ("hold", "unload") and _depth < LOOKBACK_WEEKS:
        for back in (1, 2):
            before, _, before_mode = _week_plan(store, today - timedelta(days=7 * back),
                                                start - timedelta(days=7 * back),
                                                _depth=_depth + 1)
            if before_mode != "down":
                break
        if before and before_mode not in ("down", "return", "default") and budget > before:
            budget = before
            ago = "a week ago" if back == 1 else "two weeks ago, before the down week"
            why = (", and they are what raised the ratio" if brake_line and rules
                   and rules[0][1] == brake_line else "")
            lines.append(f"no bigger than the ~{before} min planned {ago}: the weeks run "
                         f"above plan raised the median{why}")
    return budget, lines, mode


#: No session longer than this times the longest run of the last four weeks:
#: a small budget made of fewer days must not pour into one session twice
#: the length the athlete has been running.
SESSION_GROWTH = 1.25
SESSION_CAP_FLOOR_MIN = 20


def _session_cap(store: Store, today: date) -> tuple[int | None, str | None]:
    """The longest session the week may hold, and the line that says so."""
    longest = store.longest_run_s(today - timedelta(days=27), today)
    if not longest:
        last = store.last_run_day()
        if last is None:
            return None, None
        longest = store.longest_run_s(last - timedelta(days=27), last)
        if not longest:
            return None, None
    minutes = longest // 60
    cap = max(SESSION_CAP_FLOOR_MIN, int(round(minutes * SESSION_GROWTH)))
    return cap, (f"no session over ~{cap} min: {int(SESSION_GROWTH * 100)} % of your longest "
                 f"run in four weeks ({minutes} min)")


# ── the athlete's change to the planned week (roadmap 19) ────────────────────

#: What the athlete can do to the planned week.
CHANGE_ACTIONS = ("move", "change", "remove", "add")
#: Changes in one proposal: a week of them, and an end for a model's list.
MAX_CHANGES = 7
#: The words for how the plan sized a week (`_week_plan`'s mode).
_MODE_WORDS = {"step": "your recent weeks plus 10 %", "hold": "your recent weeks, held",
               "unload": "a lighter week for your load ratio", "down": "this cycle's lighter week",
               "return": "a return week after your pause", "default": "the built-in week"}


def _when(day: date) -> str:
    return f"{WEEKDAYS[day.weekday()]} {day.day} {day:%b}"


def _change_day(value, *, today: date) -> date:
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        raise ValueError(f"day must be YYYY-MM-DD, got {value!r}") from None
    _check_day(day, today=today)
    return day


def _whole(value, what: str) -> int:
    """A whole number from JSON, or a ValueError that says why: `true` is not
    1, `11.9` is not 11, and `Infinity` is not a number at all."""
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise ValueError(f"{what} must be a whole number, got {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{what} must be a whole number, got {value!r}") from None


def _change_minutes(value) -> int:
    minutes = _whole(value, "minutes")
    if not 10 <= minutes <= 300:
        raise ValueError("minutes must be between 10 and 300")
    return minutes


def propose_change(store: Store, edits: list[dict], *, today: date | None = None,
                   filed_by: str = "athlete") -> dict:
    """The athlete's change to the planned week, as ONE proposal: what it puts
    on the calendar (`items`), what it takes off (`replaces`), and what the
    coach thinks of it (`notes`). Applied after one yes and undone like every
    other proposal (`apply`, `undo`).

    Each edit is `{"action": "move", "schedule_id", "day"}`, `{"action":
    "change", "schedule_id", "kind"?, "minutes"?, "day"?}`, `{"action":
    "remove", "schedule_id"}` or `{"action": "add", "day", "kind", "minutes"}`.
    A moved session is the same session on the new day; a changed one is built
    anew (`planning.build_session`).

    The athlete decides. Nothing here refuses a change because the rules would
    not make it - more volume than the step, two hard days in a row, a run on
    a rest day: each becomes a note (`change_notes`), and the change is kept.
    Refused is only what cannot be done: an entry the calendar mirror does not
    hold, a day that has passed or lies beyond the window, today's entry once
    today's run is done, and a move of a workout this app did not make - it has
    no session to put on the new day (it can be taken out, or replaced)."""
    from . import snapshot

    anchor = today or paths.today()
    if not isinstance(edits, list) or not edits:
        raise ValueError("no change given - say what to move, change, take out or add")
    if len(edits) > MAX_CHANGES:
        raise ValueError(f"at most {MAX_CHANGES} changes at once")
    if not all(isinstance(e, dict) and e.get("action") in CHANGE_ACTIONS for e in edits):
        raise ValueError(f"each change is one of {', '.join(CHANGE_ACTIONS)}")
    sids = []
    for e in edits:
        if e["action"] == "add":
            continue
        sids.append(_whole(e.get("schedule_id"), f"{e['action']} needs the schedule id of the "
                                                  f"calendar entry: schedule_id"))
    if len(set(sids)) != len(sids):
        raise ValueError("each calendar entry can be changed once in one proposal")
    entries = {r["schedule_id"]: r for r in _calendar_entries(store, sids, today=anchor)}
    snap = snapshot.assemble(store, today=anchor)
    zones = snap.get("zones") or {}
    specs = store.workout_specs()
    ran_today = bool(store.running_seconds_by_day(anchor, anchor))

    def build(kind, minutes) -> planning.SessionSpec:
        return planning.with_fallback(planning.build_session(
            str(kind), duration_min=_change_minutes(minutes), zones=zones, today=anchor))

    replaces: list[dict] = []
    new: list[tuple] = []          # (day, session, the calendar entry it takes the place of)
    for e in edits:
        if e["action"] == "add":
            new.append((_change_day(e.get("day"), today=anchor),
                        build(e.get("kind") or "easy", e.get("minutes")), None))
            continue
        r = entries[_whole(e["schedule_id"], "schedule_id")]
        if not r.get("workout_id"):
            # Apply touches an entry only while it still holds the workout it
            # was filed with; one with none would be refused there, saying
            # the calendar changed - say the real reason here.
            raise ValueError(f"\"{r.get('title')}\" has no workout behind it on Garmin (an "
                             f"entry of a Garmin training plan, say) - change it in Garmin Connect")
        was = date.fromisoformat(r["day"])
        if was < anchor:
            raise ValueError(f"{was} has passed - only what lies ahead can be changed")
        if was == anchor and ran_today:
            raise ValueError("today's run is done - change what lies ahead")
        own = specs.get(r.get("workout_id"))
        replaces.append(r)
        if e["action"] == "remove":
            continue
        day = _change_day(e["day"], today=anchor) if e.get("day") else was
        if e["action"] == "move":
            if own is None:
                raise ValueError(f"\"{r.get('title')}\" is not a session this app planned, so it "
                                 f"cannot be moved as it is: use action \"change\" with the new "
                                 f"\"day\", a kind and minutes - that takes it off and puts one of "
                                 f"the app's sessions there - or move it in Garmin Connect")
            if day == was:
                raise ValueError(f"\"{r.get('title')}\" is on {was} already")
            try:
                new.append((day, planning.from_json(own), r))
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"the session behind \"{r.get('title')}\" could not be read - "
                                 f"take it out and add one instead") from None
            continue
        kind = e.get("kind") or (own or {}).get("kind")
        minutes = e.get("minutes") or (round(int(own.get("estimated_seconds") or 0) / 60)
                                       if own else None)
        if own and day == was and kind == own.get("kind") and minutes is not None \
                and _whole(minutes, "minutes") == round(int(own.get("estimated_seconds") or 0) / 60):
            raise ValueError(f"\"{r.get('title')}\" is that session as it is - nothing to change")
        if not kind or not minutes:
            raise ValueError(f"\"{r.get('title')}\" is not a session this app planned - say the "
                             f"kind and the minutes of the one that takes its place")
        new.append((day, build(kind, minutes), r))
    for r in replaces:              # after every reason above has had its say
        _refuse_unless_removable(store, r)
    notes = change_notes(store, anchor, snap, replaces, [(d, sp) for d, sp, _ in new])
    new.sort(key=lambda x: x[0])
    # Each old day knows the session that takes its place: apply takes it off
    # only with that session (iter: two moves clicked after the first new day
    # had passed took the old day off and put it nowhere).
    for i, (_, _, r) in enumerate(new):
        if r is not None:
            r["for_item"] = i
    for e in edits:                    # how each entry is changed: for the plain lines
        if e["action"] != "add":
            r = entries[_whole(e["schedule_id"], "schedule_id")]
            r["edit"] = e["action"]
    # Who filed it - the athlete in the strip, or the coach from their words
    # (security review: the coach's change was labelled as the athlete's own).
    return _file([_item(d, sp) for d, sp, _ in new], replaces=replaces, assumptions=[],
                 zones=zones, notes=notes, store=store,
                 filed_by="coach" if filed_by == "coach" else "athlete")


def change_lines(p: dict) -> list[str]:
    """The change in plain words, one line per day it touches - what the
    athlete reads before the yes (live run: "replaces on the calendar ...
    (schedule 4471209)" was what they got). The details for the watch stay
    in the preview."""
    items = p.get("items") or []
    replaces = p.get("replaces") or []
    by_item = {r.get("for_item"): r for r in replaces if r.get("for_item") is not None}
    out = []
    for i, it in enumerate(items):
        day = date.fromisoformat(it["day"])
        name = (it.get("spec") or {}).get("name") or "Session"
        r = by_item.get(i)
        same_day = [x for x in replaces if x.get("for_item") is None and x.get("day") == it["day"]]
        if r is None and same_day:
            # R3-02: a removal and an addition on one day are a replacement.
            out.append(f"{_when(day)}: {name} - added once "
                       + ", ".join(f"\"{x.get('title') or '?'}\"" for x in same_day)
                       + " is confirmed off (otherwise not added)")
        elif r is None and it.get("foreign_deps"):
            out.append(f"{_when(day)}: {name} - added; "
                       + "; ".join(foreign_wait_words(o, it["day"]) for o in it["foreign_deps"]))
            continue
        elif r is None:
            out.append(f"{_when(day)}: {name} - added")
        elif r.get("edit") == "move":
            out.append(f"{_when(day)}: {name} - moved from {_when(date.fromisoformat(r['day']))}")
        elif r.get("day") == it["day"]:
            out.append(f"{_when(day)}: {name} - in place of \"{r.get('title') or '?'}\"")
        else:
            out.append(f"{_when(day)}: {name} - in place of \"{r.get('title') or '?'}\" on "
                       f"{_when(date.fromisoformat(r['day']))}")
        if it.get("foreign_deps"):
            # R3 final review F-2: another proposal's removal on this day.
            out[-1] += "; " + "; ".join(foreign_wait_words(o, it["day"]) for o in it["foreign_deps"])
    for r in replaces:
        if r.get("for_item") is None:
            out.append(f"{_when(date.fromisoformat(r['day']))}: \"{r.get('title') or '?'}\" - taken out")
    return out


def change_notes(store: Store, anchor: date, snap: dict, replaces: list[dict],
                 new: list[tuple]) -> list[str]:
    """What the rules think of the athlete's change - said, never enforced.

    About the CHANGE, not the week as it was: a note names a session the
    change puts on the calendar, or something the change makes worse (more
    minutes than before and over the plan's size, more hard sessions than
    before and over two, the week's last hard session gone). The same rules
    the planner builds a week with: its size (`_week_plan`), 48 hours between
    hard days with the long run counting as one, the athlete's word
    (`logic.check_in_blocks`), today's call, the days they cannot run, the
    longest session (`_session_cap`)."""
    from . import snapshot

    said = snapshot.check_in_state(store, anchor)
    decision = snap.get("decision_today") or {}
    call = decision.get("decision")
    gone = {int(r["schedule_id"]) for r in replaces}
    own_kinds = {w["workout_id"]: w["kind"] for w in store.own_workouts() if w["workout_id"]}
    specs = store.workout_specs()
    profile = snapshot.load_profile()
    off = habits.week(profile, athlete_habits(store, anchor)).off_days
    cap, cap_line = _session_cap(store, anchor)
    ran_today = bool(store.running_seconds_by_day(anchor, anchor))
    notes: list[str] = []

    def minutes_of(e: dict) -> int | None:
        spec = specs.get(e.get("workout_id"))
        return round(spec["estimated_seconds"] / 60) if spec else None

    def cls(kind: str) -> str:
        return "hard" if kind in planning.HARD_KINDS else "long" if kind == "long" else "easy"

    for day, spec in new:
        name = f"{_when(day)} {spec.name}"
        hard = spec.kind in planning.HARD_KINDS
        blocked = logic.check_in_blocks(said, anchor, day, hard=hard) if said else None
        if blocked == logic.NO_RUN_TODAY:
            notes.append(f"{name}: {logic.check_in_words(said, anchor)} - I would not run while "
                         f"it holds; rest is what settles it.")
        elif blocked:
            notes.append(f"{name}: {logic.check_in_words(said, anchor)} - I would keep it easy "
                         f"until {_when(logic.check_in_hard_from(said, anchor))}.")
        if day == anchor and call == "rest" and blocked != logic.NO_RUN_TODAY:
            notes.append(f"{name}: today's call is Rest - I would not run today.")
        elif day == anchor and call == "easy" and hard and not blocked:
            notes.append(f"{name}: today's call is Easy - I would run its easy option today.")
        if planning.WEEKDAYS[day.weekday()] in off:
            notes.append(f"{name}: you told the app you cannot run on {day:%A}s.")
        if cap and spec.estimated_seconds // 60 > cap:
            notes.append(f"{name}: longer than the plan gives any session now - {cap_line}.")
        # Counted, never quoted: a calendar title is free text from outside,
        # and these lines are the ones the coach is told to pass on.
        there = [e for e in store.get_scheduled_workouts(day, day) if int(e["schedule_id"]) not in gone]
        if sum(1 for d, _ in new if d == day) > 1:
            notes.append(f"{_when(day)} would hold two sessions of this change.")
        if there:
            notes.append(f"{_when(day)} already holds a session on your calendar - both would be "
                         f"on it.")

    mondays = sorted({d - timedelta(days=d.weekday()) for d, _ in new}
                     | {date.fromisoformat(r["day"]) - timedelta(days=date.fromisoformat(r["day"]).weekday())
                        for r in replaces})
    last_hard = store.last_hard_day(anchor)
    for monday in mondays:
        sunday = monday + timedelta(days=6)
        ahead = [e for e in store.get_scheduled_workouts(max(monday, anchor), sunday)
                 if not (ran_today and date.fromisoformat(e["day"]) == anchor)]
        before = [(date.fromisoformat(e["day"]), planning.calendar_kind(e, own_kinds), minutes_of(e))
                  for e in ahead]
        after = [x for x, e in zip(before, ahead, strict=True) if int(e["schedule_id"]) not in gone]
        mine = [(d, s) for d, s in new if monday <= d <= sunday]
        after += [(d, cls(s.kind), s.estimated_seconds // 60) for d, s in mine]
        done = [a for a in store.activity_days(monday, min(anchor, sunday))
                if "running" in str(a["type"]).lower()] if monday <= anchor else []
        done_min = sum(a["duration_s"] for a in done) // 60
        done_hard = sum(1 for a in done if a["hard"])
        budget, _, mode = _week_plan(store, monday - timedelta(days=1) if monday <= anchor
                                     else anchor, monday)
        total_before = done_min + sum(m or 0 for _, _, m in before)
        total_after = done_min + sum(m or 0 for _, _, m in after)
        # A workout the app did not make has no known length: a change that
        # takes one off cannot be weighed, and one that stays is said, not
        # counted as nothing (iter: the note said 9 % for a week 64 % over).
        unknown = any(m is None for (_, _, m), e in zip(before, ahead, strict=True)
                      if int(e["schedule_id"]) in gone)
        blind = sum(1 for _, _, m in after if m is None)
        # The maintainer's measure: more than 10 % over last week - besides the
        # plan's own size, which steps from the weeks before (iter).
        # ...a week that is over: next week is not measured against this one,
        # still under way (round 2: "325 % more than last week's ~40 min").
        last = (sum(store.running_seconds_by_day(monday - timedelta(days=7),
                                                 monday - timedelta(days=1)).values()) // 60
                if monday - timedelta(days=1) < anchor else 0)
        over_last = last > 0 and total_after > last * 1.10
        over_plan = bool(budget) and total_after > budget * 1.05
        # Workouts of unknown length are not nothing: near the plan's size with
        # them, the week is likely over it (round 2: 160 counted, ~250 real).
        likely_over = bool(blind and budget and total_after >= budget * 0.8)
        if likely_over and not (over_last or over_plan) and not unknown \
                and total_after > total_before:
            notes.append(f"This week would hold ~{total_after} min of running the app can count, "
                         f"and {blind} workout{'s' if blind > 1 else ''} from your Garmin calendar "
                         f"whose length it does not know - with {'them' if blind > 1 else 'it'} the "
                         f"week is likely over the ~{budget} min the plan would give it "
                         f"({_MODE_WORDS.get(mode, mode)}). More at once than about 10 % is where "
                         f"overuse injuries start.")
        if (over_last or over_plan) and not unknown and total_after > total_before:
            notes.append(
                f"This week would hold ~{total_after} min of running"
                + (f" - {round((total_after / last - 1) * 100)} % more than last week's ~{last} min"
                   if over_last else "")
                + (f"; the plan would give it ~{budget} min ({_MODE_WORDS.get(mode, mode)})"
                   if budget else "")
                + (f", and {blind} workout{'s' if blind > 1 else ''} from your Garmin calendar "
                   f"whose length the app does not know {'are' if blind > 1 else 'is'} not counted"
                   if blind else "")
                + ". More at once than about 10 % is where overuse injuries start; I would add "
                  "it over two or three weeks.")
        q_before = done_hard + sum(1 for _, k, _ in before if k == "hard")
        q_after = done_hard + sum(1 for _, k, _ in after if k == "hard")
        if q_after > 2 and q_after > q_before:
            notes.append(f"{q_after} hard sessions this week - the plan holds two at most, so "
                         f"about 80 % of your running stays easy.")
        if mode == "return":
            for d, s in mine:
                if s.kind in planning.HARD_KINDS:
                    notes.append(f"{_when(d)} {s.name}: this is a return week after your pause - "
                                 f"I would keep it easy; the hard sessions come back the week "
                                 f"after.")
        elif q_before > 0 and q_after == 0:
            # What it lost, by name: the session the change takes off. Not the
            # day's `next_stimulus` - that one already counts the session
            # being removed as planned, and named the other kind.
            lost = [own_kinds.get(r.get("workout_id")) for r in replaces
                    if monday <= date.fromisoformat(r["day"]) <= sunday]
            lost = [k for k in lost if k in _STIMULUS_WORDS]
            what = f" - it loses its {_STIMULUS_WORDS[lost[0]]}, the week's stimulus" if lost else ""
            notes.append(f"This week no longer holds a hard session{what}. Without one the week "
                         f"keeps your fitness rather than building it; I would keep it, on "
                         f"another day if this one does not fit.")
        hard_days = {d: k for d, k, _ in after if k in ("hard", "long")}
        hard_days.update({a["day"]: "hard" for a in done if a["hard"]})
        if last_hard and last_hard < monday:
            hard_days.setdefault(last_hard, "hard")
        # ...and the two days either side of the week: a long run on the
        # Sunday before is 24 hours from Monday's intervals (review).
        for lo, hi in ((monday - timedelta(days=2), monday - timedelta(days=1)),
                       (sunday + timedelta(days=1), sunday + timedelta(days=2))):
            for e in store.get_scheduled_workouts(max(lo, anchor), hi):
                k = planning.calendar_kind(e, own_kinds)
                if int(e["schedule_id"]) not in gone and k in ("hard", "long"):
                    hard_days.setdefault(date.fromisoformat(e["day"]), k)
        for d, s in mine:
            if cls(s.kind) == "easy":
                continue
            close = sorted(o for o in hard_days if o != d and abs((o - d).days) < logic.HARD_SPACING_DAYS)
            if close:
                notes.append(f"{_when(d)} {s.name} is {abs((close[0] - d).days) * 24} hours from the "
                             f"{'long run' if hard_days[close[0]] == 'long' else 'hard session'} on "
                             f"{_when(close[0])} - hard days sit 48 hours apart; I would put an easy "
                             f"day between them.")
    return list(dict.fromkeys(notes))


#: How the change's notes name the session the week is due.
_STIMULUS_WORDS = {"vo2max": "VO2max intervals", "threshold": "threshold reps",
                   "steady": "steady block (the VO2max measurement)"}


from . import write_guard as _write_guard

def missing_proposal_error(store: Store, proposal_id: str) -> str:
    """What an apply of an id with no proposal file answers: read-only, so the
    tool layer can say it without asking the write guard for an approval that
    cannot exist (the guard itself only says 'proposal missing')."""
    ids = [x["id"] for x in open_proposals(store)]
    return (f"no proposal {proposal_id}. Open proposals: "
            + (", ".join(ids) if ids else "none - call propose_workout first"))


@_write_guard.controlled('apply')
def apply(store: Store, client, proposal_id: str, *, today: date | None = None) -> dict:
    """Upload, schedule, push, read back, verify - per session, in that order,
    each step recorded before the next, so a failure half-way leaves a
    truthful state rather than a workout on Garmin the app does not know it
    owns. A package is applied session by session and can be applied again to
    finish what is still missing; what did not make it is a warning naming the
    day, and the summary never claims a step that did not happen.

    Returns the updated proposal. Never raises for a Garmin-side failure: the
    text in `error` says what happened and what the athlete can do."""
    anchor = today or paths.today()
    store.reap_stale_claims()
    p = read(proposal_id)
    if p is None:
        return {"id": proposal_id, "status": "unknown", "error": missing_proposal_error(store, proposal_id)}

    # The CLAIMS are the truth about what reached Garmin, not the file: two
    # applies writing the same file can lose each other's ids, and the file is
    # also what a stale reader saw. Reconcile before deciding anything.
    _reconcile(store, p)
    if p.get("status") == "undone":
        return {**p, "error": UNDONE_WORDS.format(when=p.get("undone_at"))}
    pending = [i for i, it in enumerate(p["items"])
               if not _is_placed(it) and not it.get("taken_off_by")]
    # R1-01A review A: never placed again beside an old session whose
    # put-back by an undo has an unknown outcome - it may be back already.
    held = [i for i in pending if _held_by_unclear_restore(p, i)]
    pending = [i for i in pending if i not in held]
    back_on = ", ".join(sorted({str(r.get("day")) for r in p.get("replaces") or []
                                if r.get("restored") == "unknown"}
                               or {str(r.get("day")) for r in p.get("replaces") or [] if r.get("day")}))
    held_words = [f"{p['items'][i]['day']} \"{p['items'][i]['spec'].get('name') or 'session'}\" "
                  f"is not put on Garmin: the session it replaced may be back on {back_on} "
                  f"(the undo's answer from Garmin was lost) - check Garmin Connect first"
                  for i in held]
    if held and not pending and not retry_of(p):
        return {**p, "error": "nothing was written: " + "; ".join(held_words)}
    # A removal Garmin refused is work left too - also once the new session
    # is up (round 2: "apply again to retry" answered "already applied").
    if p.get("status") != "open" and not pending and not retry_of(p):
        done = [str(it["workout_id"]) for it in p["items"] if it.get("workout_id")]
        return {**p, "error": (f"already applied on {p.get('applied_at')}: workout(s) "
                               f"{', '.join(done) or '-'} from {p.get('day')}. "
                               f"Propose again for a new session.")}

    # A proposal file outlives its day, and so does the card's button. Applied
    # late it was uploaded and scheduled on a day that is gone and reported as
    # applied: a session no watch will ever offer. Past sessions are skipped;
    # when nothing else is left, nothing is written at all.
    past = [i for i in pending if date.fromisoformat(p["items"][i]["day"]) < anchor]
    if past and len(past) == len(pending):
        days = ", ".join(sorted({p["items"][i]["day"] for i in past}))
        return {**p, "error": (f"the day of this proposal is in the past ({days}) - nothing was "
                               f"put on the watch. Propose again for a day from today on.")}
    pending = [i for i in pending if i not in past]

    warnings: list[str] = [f"{p['items'][i]['day']} skipped: that day is in the past" for i in past]
    warnings += held_words
    # Each entry is handled ONCE, ever - `removed` records the outcome and is
    # saved with the proposal. A resume that unscheduled again would aim a
    # delete at a calendar id Garmin may have given to something else.
    #
    # And once GLOBALLY, not once per process: the calendar step is claimed the
    # same way a session is, under a reserved index, so two applies racing each
    # other (a click plus a chat, or an impatient second click after the
    # browser's timeout) cannot both send the unschedule. Without it the second
    # one deleted whatever now held that id and then overwrote `removed`.
    todo = [r for r in p.get("replaces", []) if r.get("removed") is None]
    retry_replaces = False
    if todo and not store.claim_proposal_item(proposal_id, REPLACES_CLAIM_INDEX):
        warnings.append("the calendar entries of this proposal are being handled by another "
                        "apply - nothing was removed here")
        todo = []
    # An entry whose last answer was unclear may have come off - and Garmin
    # hands calendar ids out again. It is tried again only against a calendar
    # read fresh from Garmin, never against a mirror that could not be
    # refreshed then (iter).
    # R3-01: an entry whose cancellation went out and has no settled outcome
    # (an ambiguous answer, a lost answer, a crash) is neither sent again nor
    # inferred off from a calendar read: a missing entry does not say WHO took
    # it off, and recording it as removed would let undo put back a session
    # the athlete deleted and let the replacement go up on the strength of a
    # removal nobody confirmed. It waits for operator reconciliation.
    for r in [r for r in todo if _cancel_unresolved(store, r)]:
        r["unclear"], r["cancel_unresolved"] = True, True
        warnings.append(f"\"{r.get('title')}\" on {r.get('day')}: whether it came off is "
                        f"unknown (an earlier cancellation has no settled answer from Garmin) - "
                        f"it is not sent again; check Garmin Connect, operator reconciliation "
                        f"required")
        retry_replaces = True
    todo = [r for r in todo if not r.get("cancel_unresolved")]
    if any(r.get("unclear") for r in todo):
        lo, hi = anchor - timedelta(days=CALENDAR_WINDOW[0]), anchor + timedelta(days=CALENDAR_WINDOW[1])
        try:
            fresh_cal, complete = garmin.fetch_scheduled_workouts(client, lo, hi)
        except Exception:  # noqa: BLE001 — unreadable is "not now", never a guess
            complete = False
        if complete:
            store.replace_scheduled_workouts(fresh_cal, lo, hi)
            # Gone from the calendar read just now. R3-01: what is left here
            # never had a cancellation go out (an unsettled one is set aside
            # above), so the app did NOT take it off - someone else did. Not
            # recorded as this app's removal: undo has nothing to put back.
            for r in [r for r in todo if r.get("unclear")]:
                if _scheduled_workout_id(store, int(r["schedule_id"]), today=anchor) is None:
                    r.update(removed=False, rev=int(r.get("rev") or 0) + 1)
                    r.pop("unclear", None)
                    warnings.append(f"\"{r.get('title')}\" is no longer on {r.get('day')} - it was "
                                    f"not taken off by this app, so an undo puts nothing back")
            todo = [r for r in todo if r.get("removed") is None]
        else:
            for r in [r for r in todo if r.get("unclear")]:
                warnings.append(f"\"{r.get('title')}\" on {r.get('day')}: whether it came off is "
                                f"unclear, and your calendar could not be read to check - try again "
                                f"later")
            todo = [r for r in todo if not r.get("unclear")]
            retry_replaces = True
    skipped = set(past)
    # R1-01A AF-02: an approved replacement is taken off only WHOLE. Before
    # anything is cancelled, every target of each replacement group
    # (`_replacement_groups`: the entries one session takes the place of,
    # joined through shared sessions) is checked with the same positive
    # test the loop below makes. If any target of a group is not as approved
    # (changed, gone, its day or its session's day passed, or an earlier
    # apply found it so), nothing else of that group is taken off: the rest
    # would be a removal without its replacement, which the athlete never
    # approved. Its dependents are refused below (R4-01). The conditional
    # cancellation stays the last-moment check: a target can still change
    # between this check and its cancel (then the card names what came off,
    # with an undo).
    open_ids = {id(r) for r in todo}

    def _not_as_approved(r: dict) -> bool:
        if r.get("removed") is False:
            return True
        if id(r) not in open_ids:
            # R1-01A AH-02: a member whose cancellation outcome is open (never
            # sent again) may or may not be off - it spoils its group exactly
            # as a changed target does (invariant B: losing the answer never
            # permits more). One unclear and not re-read now (the calendar
            # could not be read) holds the rest back for this apply (below).
            return bool(r.get("removed") is None and not r.get("restored")
                        and r.get("cancel_unresolved"))
        if r.get("for_item") in skipped or str(r.get("day") or "") < anchor.isoformat():
            return True
        return not _target_as_approved(store, r, today=anchor)

    for group in _replacement_groups(p):
        spoilt = [r for r in group if _not_as_approved(r)]
        if not spoilt:
            continue
        for r in [r for r in group if id(r) in open_ids and all(r is not x for x in spoilt)]:
            # Nothing is sent for it: it holds no other change's day (F-2,
            # `_hold_state`). `rev` so the save (`_finish`) keeps it.
            r.update(removed=False, withheld=True, rev=int(r.get("rev") or 0) + 1)
            warnings.append(
                f"did NOT remove \"{r.get('title')}\" from {r.get('day')}: it is part of a "
                f"replacement that can no longer be made as approved ("
                + ", ".join(f"\"{x.get('title')}\" on {x.get('day')}" for x in spoilt)
                + " is not as approved) - it stays; file a new change")
    # R1-01A AH-03: once a member of a group did not come off in THIS apply,
    # the rest of that group is not sent a cancellation. Refused for good
    # (`removed=False`): withheld like the preflight. Open for a retry
    # (`removed=None`): the rest waits for that retry, nothing flagged.
    group_of = {id(r): gi for gi, g in enumerate(_replacement_groups(p)) for r in g}
    broken: dict[int, str] = {
        group_of[id(r)]: "open" for r in p.get("replaces") or []
        if id(r) in group_of and id(r) not in open_ids and r.get("removed") is None
        and not r.get("restored") and r.get("unclear")}
    prev = None
    for r in todo:
        if prev is not None and prev.get("removed") is not True and not prev.get("withheld"):
            gi = group_of.get(id(prev))
            if gi is not None and broken.get(gi) != "final":
                broken[gi] = "final" if prev.get("removed") is False else "open"
        prev = r
        if r.get("withheld"):
            continue
        gi = group_of.get(id(r))
        if gi in broken and r.get("removed") is None:
            if broken[gi] == "final":
                r.update(removed=False, withheld=True, rev=int(r.get("rev") or 0) + 1)
                warnings.append(
                    f"did NOT remove \"{r.get('title')}\" from {r.get('day')}: it is part of a "
                    f"replacement that can no longer be made as approved (another entry of it "
                    f"did not come off) - it stays; file a new change")
            else:
                retry_replaces = True
                warnings.append(
                    f"did NOT remove \"{r.get('title')}\" from {r.get('day')} yet: another entry "
                    f"of the same replacement did not come off - apply again to retry both")
            continue
        sid, wid_was = int(r["schedule_id"]), r.get("workout_id")
        if r.get("for_item") in skipped:
            r["removed"] = False
            warnings.append(f"did NOT remove \"{r.get('title')}\" from {r.get('day')}: the day it "
                            f"moves to ({p['items'][r['for_item']]['day']}) has passed - it stays")
            continue
        # A day that has passed is not changed: a removal filed for Tuesday
        # and clicked on Thursday took Tuesday's entry off - and undo puts
        # nothing back on a past day (security review).
        if str(r.get("day") or "") < anchor.isoformat():
            r["removed"] = False
            warnings.append(f"did NOT remove \"{r.get('title')}\" from {r.get('day')}: that day "
                            f"has passed")
            continue
        now_is = _scheduled_workout_id(store, sid, today=anchor)
        # POSITIVE check: touch it only while the mirror still shows the entry
        # the athlete agreed to replace. Unknown is not permission.
        first_look = not int(r.get("rev") or 0) and not r.get("unclear")
        r["rev"] = int(r.get("rev") or 0) + 1
        if not _target_as_approved(store, r, today=anchor):
            r["removed"] = False
            moved = now_is is not None and now_is == wid_was
            if now_is is None and first_look:
                # R1-01A AF-03: the FIRST look found nothing under the
                # approved calendar id - gone before this change did
                # anything; nothing was or will be sent for it. It holds
                # no other change's day (`_hold_state`); its own sessions
                # are still refused (R4-01).
                r["target_gone"] = True
            if now_is is None and not first_look and _own_cancel_unproven(store, proposal_id, sid):
                # R1-01A AJ-05: gone after THIS change's own cancellation of
                # it was sent and its answer did not prove anything - that
                # cancellation may be what took it off. Never "remove it
                # yourself" (it is not there to remove).
                warnings.append(
                    f"did NOT remove schedule {sid} (\"{r.get('title')}\"): it is no longer on "
                    f"the calendar - this change's earlier cancellation of it, whose answer was "
                    f"lost, may have taken it off. The session that replaces it is not put on "
                    f"Garmin; check {r.get('day')} in Garmin Connect")
                continue
            warnings.append(
                f"did NOT remove schedule {sid} (\"{r.get('title')}\"): the calendar no longer "
                f"shows the entry the proposal was built on"
                + (f" (it is no longer on {r.get('day')}: moved to "
                   f"{_scheduled_day(store, sid, today=anchor)})" if moved else "")
                + " - remove it yourself if you still want it gone")
            continue
        try:
            garmin.unschedule(client, sid)
        except Exception as exc:  # noqa: BLE001 — the old entry stays, say so
            # Open for another apply either way: it is checked against the
            # calendar mirror first (refreshed below), so an entry that did
            # come off is not aimed at twice (review: a refusal was stored for
            # good, and an unclear answer was offered again as "stays").
            r["removed"] = None
            retry_replaces = True
            r["unclear"] = not _created_nothing(exc)
            if _created_nothing(exc):
                # R3-02: the session that replaces it waits (below) - never
                # both on the calendar.
                # R1-01A AJ-05: only a `Denied` PROVES it is still there; a
                # class-name hint (a refused connection, an `SSLError` after
                # Garmin took it off) does not - never "still on the calendar".
                waits = " and the session that replaces it waits" if p["items"] else ""
                if isinstance(exc, _write_guard.Denied):
                    stays = f"it is still on the calendar{waits}"
                else:
                    stays = (f"Garmin's answer did not prove whether it came off{waits}; it is "
                             f"checked against your calendar first")
                warnings.append(f"could not remove \"{r.get('title')}\" from {r.get('day')} "
                                f"({_why(exc)}) - {stays}; apply again to retry")
            elif _cancel_unresolved(store, r) or _ambiguous_in_chain(exc):
                r["cancel_unresolved"] = True
                warnings.append(f"unclear whether \"{r.get('title')}\" came off {r.get('day')} "
                                f"({type(exc).__name__}) - it is not sent again; check Garmin "
                                f"Connect, operator reconciliation required")
            else:
                warnings.append(f"unclear whether \"{r.get('title')}\" came off {r.get('day')} "
                                f"({type(exc).__name__}) - apply again: it is checked against your "
                                f"calendar first")
            continue
        r["removed"], r["restored"] = True, None
        r.pop("unclear", None)
        # Taken off again after an undo had put it back: the next undo may
        # put it back again. R1-01A review: never a put-back claim whose
        # outcome is open ('sending'/'unknown') - `release_proposal_item`
        # deletes whatever state it finds, and that claim is what stops a
        # second put-back being sent.
        if store.claim_state(proposal_id, RESTORE_CLAIM_INDEX) not in ("sending", "unknown"):
            store.release_proposal_item(proposal_id, RESTORE_CLAIM_INDEX)
        log.info("unscheduled %s (workout %s) for proposal %s", sid, wid_was, proposal_id)
        _after_removal(store, r, proposal_id, warnings)
    # Saved BEFORE the first upload: an unschedule that happened must not be
    # forgotten because the upload after it failed. Through `_finish`, not a
    # raw dump - a concurrent apply may have recorded something in between.
    if todo:
        p = _finish(store, proposal_id, p, warnings)
    # ...and only then open for another try: released before the save, a
    # concurrent apply could read the old file and take the others off again.
    if retry_replaces:
        store.release_proposal_item(proposal_id, REPLACES_CLAIM_INDEX)

    failed_first: str | None = None
    # R3-02: a session that takes the place of an entry is put on Garmin only
    # once that entry is CONFIRMED off. Refused, unclear, unsettled or not
    # tried (another apply holds it): the replacement waits, never both on
    # the calendar. Sessions that replace nothing go ahead.
    # R4-01: ONE positive-evidence rule (`_removal_established`). Not "not
    # None": an entry that ended removed=False (the calendar no longer held
    # the approved target, it went without our cancellation, its day was
    # skipped) is not off by OUR confirmed cancellation either, and the
    # session that takes its place is refused - never quietly turned into an
    # addition beside it.
    later = _last_schedule_of_workout(store)
    state_of = {id(r): _hold_state(store, proposal_id, r, own=True, later=later)
                for r in p.get("replaces") or []}
    not_off = [r for r in p.get("replaces") or [] if state_of[id(r)] is not None]
    # Owner decision (Option A): a session another live proposal's removal on
    # the same day has not confirmed off waits too - deterministic, by day.
    elsewhere = _removals_elsewhere(store, proposal_id, {p["items"][i]["day"] for i in pending})
    waiting = [i for i in pending
               if _depends_on(p, i, not_off) or p["items"][i]["day"] in elsewhere]
    for i in waiting:
        it = p["items"][i]
        rel = [r for r in not_off if _depends_on(p, i, [r])]
        other = elsewhere.get(it["day"], [])
        unsettled = any(state_of[id(r)] == "unsettled" for r in rel) or \
            any(o["state"] == "unsettled" for o in other)
        refused = [r for r in rel if state_of[id(r)] == NOT_REMOVED] + \
            [o for o in other if o["state"] == NOT_REMOVED]
        # RV4-10: only THIS proposal's own NOT_REMOVED removal makes it final.
        # Another proposal's holds the day while that change stands (until it
        # is undone or the day has passed, N-3) - refused now, not for good.
        own_refused = any(state_of[id(r)] == NOT_REMOVED for r in rel)
        # R1-01A AJ-05: an own removal that ended NOT_REMOVED while this
        # change's earlier cancellation of it has an unproven answer - it may
        # be THAT cancellation which took the entry off. Never "not taken off
        # by this app" there.
        own_lost = [r for r in rel if state_of[id(r)] == NOT_REMOVED and r.get("schedule_id")
                    and _own_cancel_unproven(store, proposal_id, r["schedule_id"])]
        # RV4-13: and only while that change CAN be undone; if it cannot, the
        # hold lasts until the day has passed - this session cannot go on it.
        stuck = [o for o in other if o["state"] == NOT_REMOVED and o.get("undoable") is False]
        # Visible in the proposal's execution state: which removal holds it.
        it["held_by"] = ([{"proposal": proposal_id, "schedule_id": r.get("schedule_id"),
                           "day": r.get("day"), "state": state_of[id(r)]} for r in rel]
                         + [{"proposal": o["proposal"], "schedule_id": o["schedule_id"],
                             "day": it["day"], "state": o["state"]} for o in other])
        what = [f"\"{r.get('title')}\" on {r.get('day')}" for r in rel] + \
               [f"\"{o['title']}\" on {it['day']} (proposal {o['proposal']}, "
                + ("not removed as approved" if o["state"] == NOT_REMOVED else o["state"])
                + (f"; day from {o['day_source']}" if o.get("day_source") not in
                   (None, "proposal", "Garmin's calendar row") else "") + ")"
                for o in other]
        warnings.append(
            f"{it['day']} \"{it['spec'].get('name') or 'session'}\" is not put on Garmin: "
            + ", ".join(what)
            + (" may still be on the calendar (Garmin's answer was not settled) - check Garmin "
               "Connect; operator reconciliation required" if unsettled else
               " is no longer on the calendar, and this change's earlier cancellation of it, "
               "whose answer was lost, may be what took it off - this session is NOT added on "
               "its own; the change can no longer be made as approved - check that day in "
               "Garmin Connect and file a new change if you still want it" if own_lost else
               " was not taken off by this app (the calendar no longer held what was approved, "
               "or it was skipped) - this session is NOT added beside it; the change can no "
               "longer be made as approved - file a new change" if own_refused else
               " was not taken off as approved by that change, and that change cannot be "
               "undone - this session is NOT added beside it and cannot go on "
               f"{it['day']} - file a new change for another day if you still want it"
               if stuck else
               " was not taken off as approved by that change - this session is NOT added "
               "beside it while that change stands (until it is undone or its day has passed)"
               if refused else
               # R1-01A AF-04: what the app knows, never "has not come off" -
               # the ledger may confirm the cancellation while a later
               # scheduling (a put-back) leaves it unresolved.
               # R1-01A AJ-04: "attempted", not "may have brought it back" -
               # an exactly declined put-back brought nothing back.
               " is not confirmed off as far as this app can tell (no confirmed cancellation, or "
               "a put-back of it was attempted after it) - it is put on only once that is "
               "confirmed off"))
        if unsettled and not failed_first:
            failed_first = ("not complete: a session that replaces an entry is not put on Garmin "
                            "while that entry may still be on the calendar - check Garmin Connect")
        elif own_lost and not failed_first:
            failed_first = ("not complete: a session that replaces an entry was not put on "
                            "Garmin - that entry is gone from the calendar, perhaps taken off "
                            "by this change's earlier cancellation whose answer was lost; check "
                            "Garmin Connect and file a new change if you still want it")
        elif own_refused and not failed_first:
            failed_first = ("not complete: a session that replaces an entry was not put on "
                            "Garmin because that entry was not taken off as approved - file a "
                            "new change")
        elif stuck and not failed_first:
            failed_first = ("not complete: a session is not put on Garmin - another change's "
                            "removal on its day was not taken off as approved and that change "
                            "cannot be undone - file a new change for another day")
        elif refused and not failed_first:
            failed_first = ("not complete: a session is not put on Garmin while another "
                            "change's removal on its day was not taken off as approved - it "
                            "waits until that change is undone or the day has passed")
        elif not failed_first and any(r.get("removed") is True for r in rel):
            # R1-01A AJ-04: the file says the entry came off, the ledger holds
            # a put-back attempted after it - a held session is never a quiet
            # success there. (A cancellation that failed in THIS apply is
            # already told, with its retry, in the warnings.)
            failed_first = ("not complete: a session that replaces an entry is not put on "
                            "Garmin - that entry is not confirmed off as far as this app can "
                            "tell (a put-back of it was attempted after it came off)")
    for i in pending:
        if i not in waiting:
            p["items"][i]["held_by"] = []      # cleared on save (`_finish`)
    pending = [i for i in pending if i not in waiting]
    for idx in pending:
        it = p["items"][idx]
        spec = planning.from_json(it["spec"])
        day = date.fromisoformat(it["day"])
        if it.get("workout_id"):
            # Uploaded on an earlier run, never given a day. Finish THAT step
            # instead of uploading the session a second time.
            _place(store, client, proposal_id, idx, it, spec, day, warnings)
            continue
        if not store.claim_proposal_item(proposal_id, idx):
            if store.claim_state(proposal_id, idx) == "unknown":
                it["upload_unknown"] = True
                warnings.append(f"{day} \"{spec.name}\": an earlier apply may have uploaded it "
                                f"already - look for it in your Garmin library")
            else:
                warnings.append(f"{day} \"{spec.name}\" skipped: another apply of this proposal "
                                f"is already handling it")
            continue
        store.mark_proposal_item_sending(proposal_id, idx)
        try:
            wid = garmin.upload_workout(client, spec)
        except Exception as exc:  # noqa: BLE001 — reported, the athlete decides
            log.warning("upload failed for proposal %s item %s: %r", proposal_id, idx, exc)
            # R1-01A R4-T4 (Owner decision 2026-11-21, Option A): only a
            # `Denied` PROVES nothing was uploaded - raised by the write guard
            # before the request (`effect` refuses before calling the
            # provider). A class-name hint (`_created_nothing`, unchanged) is
            # no proof: Garmin can create the workout and lose the answer as
            # an `SSLError`. Such an upload stays unknown - claim kept
            # `unknown`, `upload_unknown`, never uploaded again in-app.
            if isinstance(exc, _write_guard.Denied):
                store.release_proposal_item(proposal_id, idx)
                if not failed_first and idx == pending[0]:
                    failed_first = f"upload failed: {type(exc).__name__}: {exc}"
                warnings.append(f"{day} \"{spec.name}\" NOT uploaded: {type(exc).__name__}: "
                                f"{exc} - apply the proposal again to retry just this one")
            else:
                store.mark_proposal_item_unknown(proposal_id, idx)
                it["upload_unknown"] = True
                if not failed_first and idx == pending[0]:
                    failed_first = (f"upload failed: {type(exc).__name__}: {exc} - its outcome "
                                    f"is unknown, Garmin may have created it; it is not "
                                    f"uploaded again")
                warnings.append(f"{day} \"{spec.name}\": {type(exc).__name__}: {exc} - it is "
                                f"unclear whether Garmin created it; it is not uploaded again - "
                                f"look for \"{spec.name}\" in your Garmin library")
            continue
        # R1-01A AI-01: the claim and the app's record in ONE transaction.
        store.record_claimed_workout(proposal_id, idx, wid, name=spec.name, kind=spec.kind,
                                     spec_json=json.dumps(it["spec"]))
        it["workout_id"] = wid
        p["status"] = "applied"
        # Ours from this moment, whatever follows - saved through the SAME
        # merging path as the final write. A plain dump of the local copy here
        # erased what a concurrent apply had just recorded, which is the bug
        # `_finish` exists to prevent, reintroduced four lines further down.
        p = _finish(store, proposal_id, p, warnings)
        it = p["items"][idx]
        log.info("uploaded workout %s (\"%s\") for proposal %s", wid, spec.name, proposal_id)

        _place(store, client, proposal_id, idx, it, spec, day, warnings)

    # The Today tab reads the mirror; refresh the window so the new entries are
    # there now, not after the next sync.
    start, end = anchor - timedelta(days=CALENDAR_WINDOW[0]), anchor + timedelta(days=CALENDAR_WINDOW[1])
    try:
        entries, complete = garmin.fetch_scheduled_workouts(client, start, end)
        if complete:
            store.replace_scheduled_workouts(entries, start, end)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"calendar mirror not refreshed ({type(exc).__name__}); ↻ or the "
                        f"next sync will show it")

    # A change that only takes sessions off has done nothing when none came
    # off: say so, never a quiet success.
    unsure_off = [r for r in p.get("replaces") or []
                  if r.get("removed") is None and (r.get("unclear") or r.get("cancel_unresolved"))]
    if not p["items"] and unsure_off and not any(r.get("removed") for r in p.get("replaces") or []):
        # R3 review F2: an unsettled cancellation is not "nothing": it may
        # have come off. Never said as a no-op.
        failed_first = ("not complete - unclear whether it came off the calendar (Garmin did not "
                        "confirm): " + "; ".join(f"\"{r.get('title')}\" on {r.get('day')}"
                                                 for r in unsure_off)
                        + " - check Garmin Connect")
    elif not p["items"] and not any(r.get("removed") for r in p.get("replaces") or []):
        failed_first = "nothing was taken off the calendar: " + (
            "; ".join(w for w in warnings if w.startswith(("did NOT", "could not", "unclear")))
            or "; ".join(f"\"{r.get('title')}\" on {r.get('day')} stays" for r in p.get("replaces") or [])
            or "nothing to take off")
    done = _finish(store, proposal_id, p, warnings)
    return {**done, "error": failed_first} if failed_first else done


def _place(store: Store, client, proposal_id: str, idx: int, it: dict,
           spec, day: date, warnings: list[str]) -> None:
    """Give an uploaded session a day, push it, read it back. Shared by the
    first apply and by a resume that found the upload done and the rest not."""
    wid = int(it["workout_id"])
    if it.get("placed_unrecorded"):
        # R1-01A AI-01: Garmin confirmed it on the calendar; the app's record
        # lost the calendar id. Never scheduled a second time.
        warnings.append(f"{day} \"{spec.name}\": Garmin confirmed it on the calendar, but this "
                        f"app's record of that entry was lost - it is not sent again; look at "
                        f"{day} in your Garmin calendar")
        return
    # Verify before scheduling or requesting device delivery. A library copy
    # with altered executable semantics is never promoted to a calendar entry.
    try:
        problems = garmin.verify(spec, garmin.read_back(client, wid))
    except Exception as exc:
        problems = [f"could not read back executable workout: {type(exc).__name__}: {exc}"]
    it['verified'] = not problems
    if problems:
        warnings.extend(f'MISMATCH on Garmin, {day} "{spec.name}": {x}' for x in problems)
        return
    # R1-01A AH-04: never scheduled again while the ledger holds a scheduling
    # of this workout whose outcome is open - Garmin may have filed it and
    # lost the answer. Only a proven no-op (`_scheduled_nothing`, a `Denied`)
    # settles one. Checked before the claim: a claim released by an older
    # version, or by hand, grants nothing here.
    if _open_scheduling_of(store, wid):
        it["schedule_unknown"] = True
        warnings.append(f"{day} \"{spec.name}\": an earlier attempt to put it on the calendar "
                        f"has no confirmed outcome - it may be there already and is not sent "
                        f"again; look at {day} in your Garmin calendar")
        return
    # The scheduling has its own claim, so two resumes cannot both put the same
    # workout on the calendar twice.
    if not store.claim_proposal_item(proposal_id, SCHEDULE_CLAIM_BASE - idx):
        if store.claim_state(proposal_id, SCHEDULE_CLAIM_BASE - idx) == "unknown":
            it["schedule_unknown"] = True
            warnings.append(f"{day} \"{spec.name}\": an earlier apply may have put it on the "
                            f"calendar already - look at {day} in your Garmin calendar")
        else:
            warnings.append(f"{day} \"{spec.name}\": another apply is scheduling it")
        return
    # The same rule as the upload: the claim goes back only for a failure that
    # PROVES nothing was placed. Garmin can file the calendar entry and lose the
    # answer; "apply again" after that was a second entry on the same day.
    store.mark_proposal_item_sending(proposal_id, SCHEDULE_CLAIM_BASE - idx)
    try:
        # A valid calendar id or an exception: an answer without a valid id
        # is `IncompleteReceipt`, unclear below, never a placement (R2-01).
        sid = garmin.schedule(client, wid, day)
        placed_nothing = False
    except Exception as exc:  # noqa: BLE001
        sid = None
        # R1-01A AH-04 (supersedes AG-03): only a `Denied` PROVES nothing was
        # placed (raised before the request, or the provider's exact False).
        # A class-name hint or a status is no proof - a real TLS error after
        # Garmin filed the entry is called `SSLError` - so the claim is kept
        # `unknown` and nothing is scheduled again (invariant F).
        placed_nothing = isinstance(exc, _write_guard.Denied)
        if isinstance(exc, _write_guard.IncompleteReceipt):
            # R2-01: Garmin answered, without a calendar id - the entry may be there.
            warnings.append(f"\"{spec.name}\" uploaded, but Garmin returned no calendar id - "
                            f"it is unclear whether it is on {day} - look at your Garmin "
                            f"calendar before applying again")
        elif placed_nothing:
            warnings.append(f"\"{spec.name}\" uploaded but NOT scheduled: "
                            f"{type(exc).__name__}: {exc} - apply the proposal again to give it "
                            f"a day")
        else:
            warnings.append(f"\"{spec.name}\" uploaded; whether it is on {day} is unclear "
                            f"({type(exc).__name__}: {exc}) - it is not sent again; look at {day} "
                            f"in your Garmin calendar")
    if sid is None and placed_nothing:
        store.release_proposal_item(proposal_id, SCHEDULE_CLAIM_BASE - idx)
    elif sid is None:
        store.mark_proposal_item_unknown(proposal_id, SCHEDULE_CLAIM_BASE - idx)
        it["schedule_unknown"] = True
    if sid is None:
        store.record_workout(wid, name=spec.name, kind=spec.kind, spec_json=json.dumps(it["spec"]),
                             schedule_id=None, scheduled_day=day)
    else:
        # R1-01A AI-01: the claim `done` and the calendar id on record in ONE
        # transaction. As two, a kill between them left a confirmed placement
        # that no reader saw (claim done, record empty): the undo put the
        # replaced session back beside it and closed the proposal `undone`.
        # Killed before the commit, the claim stays `sending` (RV4-08).
        store.record_claimed_workout(proposal_id, SCHEDULE_CLAIM_BASE - idx, wid, name=spec.name,
                                     kind=spec.kind, spec_json=json.dumps(it["spec"]),
                                     schedule_id=sid, scheduled_day=day)
    it["schedule_id"] = sid
    log.info("scheduled workout %s on %s as %s", wid, day, sid)
    try:
        garmin.push_to_device(client, wid)
        it["pushed"] = True
    except Exception as exc:  # noqa: BLE001 — the watch may simply be off
        it["pushed"] = False
        warnings.append(f"\"{spec.name}\" not pushed to the watch ({type(exc).__name__}) - it "
                        f"syncs from the calendar on the next connection")
    try:
        problems = garmin.verify(spec, garmin.read_back(client, wid))
    except Exception as exc:  # noqa: BLE001
        problems = [f"could not read the workout back: {type(exc).__name__}: {exc}"]
    it["verified"] = not problems
    warnings.extend(f"MISMATCH on Garmin, {day} \"{spec.name}\": {x}" for x in problems)


def _placed_unrecorded(store: Store, p: dict) -> set[int]:
    """R1-01A AI-01, read-only: indices of the sessions of `p` that Garmin
    CONFIRMED on the calendar while neither the app's record nor the file
    holds the calendar id - the state a kill between the scheduling claim's
    `done` and the record left behind before both went into one transaction
    (`Store.record_claimed_workout`). Durable evidence, either of:

    - this proposal's CONFIRMED apply-side `schedule` receipt (S, W) for the
      session's workout W, with no later CONFIRMED `unschedule` of exactly
      (S, W) by anyone (this undo, another change's cancellation);
    - the session's scheduling claim `done` for W with no confirmed
      `unschedule` of W after this proposal's last apply-side scheduling of
      W (a claim the AF-01 replay has not released yet is not counted).

    Such a session is placed as far as anyone knows: never absent. It is an
    uncertain day (`_uncertain_items`), never pending, never re-sent, and an
    undo neither puts a replaced entry back beside it nor closes `undone`."""
    pid = p.get("id")
    if not pid:
        return set()
    rows = _ledger_rows(store, "operation IN ('schedule','unschedule') AND outcome='confirmed'")

    def ev_int(e, k):
        try:
            return int(e["evidence"][k])
        except (KeyError, TypeError, ValueError):
            return None
    out: set[int] = set()
    for idx, it in enumerate(p.get("items") or []):
        if it.get("schedule_id"):
            continue
        try:
            wid = int(it.get("workout_id"))
        except (TypeError, ValueError):
            continue
        mine = [e for e in rows if e["operation"] == "schedule" and e["proposal"] == pid
                and e["action"] == "apply" and ev_int(e, "workout_id") == wid]
        offs = [e for e in rows if e["operation"] == "unschedule" and ev_int(e, "workout_id") == wid]
        live = any(ev_int(m, "provider_schedule_id") is not None and not any(
            o["seq"] > m["seq"] and ev_int(o, "schedule_id") == ev_int(m, "provider_schedule_id")
            for o in offs) for m in mine)
        if not live and store.schedule_claim_holder(pid, idx) == ("done", wid):
            since = max((m["seq"] for m in mine), default=-1)
            live = not any(o["seq"] > since for o in offs)
        if live:
            out.add(idx)
    return out


def _open_scheduling_of(store: Store, workout_id: int) -> bool:
    """R1-01A AH-04, read-only: the ledger holds an `unknown` `schedule` of
    this workout (any proposal, apply or undo side) that is not a proven
    no-op (`_scheduled_nothing`). Such a scheduling may have been filed."""
    for e in _ledger_rows(store, "operation='schedule' AND outcome='unknown'"):
        try:
            if int(e["evidence"]["workout_id"]) != int(workout_id):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        if not _scheduled_nothing(e):
            return True
    return False


def _undo_scope(store: Store, p: dict, anchor: date) -> tuple[list[dict], list[dict], list[dict]]:
    """What an undo of the (reconciled) proposal `p` acts on, read-only:
    `(placed, unproven, to_restore)` - the sessions it placed, the removals
    the file calls done but the ledger does not establish (they refuse the
    whole undo), and the removed entries it would put back.

    R4-01: only an ESTABLISHED removal is put back (`_removal_established`).
    One the file calls removed but the ledger does not confirm - or that a
    later scheduling of its workout may have undone - is neither put back
    nor ignored: the whole undo is refused before any write. Shared by
    `undo` and `can_be_undone` (RV4-13), so the two cannot drift."""
    pid = p["id"]
    placed = [it for it in p["items"] if it.get("schedule_id")]
    later = _last_schedule_of_workout(store)
    taken = [r for r in p.get("replaces", []) if r.get("removed") is True
             and not r.get("restored") and r.get("workout_id")]
    unproven = [r for r in taken if str(r.get("day") or "") >= anchor.isoformat()
                and not _removal_established(store, pid, r, later)]
    to_restore = [r for r in taken if _removal_established(store, pid, r, later)
                  or str(r.get("day") or "") < anchor.isoformat()]
    return placed, unproven, to_restore


def can_be_undone(store: Store, p: dict, anchor: date | None = None) -> bool:
    """RV4-13: whether an undo of `p` gets past its OWN early refusals - not
    undone already, no unproven removal, something placed or to put back
    (`undo`'s "nothing of this proposal is on the calendar"). The later
    preflights (adapter capability, today's decision, other proposals'
    placements) may still refuse a particular undo. Read-only on `p`, which
    must be a reconciled read."""
    if p.get("status") == "undone" or p.get("undone_at"):
        return False
    placed, unproven, to_restore = _undo_scope(store, p, anchor or paths.today())
    return not unproven and bool(placed or to_restore)


@_write_guard.controlled('undo')
def undo(store: Store, client, proposal_id: str, *, today: date | None = None) -> dict:
    """Take an applied proposal back off the calendar.

    The counterpart the write path was missing: a session could go onto the
    watch and never come off it again, which makes the first real write a
    one-way door - and a one-way door is the reason a first real write does
    not get made. It UNSCHEDULES; the workout stays in the athlete's Garmin
    library, because deleting is a door of its own and v1 does not open it.

    Only sessions THIS proposal placed, and only those this app uploaded -
    `runcoach_workouts` is the record, and a calendar id that no longer holds
    our workout belongs to something else by now."""
    anchor = today or paths.today()
    p = read(proposal_id, store)
    if p is None:
        return {"id": proposal_id, "status": "unknown",
                "error": f"no proposal {proposal_id} - nothing to take back"}
    _reconcile(store, p)
    if p.get("status") == "undone":
        return {**p, "error": UNDONE_WORDS.format(when=p.get("undone_at"))}
    placed, unproven, to_restore = _undo_scope(store, p, anchor)
    if unproven:
        return {**p, "error": ("undo refused, nothing was changed: that "
                               + ", ".join(f"\"{r.get('title')}\" on {r.get('day')}"
                                           for r in unproven)
                               + " came off is not established by a confirmed cancellation "
                                 "(or it may be back on the calendar) - nothing is put back. "
                                 "Check Garmin Connect")}
    # R1-01A audit P1-01: a session whose upload or scheduling answer was lost
    # may be on the calendar. It is not taken off here (no read-then-delete,
    # no retry), its claim is kept, and the undo is not complete while it
    # stands.
    unsure_items = _uncertain_items(store, proposal_id, p)
    if not placed and not to_restore:
        # R1-01A review C/D: the same uncertainty the card and the route see.
        days = _uncertain_days(store, proposal_id, p)
        if days:
            place, off = _uncertain_split(store, proposal_id, p)
            back_only = _put_back_only_days(store, proposal_id, p)
            said = []
            # R1-01A AJ-07: a confirmed session whose record was lost is
            # said as confirmed, never "Garmin did not confirm".
            unrec = {str(it.get("day")) for it in p["items"] if it.get("placed_unrecorded")}
            said += [_unrecorded_words(it) for it in p["items"] if it.get("placed_unrecorded")]
            ours = [d for d in place if d not in back_only and d not in unrec]
            if ours:
                said.append(f"{', '.join(ours)} may still hold a session of it - Garmin did not "
                            f"confirm the outcome. Check Garmin Connect and take it off there if "
                            f"it is")
            said += [_BACK_WORDS.format(day=d) for d in place if d in back_only]
            if off:
                said.append(_OFF_WORDS.format(days=", ".join(off)))
            return {**p, "uncertain_days": days, "uncertain_place_days": place,
                    "uncertain_cancel_days": off,
                    "error": (("nothing of this proposal is on this app's record of the "
                               "calendar" if unrec else
                               "nothing of this proposal is confirmed on the calendar")
                              + "; " + "; ".join(said) + "; this undo is not complete")}
        return {**p, "error": ("nothing of this proposal is on the calendar"
                               + (" any more" if p.get("status") == "applied" else ""))}
    if placed and not garmin.can_cancel_safely(type(client)):
        # R1-01A D1/D4: taking a session off needs a safe conditional
        # cancellation. Refused whole and up front - nothing is half undone.
        return {**p, "error": f"{garmin.CANNOT_CANCEL}. Take it off in Garmin Connect yourself; "
                              f"this change stays as it is"}
    # R1-01A audit P1-02: what would be put back must be allowed by today's
    # native decision and check-in - asked BEFORE anything is taken off, with
    # the same per-session check the schedule effect makes. Refused whole: the
    # replacement stays, nothing on Garmin changes.
    live = [r for r in to_restore if str(r.get("day") or "") >= anchor.isoformat()]
    why = _write_guard.restore_refusal(store, p, live, today=anchor) if live else None
    if why:
        return {**p, "error": ("undo refused, nothing was changed: putting back "
                               + ", ".join(f"\"{r.get('title')}\" on {r.get('day')}" for r in live)
                               + f" is not allowed now ({why}). The current session stays on "
                                 f"your calendar")}
    # R3 final review F-4: undo is symmetric with apply across proposals. An
    # entry is not put back on a day where ANOTHER proposal placed a session
    # after this entry was confirmed off (ledger order) and that session is
    # still there - that session may be what took its place. Refused whole,
    # before anything is written. A session placed before the removal does
    # not block; the in-proposal rule (P1-03, below) is unchanged.
    # R1-01A AH-05: this proposal's OWN session that this undo takes off is
    # not "another change's placement", even when another change's undo put
    # it back (a same-day chain undone newest first). Ledger identity: its
    # workout has this proposal's confirmed apply-side scheduling.
    ours_now = {w["workout_id"] for w in store.own_workouts() if w["workout_id"]}
    taking_off = {(int(it["schedule_id"]), int(it["workout_id"])) for it in placed
                  if it.get("workout_id") in ours_now
                  and str(it.get("day") or "") >= anchor.isoformat()}
    beside = _placed_after_removal(store, proposal_id, live, taking_off=taking_off)
    if beside:
        holders = sorted({o.split(" (")[0] for _, os in beside for o in os})
        all_undone = all((read(h, store) or {}).get("status") == "undone" for h in holders)
        return {**p, "error": ("undo refused, nothing was changed: putting back "
                               + ", ".join(f"\"{r.get('title')}\" on {r.get('day')}"
                                           for r, _ in beside)
                               + " would sit beside a session another change placed - or may "
                                 "have placed, Garmin's answer not settled - there after it came "
                                 "off (" + ", ".join(sorted({o for _, os in beside for o in os}))
                               + "). Nothing on your calendar changed; "
                               + ("that change is already undone, yet what it placed is still on "
                                  "record there - check Garmin Connect" if all_undone else
                                  "undo that change first, or check Garmin Connect where its "
                                  "outcome is unknown"))}
    # R1-01A AH-01: "moved on" is decided BEFORE anything is taken off and
    # refuses the whole undo - nothing written. Decided after the take-off
    # loop (883b215), the undo took its own session off and only then
    # refused the put-back: both gone, no undo left.
    if to_restore:
        moved = {}
        for it in p["items"]:
            by = _moved_on_by(store, proposal_id, it)
            if it.get("taken_off_by"):
                by = sorted(set(by) | {f"{it['taken_off_by']} (took it off)"})
            if by:
                moved[it.get("day")] = by
        if moved:
            unknown = any("outcome unknown" in b for bs in moved.values() for b in bs)
            return {**p, "error": (
                "undo refused, nothing was changed: putting back "
                + ", ".join(f"\"{r.get('title')}\" on {r.get('day')}" for r in to_restore)
                + ": a later change moved it on - the session that took its place ("
                + "; ".join(f"{d}: " + ", ".join(bs) for d, bs in sorted(moved.items()))
                + "). " + ("Garmin did not confirm whether that cancellation went through: "
                           "look at your Garmin calendar - this undo cannot be completed until "
                           "the outcome is settled (operator reconciliation)" if unknown else
                           "Undo that change first"))}
    # R2-02: what is put back must still be exactly the session the athlete
    # approved - read back from Garmin, the same workout, verified against
    # its approved spec - and the adapter must be able to put it back only
    # if that content is unchanged at the moment of scheduling (atomic
    # conditional scheduling). Asked BEFORE anything is taken off; refused
    # whole, nothing written. Read-only calls only.
    digests: dict[int, str] = {}
    if live:
        why = _restore_content_refusal(store, client, live, digests)
        if why:
            return {**p, "error": ("undo refused, nothing was changed: putting back "
                                   + ", ".join(f"\"{r.get('title')}\" on {r.get('day')}"
                                               for r in live)
                                   + f" is not safe ({why}). The current session stays on "
                                     f"your calendar")}
    ours = {w["workout_id"] for w in store.own_workouts() if w["workout_id"]}
    # R1-01A AJ-06: a change is put back only whole (P1-03), and whether it
    # can be is known BEFORE any write: a session of this change whose
    # outcome is uncertain (it may be on the calendar - never taken off
    # here), one the take-off loop will leave alone (a past day, not this
    # app's, the calendar changed, a cancellation of it still open), or a
    # put-back of this change whose outcome is open. Taking the others off
    # and then dropping every put-back left a day emptier than the athlete
    # approved, with no undo that could ever put it back. Refused whole,
    # nothing written.
    # R1-01A T2: EVERY per-session decision of the take-off loop is made
    # here, before the first cancellation, from what the app knows (mirror,
    # record, ledger); the loop only acts on it. A remote change after this
    # point is caught per call by the write guard (`owner_target`, the
    # conditional cancellation) and reported as a partial outcome.
    # R1-01A R4-FA F2: with the claim each session's upload holds, for the
    # identity check `owner_target` makes per cancellation.
    claims = store.proposal_items(proposal_id)
    alone = {id(it): _left_alone(store, it, ours, anchor, proposal_id,
                                 claims=[claims.get(i) for i, x in enumerate(p["items"])
                                         if x.get("schedule_id") == int(it["schedule_id"])])
             for it in placed}
    take = [it for it in placed if alone[id(it)] is None]
    # R1-01A T2 (Owner directive 2026-11-21 17:22Z): the whole undo is
    # refused before any write whenever a known blocker makes completing it
    # impossible - also when nothing is put back: zero preventable
    # cancellations.
    if take:
        stops = [_unrecorded_words(it) if it.get("placed_unrecorded") else
                 f"{it.get('day')} may hold a session of this change whose outcome Garmin did "
                 f"not confirm" for it in unsure_items]
        stops += [alone[id(it)] for it in placed if it not in take]
        if store.claim_state(proposal_id, RESTORE_CLAIM_INDEX) is not None:
            stops.append("an earlier put-back of this change has no settled outcome")
        if stops and live:
            out = {**p, "error": (
                "undo refused, nothing was changed: putting back "
                + ", ".join(f"\"{r.get('title')}\" on {r.get('day')}" for r in live)
                + " needs every session of this change taken off first, and not all of them "
                  "can be (" + "; ".join(stops) + "). Taking the others off would leave a day "
                  "emptier than you approved, so nothing is taken off or put back - this "
                  "undo is NOT complete. Check Garmin Connect")}
        elif stops:
            out = {**p, "error": (
                "undo refused, nothing was changed: not every session of this change can be "
                "taken off (" + "; ".join(stops) + "). Taking only the others off would leave "
                "it half undone, so nothing is taken off - this undo is NOT complete. Check "
                "Garmin Connect")}
        if stops:
            days = _uncertain_days(store, proposal_id, p)
            if days:
                out["uncertain_days"] = days
            return out
    wanted_restore = len(to_restore)

    warnings: list[str] = []
    removed = 0
    for it in placed:
        sid, wid = int(it["schedule_id"]), it.get("workout_id")
        why = alone[id(it)]
        if why:
            warnings.append(why)
            continue
        try:
            garmin.unschedule(client, sid)
        except Exception as exc:  # noqa: BLE001
            if not _created_nothing(exc):
                # R3-01: not off as far as anyone knows. Kept as placed, its
                # claim kept, the day named (`_uncertain_days`), never re-sent.
                again = (" - it is not sent again" if _write_guard.cancellation_unresolved(store, sid)
                         else "")
                warnings.append(f"{it['day']}: unclear whether it came off "
                                f"({type(exc).__name__}){again}; check Garmin Connect")
            else:
                warnings.append(f"{it['day']}: could not take it off ({type(exc).__name__}: {exc})")
            continue
        log.info("unscheduled %s (workout %s) undoing proposal %s", sid, wid, proposal_id)
        it["schedule_id"] = None
        it["pushed"] = None
        store.record_workout(wid, name=planning.from_json(it["spec"]).name,
                             kind=it["spec"]["kind"], spec_json=json.dumps(it["spec"]),
                             schedule_id=None, scheduled_day=None)
        # The scheduling claim goes with it, so the proposal can be applied
        # again later without the claim table refusing the day it just freed.
        store.release_schedule_claim(proposal_id, p["items"].index(it), only_done_for=wid)
        removed += 1

    # A change put back only whole: when the session that took the old day's
    # place was moved on by a later change, had its day, or would not come
    # off, putting the old day back makes the week hold it twice (iter).
    # R1-01A audit P1-03: for EVERY proposal with something to put back, not
    # only a "change" - a plain swap (`propose(..., replaces=...)`) put the old
    # session back beside a new one that would not come off.
    if to_restore:
        # "Moved on" (AG-01) was decided before anything was written (AH-01,
        # above). Placed as far as anyone knows: a lost answer may mean it is
        # on the calendar (round 2: undo put Saturday back beside Friday).
        unsure = unsure_items
        if unsure or removed < len(placed):
            why = ("the session that took its place may be on your calendar - look there "
                   "first" if unsure
                   # R1-01A review K2: what the app knows - not confirmed
                   # off (it may be gone if Garmin's answer was lost).
                   else "the session that took its place did not come off as far as this app "
                        "can confirm - look at your Garmin calendar")
            warnings += [f"\"{r.get('title')}\" is not put back on {r.get('day')}: {why}"
                         for r in to_restore]
            to_restore = []
    restored = _restore_replaced(store, client, proposal_id, to_restore, anchor, warnings,
                                 digests)

    start, end = anchor - timedelta(days=CALENDAR_WINDOW[0]), anchor + timedelta(days=CALENDAR_WINDOW[1])
    try:
        entries, complete = garmin.fetch_scheduled_workouts(client, start, end)
        if complete:
            store.replace_scheduled_workouts(entries, start, end)
    except Exception as exc:  # noqa: BLE001
        warnings.append(f"calendar mirror not refreshed ({type(exc).__name__})")

    # R1-01A audit P1-01: after this undo's own effects - an item, a claim or
    # a Garmin write of this proposal whose outcome is unknown means a day may
    # still hold a session. Said plainly; the undo is not complete.
    uncertain_days = _uncertain_days(store, proposal_id, p)
    place_days, off_days = _uncertain_split(store, proposal_id, p)
    back_only = _put_back_only_days(store, proposal_id, p)
    unrec = {str(it.get("day")): it for it in p["items"] if it.get("placed_unrecorded")}
    warnings += [_BACK_WORDS.format(day=d) + "; this undo is not complete" if d in back_only else
                 _unrecorded_words(unrec[d]) + "; this undo is not complete" if d in unrec else
                 f"{d}: may still hold a session of this proposal - Garmin did not confirm the "
                 f"outcome. Check that day in Garmin Connect and take it off there if it is; this "
                 f"undo is not complete" for d in place_days]
    warnings += [_OFF_WORDS.format(days=d) + "; this undo is not complete" for d in off_days]
    # R1-01A D4: "undone" only for a confirmed, complete undo: every placed
    # session taken off and every entry the change took off put back. A
    # partial, refused or unclear undo stays as it was ("applied").
    # R1-01A AJ-01: decided on the merged file and written in the SAME save
    # (`_finish(terminal=...)`) - never a second write after it.
    def terminal(merged: dict) -> bool:
        return bool(merged.get("id")) and removed == len(placed) \
            and len(restored) == wanted_restore \
            and not any(r.get("restored") == "unknown" for r in merged.get("replaces") or []) \
            and not uncertain_days
    out = _finish(store, proposal_id, p, warnings, terminal=terminal)
    if uncertain_days:
        out["uncertain_days"] = uncertain_days
        out["uncertain_place_days"], out["uncertain_cancel_days"] = place_days, off_days
    out["undone"] = removed
    out["restored"] = restored
    return out


def _left_alone(store: Store, it: dict, ours: set, anchor: date, proposal_id: str, *,
                claims=None) -> str | None:
    """Why the undo leaves placed session `it` where it is, or None when it
    is sent a cancellation. Decided for every session BEFORE the first write
    (R1-01A AJ-06/T2) from the mirror, the record and the ledger; the take-
    off loop acts on that decision and never decides again. Read-only.

    R1-01A R4-FA F2: with the LOCAL checks `write_guard.owner_target` makes
    per cancellation - every upload claim of a session on this calendar
    entry (`claims`, the workout ids they hold) names this workout, and the
    ledger holds Garmin's confirmed receipt for exactly this (calendar id,
    workout) (`write_guard.removable`) - so a blocker the app knows before
    the first write refuses the whole undo instead of one cancellation."""
    sid, wid = int(it["schedule_id"]), it.get("workout_id")
    # A day that has passed is left as it was - it may have been run
    # (round 2: undo after the day took a past entry off).
    if str(it.get("day") or "") < anchor.isoformat():
        return f"{it['day']}: left alone - that day has passed"
    if wid not in ours:
        return f"{it['day']}: workout {wid} is not one this app uploaded - left alone"
    if any(c != wid for c in (claims if claims is not None else [None])):
        return (f"{it['day']}: proposal item identity conflicts with durable native claim (this "
                f"app's claim for that session names another workout than {wid}) - left alone, it "
                f"is not taken off")
    if not _write_guard.removable(store, sid, wid):
        return (f"{it['day']}: no durable schedule association receipt (no confirmed record that "
                f"Garmin put workout {wid} there, calendar entry {sid}) - left alone, it is not "
                f"taken off")
    now_is = _scheduled_workout_id(store, sid, today=anchor)
    if now_is is not None and now_is != wid:
        return (f"{it['day']}: schedule {sid} no longer holds workout {wid} - "
                f"left alone, the calendar changed")
    # R1-01A AG-02: moved to another day in Garmin Connect (same calendar
    # id, same workout) - a changed target, left where the athlete put it.
    was_on = _scheduled_day(store, sid, today=anchor) if now_is is not None else None
    if was_on is not None and was_on != str(it.get("day") or "")[:10]:
        return (f"{it['day']}: \"{it['spec'].get('name') or 'session'}\" is no longer "
                f"on that day (moved to {was_on}) - left alone, the calendar changed")
    if _write_guard.foreign_cancellation_open(store, sid, proposal_id):
        return (f"{it['day']}: unclear whether it came off - another change's cancellation "
                f"of it has no confirmed outcome; it is not taken off")
    if _write_guard.cancellation_unresolved(store, sid):
        return (f"{it['day']}: unclear whether it came off - an earlier cancellation of it "
                f"has no confirmed outcome; it is not sent again")
    return None


def _unrecorded_words(it: dict) -> str:
    """R1-01A AJ-07: a `placed_unrecorded` session is CONFIRMED on its day;
    only the app's record of the entry was lost."""
    return (f"{it.get('day')}: Garmin confirmed a session of this change on that day, but this "
            f"app's record of that entry was lost - it is not taken off here")


def _moved_on(store: Store, proposal_id: str, it: dict) -> bool:
    """R1-01A AG-01 / AH-01: see `_moved_on_by`."""
    return bool(_moved_on_by(store, proposal_id, it))


def _moved_on_by(store: Store, proposal_id: str, it: dict) -> list[str]:
    """R1-01A AG-01, read-only: session `it` of `proposal_id` was taken off
    by ANOTHER change's apply - durable evidence only:

    - this proposal holds a CONFIRMED `schedule` receipt (schedule id S,
      workout W) for the session's workout (whatever its file says - the
      file may lag, e.g. a crash after the scheduling);
    - another proposal holds an apply-side `unschedule` of exactly (S, W),
      confirmed OR unknown (it may have come off: fail closed). Only a
      decisive refusal (the provider answered exactly False, recorded
      `failure: {class: Denied, nothing_sent: true}`) proves it stayed;
    - and nothing put W back where this app knows it: the LAST `schedule`
      of W after that cancellation is not confirmed, or its calendar id is
      not the one the app's record holds for W now - or, the record being
      empty, no confirmed undo-side `unschedule` of that receipt by THIS
      proposal took it off (this undo, or a re-run after it died).

    Losing the file mark, an unknown outcome or a stale file never permits
    the put-back; they refuse it ("a later change moved it on").

    R1-01A AH-01: an unknown cancellation whose failure only a class-name
    hint calls harmless (`nothing_sent` without `Denied`) counts as "may have
    come off" here AND for the undo's own cancellation
    (`write_guard.foreign_cancellation_open`, checked in `owner_target`):
    one reading of one ledger event. Returns `["<proposal> (<how>)", ...]`
    for the moving cancellations, `[]` when not moved on."""
    try:
        wid = int(it.get("workout_id"))
    except (TypeError, ValueError):
        return []
    rows = _ledger_rows(store, "operation IN ('schedule','unschedule') AND outcome IN "
                               "('confirmed','unknown')")

    def ev_int(e, k):
        try:
            return int(e["evidence"][k])
        except (KeyError, TypeError, ValueError):
            return None
    mine = {ev_int(e, "provider_schedule_id") for e in rows
            if e["proposal"] == proposal_id and e["operation"] == "schedule"
            and e["outcome"] == "confirmed" and ev_int(e, "workout_id") == wid}
    mine.discard(None)
    if not mine:
        return []
    # R1-01A AI-02: a receipt of W that another change's UNDO put back is
    # this session again (`_untake` hands it back to this proposal's item):
    # a later change that cancels THAT receipt moved it on too, and is the
    # one holding it now - named, not only the first, already undone, mover.
    mine |= {ev_int(e, "provider_schedule_id") for e in rows
             if e["proposal"] != proposal_id and e["operation"] == "schedule"
             and e["action"] == "undo" and e["outcome"] == "confirmed"
             and ev_int(e, "workout_id") == wid}
    mine.discard(None)
    off = []
    for e in rows:
        if e["operation"] != "unschedule" or e["action"] != "apply" or e["proposal"] == proposal_id:
            continue
        if ev_int(e, "workout_id") != wid or ev_int(e, "schedule_id") not in mine:
            continue
        f = e["evidence"].get("failure")
        if e["outcome"] == "unknown" and isinstance(f, dict) and f.get("nothing_sent") is True \
                and f.get("class") == "Denied":
            continue                     # declined exactly: it did not come off
        off.append(e)
    if not off:
        return []
    # AI-02: a mover whose own undo put W back (a confirmed undo-side
    # `schedule` of W by that change after its cancellation) holds it no
    # more; named only when no other mover is left.
    def handed_back(e):
        return any(x["proposal"] == e["proposal"] and x["operation"] == "schedule"
                   and x["action"] == "undo" and x["outcome"] == "confirmed"
                   and x["seq"] > e["seq"] and ev_int(x, "workout_id") == wid for x in rows)
    live = [e for e in off if not handed_back(e)] or off
    by = sorted({f"{e['proposal']} ("
                 + ("cancelled" if e["outcome"] == "confirmed" else "cancellation outcome unknown")
                 + ")" for e in live})
    top = max(e["seq"] for e in off)
    later = [e for e in rows if e["operation"] == "schedule" and e["seq"] > top
             and ev_int(e, "workout_id") == wid]
    if not later:
        return by
    last = max(later, key=lambda e: e["seq"])
    back = ev_int(last, "provider_schedule_id")
    if last["outcome"] != "confirmed" or back is None:
        return by                        # the last placement of W is not proven
    now = {w["workout_id"]: w["schedule_id"] for w in store.own_workouts()}.get(wid)
    if now is not None:
        return by if int(now) != back else []
    # The record is empty: only THIS proposal's undo, confirmed, may have
    # taken that placement off (this undo, or a re-run after it died).
    put_back = any(e["operation"] == "unschedule" and e["action"] == "undo"
                   and e["proposal"] == proposal_id and e["outcome"] == "confirmed"
                   and e["seq"] > last["seq"] and ev_int(e, "workout_id") == wid
                   and ev_int(e, "schedule_id") == back for e in rows)
    return [] if put_back else by


def _placed_after_removal(store: Store, proposal_id: str, entries: list[dict], *,
                          taking_off: set[tuple[int, int]] = frozenset()
                          ) -> list[tuple[dict, list[str]]]:
    """R3 final review F-4 and R4-02, read-only: for each entry an undo would
    put back on day D, the OTHER proposals that placed - or MAY have placed -
    a session on D after this entry's confirmed removal:

    - a `schedule` writer event (a placement or a restoration) on D, LATER in
      the ledger than the removal, confirmed - unless a still later confirmed
      `unschedule` of exactly its receipt (schedule id, workout id) took it
      off - or UNKNOWN (in flight, interrupted, lost answer, no valid
      receipt): it has no receipt id, so nothing supersedes it but an
      operator's reconciliation (invariant B: losing the answer never grants
      more than a confirmed placement);
    - a scheduling claim still `sending` or `unknown` for a session on D that
      has no `schedule` event at all (the request may have been on its way).

    An event on another day, or before the removal, does not count. No
    confirmed removal found: fail closed, every such session on D counts.

    R1-01A AH-05: a CONFIRMED scheduling whose receipt (schedule id, workout)
    is in `taking_off` - a session of THIS proposal that this undo takes off
    first - does not count when the ledger shows this proposal's own
    confirmed apply-side scheduling of that workout (another change's undo
    put it back). If it does not come off, the put-back is suppressed anyway
    (`removed < len(placed)`). A genuine foreign session still counts.
    Returns `[(entry, ["<proposal> (<how>)", ...])]`."""
    if not entries:
        return []
    off: dict[tuple[int, int], int] = {}
    for action, sid, wid, seq in _confirmed_cancellations(store, proposal_id):
        if action == "apply":
            off[(sid, wid)] = seq
    rows = _ledger_rows(store, "operation IN ('schedule','unschedule') AND outcome IN "
                               "('confirmed','unknown')")
    cancelled: list[tuple[int, int, int]] = []          # (seq, schedule id, workout id)
    for e in rows:
        if e["operation"] == "unschedule" and e["outcome"] == "confirmed":
            try:
                cancelled.append((e["seq"], int(e["evidence"]["schedule_id"]),
                                  int(e["evidence"]["workout_id"])))
            except (KeyError, TypeError, ValueError):
                continue
    placements = [e for e in rows if e["operation"] == "schedule" and e["proposal"] != proposal_id]
    mine: set[int] = set()
    for e in rows:
        if e["operation"] == "schedule" and e["outcome"] == "confirmed" \
                and e["proposal"] == proposal_id and e["action"] == "apply":
            try:
                mine.add(int(e["evidence"]["workout_id"]))
            except (KeyError, TypeError, ValueError):
                continue
    in_flight = _schedule_claims_in_flight(store, proposal_id, rows)
    out = []
    for r in entries:
        try:
            since = off.get((int(r["schedule_id"]), int(r["workout_id"])), -1)
        except (KeyError, TypeError, ValueError):
            since = -1
        day = str(r.get("day"))
        others = []
        for e in placements:
            ev = e["evidence"]
            if str(ev.get("day") or "")[:10] != day or e["seq"] <= since:
                continue
            if _scheduled_nothing(e):
                continue                 # AF-04: declined, nothing was placed
            if e["outcome"] == "unknown":
                others.append(f"{e['proposal']} (outcome unknown)")
                continue
            try:
                key = (int(ev["provider_schedule_id"]), int(ev["workout_id"]))
            except (KeyError, TypeError, ValueError):
                others.append(f"{e['proposal']} (no valid receipt)")
                continue
            if key in taking_off and key[1] in mine:
                continue                 # AH-05: our own session, coming off first
            if not any(seq > e["seq"] and (sid, wid) == key for seq, sid, wid in cancelled):
                others.append(f"{e['proposal']} (placed)")
        others += [f"{pid} (scheduling in flight)" for pid, d in in_flight if d in (day, "*")]
        if others:
            out.append((r, sorted(set(others))))
    return out


def _open_schedule_claims(store: Store, *, proposal_id: str | None = None,
                          exclude: str | None = None) -> list[tuple[str, int]]:
    """`(proposal, item index)` of every scheduling claim still `sending` or
    `unknown` - of one proposal, or of all but `exclude`. Read-only."""
    sql = ("SELECT proposal_id, item_index FROM proposal_items WHERE item_index <= ? "
           "AND state IN ('sending','unknown')")
    args: tuple = (SCHEDULE_CLAIM_BASE,)
    if proposal_id is not None:
        sql, args = sql + " AND proposal_id = ?", args + (str(proposal_id),)
    if exclude is not None:
        sql, args = sql + " AND proposal_id <> ?", args + (str(exclude),)
    with store._conn() as c:
        rows = list(c.execute(sql, args))
    return [(str(r["proposal_id"]), SCHEDULE_CLAIM_BASE - int(r["item_index"])) for r in rows]


def _schedule_evented(rows: list[dict]) -> set[tuple[str, int]]:
    """`(proposal, workout id)` of every `schedule` writer event in `rows`."""
    out = set()
    for e in rows:
        if e["operation"] == "schedule":
            try:
                out.add((str(e["proposal"]), int(e["evidence"]["workout_id"])))
            except (KeyError, TypeError, ValueError):
                continue
    return out


def _eventless_schedule_claim(store: Store | None, d: dict) -> bool:
    """RV4-01, read-only: proposal file `d` has a scheduling claim still
    `sending` or `unknown` with no `schedule` writer event for its workout.
    The file is then the only durable record of that claim's DAY, so
    `cleanup` keeps it (`_unsettled_file`). RV4-11: the claim is never
    resolved by the app, so such a file is kept until operator reconciliation
    exists - the same policy as the other unsettled kept files."""
    if store is None or not isinstance(d.get("id"), str):
        return False
    claims = _open_schedule_claims(store, proposal_id=d["id"])
    if not claims:
        return False
    evented = _schedule_evented(_ledger_rows(store, "proposal=? AND operation='schedule'",
                                             (d["id"],)))
    items = d.get("items") if isinstance(d.get("items"), list) else []
    for _pid, idx in claims:
        it = items[idx] if 0 <= idx < len(items) else None
        try:
            if isinstance(it, dict) and (d["id"], int(it.get("workout_id"))) in evented:
                continue
        except (TypeError, ValueError):
            pass
        return True
    return False


def _schedule_claims_in_flight(store: Store, proposal_id: str,
                               rows: list[dict]) -> list[tuple[str, str]]:
    """R4-02, read-only: `(proposal, day)` of every OTHER proposal's session
    whose scheduling claim is `sending` or `unknown` while the ledger holds no
    `schedule` event of that proposal for that workout - the request may have
    gone out unrecorded. A claim WITH such an event is decided by the ledger
    rule in `_placed_after_removal` (its day, its order, its receipt).

    The claim's day, from durable evidence only (RV4-01):

    - the proposal's file, when it is readable and names the session;
    - otherwise (the file is gone) the days of that proposal's `schedule`
      writer events - a claim whose file was swept is counted on each of
      them, never on every day. An unrelated unknown never holds an undo on
      another day.
    - no file AND no `schedule` event of that proposal: no day evidence at
      all; the claim counts on every day (`"*"`, fail closed). NOT reachable
      through the public API: `cleanup` keeps a file while it carries such an
      eventless claim (`_eventless_schedule_claim`); only a file deleted or
      corrupted outside the app leaves this state.

    An eventless claim counts even when it is older than the removal - kept
    fail closed BY CHOICE (RV4-06, RV4-12). `effect()` commits its `unknown`
    event BEFORE it yields to the provider call, and every scheduling request
    goes through it (`garmin.schedule`), so a missing event does show that no
    request was sent. The claim is held anyway because nothing in the app
    resolves such a claim yet: settling it is a reconciliation matter. The
    hold is on that day only."""
    claims = _open_schedule_claims(store, exclude=proposal_id)
    if not claims:
        return []
    evented = _schedule_evented(rows)
    out = []
    for pid, idx in claims:
        try:
            d = paths.read_json(_path(pid))
        except ValueError:
            d = None
        items = d.get("items") if isinstance(d, dict) else None
        it = items[idx] if isinstance(items, list) and 0 <= idx < len(items) else None
        if not isinstance(it, dict):
            days = sorted({str(e["evidence"].get("day") or "")[:10] for e in rows
                           if e["operation"] == "schedule" and str(e["proposal"]) == pid
                           and e["evidence"].get("day")})
            out.extend((pid, day) for day in days or ["*"])
            continue
        try:
            if (pid, int(it.get("workout_id"))) in evented:
                continue                 # the ledger event decides (above)
        except (TypeError, ValueError):
            pass
        out.append((pid, str(it.get("day") or "*")[:10]))
    return out


def _uncertain_items(store: Store, proposal_id: str, p: dict) -> list[dict]:
    """Sessions of `p` that may be on the calendar without the app knowing:
    an upload or scheduling answer was lost (the item's flag, or its claim
    still `sending`/`unknown`). Not those confirmed placed (R1-01A audit P1-01)."""
    claims = set(store.uncertain_claims(proposal_id))
    out = []
    for idx, it in enumerate(p.get("items") or []):
        if it.get("schedule_id"):
            continue
        # R1-01A AI-01: `placed_unrecorded` (`_placed_unrecorded`, set by
        # `_reconcile`): confirmed on the calendar, the record lost it.
        if it.get("schedule_unknown") or it.get("upload_unknown") or it.get("placed_unrecorded") \
                or idx in claims or (SCHEDULE_CLAIM_BASE - idx) in claims:
            out.append(it)
    return out


#: R3 review F3: a day whose ENTRY THE CHANGE REPLACED may or may not have come
#: off. That is the athlete's own earlier session - never "take it off".
_OFF_WORDS = ("{days}: not confirmed whether your earlier session came off - check Garmin "
              "Connect; do not remove it")


def _uncertain_split(store: Store, proposal_id: str, p: dict) -> tuple[list[str], list[str]]:
    """`_uncertain_days` told apart (R3 review F3): (days that may hold a
    session of this proposal, days whose replaced entry's cancellation by an
    apply is unsettled). A day may be in both."""
    return (_uncertain_days(store, proposal_id, p, cancels=False),
            _uncertain_days(store, proposal_id, p, cancels=True))


def _uncertain_days(store: Store, proposal_id: str, p: dict, *,
                    cancels: bool | None = None) -> list[str]:
    """The days on which `p` may still hold a session, or may have changed the
    calendar, unseen: uncertain items, uncertain claims and Garmin writes of
    this proposal with no confirmed outcome (`writer_events`). Read-only;
    nothing is resolved or retried (R1-01A audit P1-01)."""
    # `cancels`: None = every uncertainty; True = only an apply's unsettled
    # cancellation of a replaced entry; False = everything else (R3 review F3).
    days = [d for kind, d in _uncertain_sources(store, proposal_id, p)
            if cancels is None or cancels == (kind == "off")]
    named = sorted({str(d) for d in days if d})
    return named + (["a day of this proposal"] if any(not d for d in days) and not named else [])


def _uncertain_sources(store: Store, proposal_id: str, p: dict) -> list[tuple[str, str | None]]:
    """`(kind, day)` behind `_uncertain_days`, read-only. Kinds: "place" (a
    session of this proposal may be on the day), "off" (an apply's
    cancellation of a replaced entry is unsettled), "back" (R1-01A AI-05: an
    undo's put-back of the athlete's OWN earlier session is unsettled - the
    restore claim, or an undo-side `schedule` with no confirmed outcome)."""
    items, replaces = p.get("items") or [], p.get("replaces") or []
    by_wid = {it.get("workout_id"): it.get("day") for it in items if it.get("workout_id")}
    by_wid.update({r.get("workout_id"): r.get("day") for r in replaces if r.get("workout_id")})
    out: list[tuple[str, str | None]] = [("place", it.get("day"))
                                         for it in _uncertain_items(store, proposal_id, p)]
    for idx in store.uncertain_claims(proposal_id):
        if idx == REPLACES_CLAIM_INDEX:
            out += [("place", r.get("day")) for r in replaces]
        elif idx == RESTORE_CLAIM_INDEX:
            out += [("back", r.get("day")) for r in replaces]
    for action, op, ev in _write_guard.uncertain_effects(store, proposal_id):
        if action == "undo" and op == "schedule" and _declined_put_back(ev):
            continue                     # AJ-04: declined exactly, nothing put back
        kind = "off" if action == "apply" and op == "unschedule" else \
            "back" if action == "undo" and op == "schedule" else "place"
        out.append((kind, ev.get("day") or by_wid.get(ev.get("workout_id"))))
    return out


def _put_back_only_days(store: Store, proposal_id: str, p: dict) -> set[str]:
    """R1-01A AI-05: days whose ONLY open question of this proposal is the
    put-back of the athlete's own earlier session - never "a session of this
    proposal, take it off"."""
    src = _uncertain_sources(store, proposal_id, p)
    back = {str(d) for k, d in src if k == "back" and d}
    return back - {str(d) for k, d in src if k != "back" and d}


#: R1-01A AI-05: an unsettled put-back is the athlete's own session.
_BACK_WORDS = ("{day}: unclear whether your earlier session is back - Garmin did not confirm "
               "the put-back. Look at that day in Garmin Connect; it is not sent again and it is "
               "not a session of this change - do not remove it, and do not add it a second time")


def _restore_content_refusal(store: Store, client, entries: list[dict],
                             digests: dict[int, str]) -> str | None:
    """Read-only, for undo BEFORE anything is taken off (R2-02): why putting
    `entries` (replaces entries) back is not safe, or None - and then the
    content digest of each verified workout in `digests`. Not safe: the
    adapter has no atomic conditional scheduling, the approved spec is not
    on record, or the workout read back from Garmin is unreadable, another
    workout, or no longer exactly that spec."""
    if not garmin.can_restore_safely(type(client)):
        return garmin.CANNOT_RESTORE
    specs = store.workout_specs()
    for r in entries:
        try:
            wid = int(r["workout_id"])
        except (KeyError, TypeError, ValueError):
            return "the workout to put back is not known"
        if wid not in specs:
            return f"the approved session of workout {wid} is not on record"
        try:
            digests[wid] = garmin.verified_content(client, wid, planning.from_json(specs[wid]))
        except ValueError as exc:
            return str(exc)
        except Exception as exc:  # noqa: BLE001 — an unreadable spec is a refusal
            return f"the approved session of workout {wid} does not read ({type(exc).__name__})"
    return None


def _restore_replaced(store: Store, client, proposal_id: str, todo: list[dict], anchor: date,
                      warnings: list[str], digests: dict[int, str] | None = None) -> list[dict]:
    """Put back what a swap took off the calendar - the other half of undoing it.

    Undoing a red-day swap removed the easy run and left the day empty: the
    session the athlete had planned was gone until they went looking for it in
    their library. Its workout is still there (a swap only unschedules), so it
    goes back on its day. A day that has passed is left alone, and so is a
    failure that does not prove nothing was scheduled - "try again" there is a
    second copy of their session."""
    if not todo or not store.claim_proposal_item(proposal_id, RESTORE_CLAIM_INDEX):
        return []
    # R1-01A review B: the put-back is a write like any other. 'sending' from
    # before the first request, so the reaper never frees the claim of a
    # put-back that may have happened (a crash mid-request), and 'unknown'
    # after a failure that does not prove nothing was created - a later undo
    # then never sends it again.
    store.mark_proposal_item_sending(proposal_id, RESTORE_CLAIM_INDEX)
    done, retry, unclear = [], False, False
    for r in todo:
        day = date.fromisoformat(r["day"])
        if day < anchor:
            r["restored"], r["rev"] = "past", int(r.get("rev") or 0) + 1
            warnings.append(f"\"{r.get('title')}\" on {r['day']} is not put back - that day is past")
            continue
        wid = int(r["workout_id"])
        # R2-02: checked again right before the write (the preflight may be a
        # while ago); a workout that changed, or a digest that is not the one
        # the preflight verified, is refused here with nothing written. The
        # conditional scheduling then closes the window up to the write itself.
        expected = (digests or {}).get(wid)
        try:
            spec = planning.from_json(store.workout_specs()[wid])
            now = garmin.verified_content(client, wid, spec)
        except Exception as exc:  # noqa: BLE001 — a refusal, nothing written
            now, why = None, (str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
        else:
            why = None if expected and now == expected else \
                "the workout changed on Garmin since the undo checked it"
        if why:
            retry = True
            warnings.append(f"\"{r.get('title')}\" is not put back on {r['day']}: {why} - "
                            f"nothing was written. Put it back in Garmin Connect yourself if "
                            f"you still want it")
            continue
        try:
            sid = garmin.restore_schedule(client, wid, day, expected)
        except Exception as exc:  # noqa: BLE001 — reported, the athlete decides
            # R1-01A AI-05 (as AH-04 for `_place`): only a `Denied` PROVES
            # nothing was put back - raised before the request, or the
            # provider's exact False to the conditional scheduling. A
            # class-name hint is no proof (a TLS error after Garmin filed the
            # put-back is called `SSLError`): unclear, the restore claim is
            # kept `unknown`, and the athlete is never told to put it back by
            # hand (that would be the double).
            if isinstance(exc, _write_guard.Denied):
                retry = True
                # R1-01A review E: retrying is a new undo, and that needs a new
                # approval - which is refused once the athlete's data changed.
                # RV4-05: and a decline that came back from INSIDE the write
                # leaves its `schedule` event without a confirmed outcome, so
                # the removal is no longer established (`_removal_established`
                # (d)) and every later undo refuses to put it back. Say so;
                # never promise a retry the guard will refuse.
                retry_ok = _removal_established(store, proposal_id, r)
                warnings.append(f"could not put \"{r.get('title')}\" back on {r['day']} "
                                f"({_why(exc)}) - nothing was written. " + (
                                    "A new undo needs a new approval; if that is refused, put "
                                    "it back in Garmin Connect yourself if you still want it"
                                    if retry_ok else
                                    "A new undo will not put it back (this attempt is on record "
                                    "without a confirmed outcome) - put it back in Garmin "
                                    "Connect yourself if you still want it"))
            else:
                unclear = True
                r["restored"], r["rev"] = "unknown", int(r.get("rev") or 0) + 1
                warnings.append(f"unclear whether \"{r.get('title')}\" is back on {r['day']} "
                                f"({type(exc).__name__}) - look at your Garmin calendar; Garmin "
                                f"may have put it back, so it is not sent again")
            continue
        # Back where it was, so the entry is the swap's target again: a new
        # apply checks it against the calendar and takes it off once more.
        # Left "removed", the re-apply skipped it, both sessions sat on the day,
        # and the summary reported a removal that had not happened.
        r.update(removed=None, restored=True, schedule_id=sid,
                 rev=int(r.get("rev") or 0) + 1)
        store.set_workout_schedule(int(r["workout_id"]), sid, day, only_if=None)
        _untake(int(r["workout_id"]), proposal_id, sid)
        log.info("put workout %s back on %s as %s for proposal %s", r["workout_id"], day, sid,
                 proposal_id)
        done.append(r)
    if done:
        store.release_proposal_item(proposal_id, REPLACES_CLAIM_INDEX)
    if unclear:
        store.mark_proposal_item_unknown(proposal_id, RESTORE_CLAIM_INDEX)
    else:
        # Every answer was decisive: the claim goes back, as before (it was
        # left 'in_flight' for the reaper; now the state is never ambiguous).
        store.release_proposal_item(proposal_id, RESTORE_CLAIM_INDEX)
    return done


def describe_undo(p: dict) -> str:
    if p.get("error") and not p.get("undone") and not p.get("restored"):
        return p["error"]
    n = p.get("undone", 0)
    lines = [f"Taken off the calendar: {n} session(s). The workout(s) stay in your Garmin "
             f"library." if n else "Nothing was taken off the calendar."]
    if p.get("uncertain_days"):
        # R1-01A audit P1-01: never described as complete while a day may
        # still hold a session the app cannot account for. R3 review F3: a
        # replaced entry whose cancellation is unsettled is the athlete's own
        # session - never "take it off".
        place = p.get("uncertain_place_days")
        off = p.get("uncertain_cancel_days") or []
        if place is None:
            place = [d for d in p["uncertain_days"] if d not in off]
        if place:
            lines.append(f"NOT complete: {', '.join(place)} may still hold a session of this "
                         f"change - check Garmin Connect and take it off there if it is.")
        if off:
            lines.append("NOT complete: " + _OFF_WORDS.format(days=", ".join(off)) + ".")
    if p.get("status") == "undone":
        lines.append("This change is undone and closed. To have it again, ask for it again: "
                     "that makes a new proposal for you to approve.")
    lines.extend(f"Put back on the calendar: \"{r.get('title')}\" on {r['day']} - the session "
                 f"the swap had replaced." for r in p.get("restored") or [])
    lines.extend(f"  ! {w}" for w in p.get("warnings", []))
    return "\n".join(lines)


def workouts_of(p: dict) -> list[int]:
    """The Garmin workout ids a proposal put there (empty while open)."""
    return [int(it["workout_id"]) for it in p.get("items", []) if it.get("workout_id")]


def _is_placed(it: dict) -> bool:
    """A session counts as done only once it is BOTH uploaded and on a day.

    Uploaded alone is a workout in the athlete's library that no watch will
    ever show. Counting it as finished put the green "On Garmin" pill on a
    card for a session that never reached the calendar - the athlete could
    only learn the truth from `runspector doctor`, not from the app."""
    return bool(it.get("workout_id")) and bool(it.get("schedule_id"))


#: R1-01A AJ-03/T5: the projection every surface counts with (`item_state`),
#: of the per-effect facts (`item_effects`) derived on each reconciled read
#: from the claims, the writer ledger and the app's record - never persisted.
ITEM_PLACED = "confirmed placed"
ITEM_REFUSED = "confirmed refused"
ITEM_UNKNOWN = "unknown remote outcome"
ITEM_CONTINUE = "safe to continue"
ITEM_COMPLETE = "terminally complete"


def item_state(p: dict, idx: int, today: date | None = None) -> str:
    """R1-01A AJ-03/T5: a PROJECTION of the per-effect facts (`item_effects`,
    whose flags `_reconcile` derives from the claims and the ledger) onto
    the one question the count, the card and `doctor` ask: may an apply add
    this session? Not the item's history - that stays per effect.

    - `ITEM_COMPLETE`: the proposal is undone, or this session was taken off
      by a later change (`taken_off_by`) - nothing is left to do.
    - `ITEM_PLACED`: uploaded and on its day (the record has the calendar
      id), or Garmin confirmed it there and the record lost it
      (`placed_unrecorded`).
    - `ITEM_UNKNOWN`: a step that may have happened - an upload or a
      scheduling without a settled outcome (a claim `sending`/`unknown`, an
      `unknown` ledger event), or held by a put-back of unknown outcome.
      Blocked pending reconciliation; never counted missing, never resent.
    - `ITEM_REFUSED`: an apply refused it for good (RV4-04/RV4-13), or its
      day has passed.
    - `ITEM_CONTINUE`: an apply may add it."""
    it = p["items"][idx]
    anchor = (today or paths.today()).isoformat()
    if p.get("status") == "undone" or it.get("taken_off_by"):
        return ITEM_COMPLETE
    if _is_placed(it) or it.get("placed_unrecorded"):
        return ITEM_PLACED
    if it.get("upload_unknown") or it.get("schedule_unknown") or _held_by_unclear_restore(p, idx):
        return ITEM_UNKNOWN
    if p.get("undone_at"):
        # R1-01A R4-FA F3: closed (`undone_at`) but not terminal - an open
        # outcome remains (`_reconcile`). Its placed and unknown sessions are
        # said as such; nothing else of it is left to do or offered.
        return ITEM_COMPLETE
    if _refused(it, p.get("id"), p.get("stuck_by") or ()) or str(it.get("day") or anchor) < anchor:
        return ITEM_REFUSED
    return ITEM_CONTINUE


def item_states(p: dict, today: date | None = None) -> list[str]:
    return [item_state(p, i, today) for i in range(len(p.get("items") or []))]


def unknown_of(p: dict, today: date | None = None) -> int:
    """Sessions whose remote outcome is unknown (`ITEM_UNKNOWN`)."""
    return item_states(p, today).count(ITEM_UNKNOWN)


def placed_of(p: dict, today: date | None = None) -> int:
    """Sessions confirmed on Garmin (`ITEM_PLACED`)."""
    return item_states(p, today).count(ITEM_PLACED)


def pending_of(p: dict, today: date | None = None) -> int:
    """Sessions an apply can still add (`ITEM_CONTINUE`): not yet uploaded
    AND scheduled, and neither unclear (a step that may have happened already
    - applying again is what would write it twice) nor on a day that has
    passed. This number is the card's "put the remaining N on the watch" and
    `doctor`'s advice.

    RV4-04: nor one REFUSED because its OWN proposal's removal it depends on
    ended `NOT_REMOVED` (`refused_items`): it can no longer be made as
    approved, an apply would refuse it again, and only a new change can have
    it. A hold by ANOTHER proposal's removal is not final (RV4-10): counted.
    R1-01A AJ-01: nor one of an undone proposal (`ITEM_COMPLETE`). One that
    an undo of this proposal took off while the proposal stays `applied`
    (AJ-01, UNRESOLVED) IS counted here - an apply would put it back; the
    surfaces do not offer it (`interrupted_undo`, `offered_pending_of`)."""
    return item_states(p, today).count(ITEM_CONTINUE)


def offered_pending_of(p: dict, today: date | None = None) -> int:
    """R1-01A R4-T3-notice: what the card and `doctor` may offer to add -
    `pending_of` without the sessions an unfinished undo of this proposal
    took off (`interrupted_undo`). Display only: `apply` is unchanged.

    R1-01A R4-FA F1: derived from the per-item projection (`item_state`),
    never from `status` - and nothing at all while a session of the
    proposal has an unknown outcome (`ITEM_UNKNOWN`): no surface offers an
    apply beside one. Such a proposal is unresolved, not waiting for a yes
    (`doctor`).

    R1-01A R4-FA2 N1: nor while an entry the proposal replaces has an
    unknown outcome - its cancellation (`cancel_unresolved`) or its put-back
    (`put_back_unresolved`) - counted as unknown (`unsettled_replaces_of`)."""
    if unknown_of(p, today) or unsettled_replaces_of(p):
        return 0
    cut = {int(x["index"]) for x in (p.get("interrupted_undo") or [])
           if isinstance(x, dict) and isinstance(x.get("index"), int)}
    return sum(1 for i, st in enumerate(item_states(p, today))
               if st == ITEM_CONTINUE and i not in cut)


def unsettled_replaces_of(p: dict) -> int:
    """R1-01A R4-FA2 N1: the calendar entries this proposal replaces whose
    cancellation or put-back has an unknown outcome - the transient
    `cancel_unresolved` of an entry and `put_back_unresolved` of the
    proposal, both from `_reconcile`'s ledger read. Counted as unknown by
    `offered_pending_of`, the card and `doctor`; read-only."""
    n = sum(1 for r in p.get("replaces") or [] if isinstance(r, dict) and r.get("cancel_unresolved"))
    return n + (1 if p.get("put_back_unresolved") else 0)


def _refused(it: dict, proposal_id: str | None, stuck_by=()) -> bool:
    """RV4-04/RV4-10: the latest apply refused this session for good - a
    removal of ITS OWN proposal it depends on ended `NOT_REMOVED`
    (`held_by`). Another proposal's `NOT_REMOVED` removal on its day (Option
    A) only holds it while that change stands - the session stays pending,
    and the apply refuses it again while the hold is live - unless that
    change cannot be undone (`stuck_by`, RV4-13): its hold then lasts until
    the day has passed, so the session is refused too."""
    return not _is_placed(it) and proposal_id is not None and any(
        isinstance(h, dict) and h.get("state") == NOT_REMOVED
        and (h.get("proposal") == proposal_id or h.get("proposal") in stuck_by)
        for h in it.get("held_by") or [])


def refused_items(p: dict) -> int:
    """RV4-04: sessions of `p` the latest apply refused for good (`_refused`)
    - for the card and `describe_result`: "file a new change", never "apply
    again"."""
    return sum(1 for it in p.get("items") or []
               if isinstance(it, dict) and _refused(it, p.get("id"), p.get("stuck_by") or ()))


def _held_by_unclear_restore(p: dict, idx: int) -> bool:
    """Session `idx` took the place of an entry whose put-back (undo) has an
    unknown outcome: the old session may be on the calendar again, so placing
    this one could hold the week twice. Related = the entry it was filed for
    (`for_item`) or one on its own day. Nothing offers or performs that
    placement until the athlete has settled it in Garmin Connect
    (R1-01A review A)."""
    items, replaces = p.get("items") or [], p.get("replaces") or []
    day = items[idx].get("day") if idx < len(items) else None
    # R1-01A review O/P: ANY unresolved put-back of this proposal - the file's
    # flag, or (from the reconciled read) the restore claim still 'sending' /
    # 'unknown' or an undo schedule event with no confirmed outcome, which is
    # all a crash before the file was saved leaves behind. Which entry it was
    # is then not known, so every item with a replacement relation is held.
    if not (p.get("put_back_unresolved")
            or any(r.get("restored") == "unknown" for r in replaces)):
        return False
    if p.get("change") is not True and replaces:
        # A plain swap (`propose(..., replaces=...)`) records no relation:
        # every item may be what took the old session's place.
        return True
    return any(r.get("for_item") == idx or r.get("day") == day for r in replaces)


def _put_back_unresolved(store: Store, proposal_id: str) -> bool:
    """Read-only: a put-back by an undo of this proposal may have reached
    Garmin unseen - the restore claim is 'sending' or 'unknown', or an undo
    `schedule` event has no confirmed outcome (R1-01A review O)."""
    # R1-01A AJ-04: a put-back the provider declined with exactly False
    # (`_scheduled_nothing`) put nothing back - it is not "may be back".
    return store.claim_state(proposal_id, RESTORE_CLAIM_INDEX) in ("sending", "unknown") or any(
        action == "undo" and op == "schedule" and not _declined_put_back(ev)
        for action, op, ev in _write_guard.uncertain_effects(store, proposal_id))


def _declined_put_back(ev: dict) -> bool:
    """R1-01A AJ-04: an undo-side `schedule` event whose failure PROVES
    nothing was put back (`_scheduled_nothing`: a `Denied`)."""
    return _scheduled_nothing({"outcome": "unknown", "evidence": ev})


def may_be_on_calendar(store: Store) -> dict[int, str]:
    """R1-01A AJ-03, read-only: `{workout id: day}` of this app's workouts
    that Garmin CONFIRMED on a day or may have filed there, whatever the
    app's record says: the LAST `schedule` writer event of the workout (any
    proposal, a placement or a put-back) is `unknown` and not a proven no-op
    (`_scheduled_nothing`), or `confirmed` with no later confirmed
    cancellation of exactly that receipt. `doctor` never tells the athlete to
    schedule one of these by hand - that would be the double."""
    rows = _ledger_rows(store, "operation IN ('schedule','unschedule') AND outcome IN "
                               "('confirmed','unknown')")
    out: dict[int, str] = {}
    last: dict[int, dict] = {}
    for e in rows:
        if e["operation"] != "schedule" or _scheduled_nothing(e):
            continue
        try:
            last[int(e["evidence"]["workout_id"])] = e
        except (KeyError, TypeError, ValueError):
            continue
    for wid, e in last.items():
        day = str(e["evidence"].get("day") or "")[:10]
        if e["outcome"] == "unknown":
            out[wid] = day
            continue
        try:
            sid = int(e["evidence"]["provider_schedule_id"])
        except (KeyError, TypeError, ValueError):
            out[wid] = day
            continue
        off = any(o["operation"] == "unschedule" and o["outcome"] == "confirmed"
                  and o["seq"] > e["seq"] and str(o["evidence"].get("schedule_id")) == str(sid)
                  and str(o["evidence"].get("workout_id")) == str(wid) for o in rows)
        if not off:
            out[wid] = day
    return out


def taken_off_workouts() -> set[int]:
    """This app's workouts whose calendar entry a change or a swap took off on
    purpose and did not put back - in the library without a day because the
    athlete moved or removed them, not because a write stopped half way
    (fresh reader: `doctor` told the athlete to schedule them again)."""
    out: set[int] = set()
    for f in paths.proposals_dir().glob("p-*.json"):
        d = paths.read_json(f)
        if not isinstance(d, dict):
            continue
        for r in d.get("replaces") or []:
            if isinstance(r, dict) and r.get("removed") is True and r.get("restored") is not True \
                    and isinstance(r.get("workout_id"), int):
                out.add(r["workout_id"])
        for it in d.get("items") or []:
            if isinstance(it, dict) and it.get("taken_off_by") and isinstance(it.get("workout_id"), int):
                out.add(it["workout_id"])
    return out


def _after_removal(store: Store, r: dict, proposal_id: str, warnings: list[str]) -> None:
    """After an entry came off Garmin: the app's record of where its workout
    sits, and the proposal that put it there, stay true - that week's undo
    would otherwise aim at a calendar id that is gone. Each step on its own: a
    local write that fails neither undoes the removal on Garmin nor skips the
    other step (iter, round 2)."""
    sid, wid = int(r["schedule_id"]), r.get("workout_id")
    for step, what in ((lambda: store.set_workout_schedule(wid, None, None, only_if=sid),
                        "the app's record of it"),
                       (lambda: _mark_taken_off(wid, sid, proposal_id), "the plan it came from")):
        try:
            step()
        except Exception as exc:  # noqa: BLE001 — Garmin is right; the record lags
            log.warning("after removing %s: %s not updated: %r", sid, what, exc)
            warnings.append(f"\"{r.get('title')}\" came off {r.get('day')}, but {what} could not "
                            f"be updated ({type(exc).__name__})")


def _mark_taken_off(workout_id, schedule_id: int, by: str) -> None:
    """On the proposal that placed THIS calendar entry (`workout_id` at
    `schedule_id`): a later change, `by`, took it off. That proposal then
    neither claims the dead calendar id nor offers to put the session back -
    the athlete moved it on purpose. By the calendar id, not the workout: the
    same workout scheduled a second time is another entry (round 2)."""
    _rewrite_items(lambda d, it: (d.get("id") != by and it.get("workout_id") == workout_id
                                  and it.get("schedule_id") == schedule_id),
                   lambda it: it.__setitem__("taken_off_by", by))


def _untake(workout_id, by: str, schedule_id: int) -> None:
    """Undo of change `by` put the workout back as `schedule_id`: the proposal
    it came from holds it again."""
    def back(it):
        it.pop("taken_off_by", None)
        it["schedule_id"] = schedule_id

    _rewrite_items(lambda d, it: it.get("taken_off_by") == by and it.get("workout_id") == workout_id,
                   back)


def _rewrite_items(match, change) -> None:
    """Read-modify-write of the proposal files whose items `match`. Small
    local files; one that does not read is left alone."""
    for f in paths.proposals_dir().glob("p-*.json"):
        d = paths.read_json(f)
        if not isinstance(d, dict) or not isinstance(d.get("items"), list):
            continue
        hit = False
        for it in d["items"]:
            if isinstance(it, dict) and match(d, it):
                change(it)
                hit = True
        if hit:
            paths.write_authority_json(f, d)


def retry_of(p: dict) -> int:
    """Calendar entries of an applied proposal that Garmin refused to take
    off - nothing happened, so another apply may try (`apply`)."""
    status = p.get("status")
    if status not in ("applied", "open"):
        return 0
    # R3-02: an open proposal whose removal was tried and refused holds its
    # replacement back, so it has a retry too. R3-01: an entry whose
    # cancellation has no settled outcome is never retried.
    return sum(1 for r in p.get("replaces") or [] if r.get("removed") is None
               and not r.get("restored") and not r.get("cancel_unresolved")
               and (status == "applied" or int(r.get("rev") or 0) > 0))


def describe_result(p: dict) -> str:
    """One paragraph for the model and the athlete, read from the FLAGS each
    step wrote - never from the wording of a warning."""
    warnings = p.get("warnings", [])
    lines = []
    for it in p.get("items", []):
        if not it.get("workout_id"):
            continue
        spec = planning.from_json(it["spec"])
        if it.get("schedule_id"):
            where = f"scheduled for {it['day']}"
            tail = (", device delivery requested; receipt unknown." if it.get("pushed")
                    else ". Device receipt unknown; Connect calendar only.")
        elif it.get("schedule_unknown") or it.get("placed_unrecorded"):
            where = (f"in your Garmin library; whether it is on {it['day']} is unclear - look at "
                     f"your Garmin calendar")
            tail = "."
        else:
            where = f"in your Garmin library, NOT scheduled for {it['day']}"
            tail = "."
        lines.append(f"On Garmin: \"{spec.name}\" (workout {it['workout_id']}) {where}{tail}")
    for r in p.get("replaces", []):
        if r.get("removed"):
            lines.append(f"Removed from the calendar: \"{r.get('title')}\" on {r.get('day')} "
                         f"(the workout stays in your library).")
    # R1-01A AJ-03/T5: an upload whose outcome is open is never "NOT on
    # Garmin" and never counted as missing (`item_state`).
    lost_up = sum(1 for i, it in enumerate(p.get("items", []))
                  if not it.get("workout_id") and item_state(p, i) == ITEM_UNKNOWN)
    if lost_up:
        lines.append(f"Unclear on Garmin: {lost_up} upload(s) without a settled answer - Garmin "
                     f"may have created them; they are not sent again. Look in your Garmin "
                     f"library.")
    cut_words = interrupted_undo_words(p)
    if cut_words:
        lines.append(cut_words)
    still = offered_pending_of(p)
    if still and p.get("status") == "applied":
        # R1-01A AH-04: counted here only what was never sent or is proven
        # not placed (`pending_of` leaves out every unclear step).
        lines.append(f"Still NOT on Garmin: {still} session(s) - apply this proposal again to "
                     f"add them; a step whose outcome Garmin did not confirm is not counted "
                     f"here and is not sent again.")
    refused = refused_items(p)
    if refused:
        # RV4-04: refused, not pending - applying again would refuse it again.
        # RV4-13: its own replaced entry, or another change's that cannot be
        # undone - either way that day cannot have it as approved.
        lines.append(f"NOT put on Garmin: {refused} session(s) - a calendar entry each one "
                     f"depends on was not taken off as approved, and no undo can free its day; "
                     f"the change can no longer be made as approved - file a new change.")
    lines.extend(f"  ! {w}" for w in warnings)
    applied = [it for it in p.get("items", []) if it.get("workout_id")]
    if applied and not warnings and all(it.get("verified") for it in applied):
        lines.append("  read back from Garmin and verified: structure and targets as proposed.")
    if p.get("error"):
        lines.append(p["error"] if not lines else f"  ! {p['error']}")
    return "\n".join(lines) or (p.get("error") or "nothing to report")
