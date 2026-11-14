"""Cross-operation dependency checker (Owner decision, process item 4).

The rule, in the Owner's words:

    A replacement must not be scheduled while the required removal of the
    superseded entry remains refused, failed or unresolved, unless an
    explicitly authorized contract permits that outcome.

Applied with the Owner's Option A semantics, and written independently of
`plan` (no call into the code under test):

- apply: a session of proposal P on day D requires every removal in P that it
  replaces (`for_item`, the same day, or - in a plain swap - every removal),
  and every removal on D of another live proposal (not undone, filed before
  the session was scheduled, not put back) whose cancellation was ATTEMPTED
  before the session was scheduled (R3 final review F-2: a removal never
  approved or never tried holds nothing), until that removal's own day has
  passed (R3 re-review N-3: the other proposal's TTL does not matter);
- undo: putting a replaced entry back requires every placed session of P that
  took its place (same relation) to have come off first - and (R3 final
  review F-4) every session of ANOTHER proposal scheduled on the same day
  after the entry's confirmed removal to have come off since; and (R4-02,
  `ledger_violations`) no other proposal's scheduling on that day after the
  removal may have an UNKNOWN outcome or still be in flight.

"Removed" means: the double's log shows a conditional cancellation of that
workout answered EXACTLY True before the scheduling call, and the writer
ledger holds a CONFIRMED `unschedule` event for it. Anything else - refused,
raised, ambiguous, crashed - is not a removal, whatever the calendar shows.

A second session on a day with no such removal requires nothing, so
independently authorized sessions pass: the checker tells duplication from
legitimate multiple sessions by the removal it depends on, never by counting
sessions per day.
"""
from __future__ import annotations

import json

from test_cancellation_contract import _Cancel


class LoggingGarmin(_Cancel):
    """`_Cancel` with an ordered log of the calendar writes that reached it:
    ("cancel", sid, wid, kind, gone) with kind in true/false/other/raise,
    ("schedule", wid, day), ("restore", wid, day) - and ("file", pid) marks
    the test adds with `filed`."""

    @property
    def log(self) -> list[tuple]:
        return self.data.setdefault("log", [])

    def conditional_unschedule_workout(self, scheduled_workout_id, workout_id):
        sid, wid = int(scheduled_workout_id), int(workout_id)
        try:
            res = super().conditional_unschedule_workout(scheduled_workout_id, workout_id)
        except BaseException:
            self.log.append(("cancel", sid, wid, "raise", sid not in self.data.get("schedule", {})))
            raise
        kind = "true" if res is True else "false" if res is False else "other"
        self.log.append(("cancel", sid, wid, kind, sid not in self.data.get("schedule", {})))
        return res

    def schedule_workout(self, workout_id, date_str):
        res = super().schedule_workout(workout_id, date_str)
        if not self.data.get("_restoring"):
            self.log.append(("schedule", int(workout_id), str(date_str)))
        return res

    def conditional_schedule_workout(self, workout_id, date_str, expected_digest):
        self.data["_restoring"] = True
        try:
            res = super().conditional_schedule_workout(workout_id, date_str, expected_digest)
        finally:
            self.data["_restoring"] = False
        if res is not False:
            self.log.append(("restore", int(workout_id), str(date_str)))
        return res


def filed(fake: LoggingGarmin, proposal: dict) -> dict:
    """Mark in the log that `proposal` exists from here on."""
    fake.log.append(("file", proposal["id"]))
    return proposal


def confirmed_cancellations(store) -> set[int]:
    """Workout ids with a CONFIRMED `unschedule` writer event."""
    with store._conn() as c:
        rows = list(c.execute("SELECT evidence FROM writer_events WHERE operation='unschedule' "
                              "AND outcome='confirmed'"))
    out = set()
    for r in rows:
        try:
            out.add(int(json.loads(r["evidence"])["workout_id"]))
        except (ValueError, KeyError, TypeError):
            continue
    return out


def _related(p: dict, idx: int, r: dict) -> bool:
    if p.get("change") is not True:
        return True                       # a plain swap: every session replaces every entry
    items = p.get("items") or []
    return r.get("for_item") == idx or (idx < len(items) and r.get("day") == items[idx].get("day"))


def violations(log: list[tuple], proposals: list[dict], confirmed: set[int], *,
               authorized: frozenset = frozenset(), today: str | None = None) -> list[str]:
    """Every scheduling or put-back in `log` that ran before a removal it
    depends on was confirmed. `proposals` are the proposals as they stand
    (with their workout ids); `confirmed` the workout ids the ledger confirms
    off; `authorized` workout ids an explicit contract exempts."""
    items = {}                                     # workout id -> (proposal, index)
    restores = {}                                  # workout id -> (proposal, replaces entry)
    for p in proposals:
        for i, it in enumerate(p.get("items") or []):
            if it.get("workout_id"):
                items[int(it["workout_id"])] = (p, i)
        for r in p.get("replaces") or []:
            if r.get("workout_id"):
                restores[int(r["workout_id"])] = (p, r)
    filed_at = {e[1]: n for n, e in enumerate(log) if e[0] == "file"}

    def off_before(wid: int, n: int) -> bool:
        return wid in confirmed and any(e[0] == "cancel" and e[2] == wid and e[3] == "true"
                                        for e in log[:n])

    def attempted_before(wid, n: int) -> bool:
        return wid is not None and any(x[0] == "cancel" and x[2] == int(wid) for x in log[:n])

    def last_true_cancel(wid: int, n: int) -> int:
        return max((m for m, x in enumerate(log[:n])
                    if x[0] == "cancel" and x[2] == wid and x[3] == "true"), default=-1)

    out = []
    for n, e in enumerate(log):
        if e[0] == "schedule" and e[1] in items and e[1] not in authorized:
            p, i = items[e[1]]
            need = [(p["id"], r) for r in p.get("replaces") or [] if _related(p, i, r)]
            for q in proposals:
                if q["id"] == p["id"] or q.get("status") == "undone" or q.get("undone_at"):
                    continue
                if filed_at.get(q["id"], -1) > n:
                    continue                      # filed after this session went up
                # R3 re-review N-3: a refused or failed removal elsewhere is
                # a prerequisite until ITS day has passed (`today`).
                need += [(q["id"], r) for r in q.get("replaces") or []
                         if r.get("day") == e[2] and r.get("restored") is not True
                         and attempted_before(r.get("workout_id"), n)
                         and (today is None or str(r.get("day")) >= today)]
            for pid, r in need:
                if not r.get("workout_id") or not off_before(int(r["workout_id"]), n):
                    out.append(f"log[{n}]: workout {e[1]} scheduled on {e[2]} for {p['id']} while "
                               f"the removal of workout {r.get('workout_id')} ({pid}) was not "
                               f"confirmed")
        elif e[0] == "restore" and e[1] in restores and e[1] not in authorized:
            p, r = restores[e[1]]
            for i, it in enumerate(p.get("items") or []):
                wid = it.get("workout_id")
                placed = wid and any(x[0] == "schedule" and x[1] == int(wid) for x in log[:n])
                if placed and _related(p, i, r) and not off_before(int(wid), n):
                    out.append(f"log[{n}]: workout {e[1]} put back on {e[2]} while session "
                               f"{wid} of {p['id']} was not confirmed off")
            # Across proposals: a session another proposal placed on this day
            # after the entry came off, and not confirmed off since.
            came_off = last_true_cancel(e[1], n)
            for m, x in enumerate(log[:n]):
                if x[0] != "schedule" or x[2] != e[2] or m <= came_off or x[1] not in items:
                    continue
                q, _ = items[x[1]]
                if q["id"] == p["id"] or last_true_cancel(x[1], n) > m:
                    continue
                out.append(f"log[{n}]: workout {e[1]} put back on {e[2]} beside session "
                           f"{x[1]} that {q['id']} placed there after it came off")
    return out


def ledger_events(store) -> list[dict]:
    """Every writer event, in ledger order, evidence parsed."""
    with store._conn() as c:
        rows = list(c.execute("SELECT seq, proposal, action, operation, outcome, evidence "
                              "FROM writer_events ORDER BY seq"))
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


def in_flight_placements(store, proposals: list[dict], events: list[dict]) -> list[tuple[str, str]]:
    """`(proposal, day)` of every session whose scheduling claim is `sending` or
    `unknown` while the ledger has no `schedule` event for its workout."""
    evented = {(e["proposal"], e["evidence"].get("workout_id")) for e in events
               if e["operation"] == "schedule"}
    with store._conn() as c:
        claims = {(r["proposal_id"], -1000 - int(r["item_index"])) for r in c.execute(
            "SELECT proposal_id, item_index FROM proposal_items WHERE item_index <= -1000 "
            "AND state IN ('sending','unknown')")}
    out = []
    for p in proposals:
        for i, it in enumerate(p.get("items") or []):
            if (p["id"], i) in claims and (p["id"], it.get("workout_id")) not in evented:
                out.append((p["id"], str(it.get("day"))))
    return out


def ledger_violations(events: list[dict], in_flight: list[tuple[str, str]] = ()) -> list[str]:
    """R4-02, from the writer ledger alone: a put-back (a confirmed `undo`
    `schedule`) of workout X on day D by proposal P is a violation when
    ANOTHER proposal has a `schedule` event on D whose outcome is UNKNOWN and
    that lies after X's last confirmed removal by P and before the put-back -
    it may have placed a session there - or a scheduling of another
    proposal's session on D is still in flight (`in_flight`: a claim with no
    event; claims carry no ledger order, so it counts whenever it exists)."""
    out = []
    for n, e in enumerate(events):
        if not (e["operation"] == "schedule" and e["action"] == "undo"
                and e["outcome"] == "confirmed"):
            continue
        wid, day = e["evidence"].get("workout_id"), str(e["evidence"].get("day"))[:10]
        removed = [x["seq"] for x in events[:n] if x["operation"] == "unschedule"
                   and x["action"] == "apply" and x["outcome"] == "confirmed"
                   and x["proposal"] == e["proposal"] and x["evidence"].get("workout_id") == wid]
        since = max(removed, default=-1)
        for x in events[:n]:
            if x["operation"] == "schedule" and x["outcome"] == "unknown" \
                    and x["proposal"] != e["proposal"] and x["seq"] > since \
                    and str(x["evidence"].get("day"))[:10] == day:
                out.append(f"seq {e['seq']}: workout {wid} put back on {day} beside a placement "
                           f"of {x['proposal']} with an unknown outcome (seq {x['seq']})")
        for pid, d in in_flight:
            if pid != e["proposal"] and d == day:
                out.append(f"seq {e['seq']}: workout {wid} put back on {day} while a scheduling "
                           f"of {pid} on that day is in flight")
    return out


def assert_replacement_dependency(store, fake: LoggingGarmin, proposal_ids, *,
                                  authorized: frozenset = frozenset()) -> None:
    from runspector import paths, plan

    proposals = [d for d in (plan.read(pid, store) for pid in proposal_ids) if d]
    found = violations(fake.log, proposals, confirmed_cancellations(store), authorized=authorized,
                       today=paths.today().isoformat())
    events = ledger_events(store)
    found += ledger_violations(events, in_flight_placements(store, proposals, events))
    assert not found, "replacement dependency violated:\n" + "\n".join(found)
