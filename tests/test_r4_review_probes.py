"""The independent review of the R4 candidate (4bd9b90), its probes kept as
tests that require the SAFE behaviour, and the targeted tests for the rules
whose mutants survived (RV4-03).

- RV4-01: a scheduling claim `sending`/`unknown` whose proposal file was swept
  by `cleanup` no longer holds every undo on every day. Its day comes from
  durable evidence: the file while one exists (`cleanup` keeps the file of an
  EVENTLESS claim, whose day only the file records), else the days of that
  proposal's `schedule` writer events. Only a state with no day evidence at
  all (no file AND no event: reachable only by deleting the file outside the
  app) counts on every day, fail closed.
- RV4-04: a session refused because its removal ended `NOT_REMOVED` is not
  "pending": no "apply this proposal again", no apply offered on the card.
- RV4-05: a restore the provider declined from inside the write says that a
  new undo will NOT put it back (the block itself is unchanged).
- RV4-06: an eventless claim older than the removal keeps blocking its day
  (kept fail closed by choice: nothing resolves such a claim yet - a
  reconciliation matter; the missing event itself shows nothing was sent,
  RV4-12).
- RV4-10: only a session's OWN `NOT_REMOVED` removal refuses it for good;
  another change's holds it while that change stands - RV4-13: and only
  while that change can be undone (`plan.can_be_undone`); otherwise it is
  refused too (the hold lasts until the day has passed).

Garmin is always a FakeGarmin-derived double; no network, no sleeps.
"""
from __future__ import annotations

import asyncio
import json
import threading
from datetime import timedelta

import pytest

from conftest import owner_apply, owner_undo
from reproduce_dependencies import _sync_mirror
from runspector import garmin, paths, plan, write_guard
from test_cancellation_contract import _calls, _Cancel, _claims, _Crash, _events, _on_day, _place
from test_r4_undo_unknown_placement import _add, _Faulty, _remove

CLAIM = plan.SCHEDULE_CLAIM_BASE                      # the scheduling claim of item 0


def _insert_event(store, pid, action, op, outcome, evidence):
    with store._conn() as c:
        seq = c.execute("SELECT MAX(seq) AS m FROM writer_events").fetchone()["m"] + 1
        row = c.execute("SELECT * FROM writer_events ORDER BY seq DESC LIMIT 1").fetchone()
        c.execute("INSERT INTO writer_events VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (seq, pid, action, row["principal"], row["revision"], row["epoch"],
                   row["digest"], op, json.dumps(evidence), outcome))
    return seq


def _sweep(store, monkeypatch):
    """`plan.cleanup` as it runs after the TTL."""
    real_now = plan._now
    monkeypatch.setattr(plan, "_now", lambda: real_now() + timedelta(days=plan.TTL_DAYS + 1))
    n = plan.cleanup(store)
    monkeypatch.setattr(plan, "_now", real_now)
    return n


def _filed_after_the_sweep(monkeypatch, make):
    """`make()` with its proposal file dated after `_sweep`'s cutoff, so the
    sweep takes only the proposals filed before it."""
    real_now = plan._now
    monkeypatch.setattr(plan, "_now", lambda: real_now() + timedelta(days=plan.TTL_DAYS + 2))
    try:
        return make()
    finally:
        monkeypatch.setattr(plan, "_now", real_now)


def _crash_before_the_event(store, fake, pid, today, monkeypatch):
    """The scheduling claim goes 'sending', the process dies before
    `effect()` records anything: no `schedule` event, the claim alone."""
    real = garmin.schedule

    def die(*a_, **k):
        raise _Crash()
    monkeypatch.setattr(garmin, "schedule", die)
    with pytest.raises(_Crash):
        owner_apply(store, fake, pid, today=today)
    monkeypatch.setattr(garmin, "schedule", real)
    assert _events(store, pid, "schedule") == [] and _claims(store, pid)[CLAIM] == "sending"


def _refused_undo(store, fake, a, day, on_day, how, today):
    fake.data["calls"] = {}
    out = owner_undo(store, fake, a["id"], today=today)
    assert out["error"].startswith("undo refused, nothing was changed"), out
    assert how in out["error"], out
    assert _calls(fake, "restore") == 0 and _calls(fake, "cancel") == 0
    assert sorted(_on_day(fake, day)) == sorted(on_day)
    assert plan.read(a["id"], store)["status"] != "undone"
    return out


# ── RV4-01: no global hold from a swept proposal ─────────────────────────────

def test_pr1_unknown_claim_of_a_cleaned_up_proposal_does_not_hold_an_unrelated_undo(
        store, today, monkeypatch):
    fake = _Faulty()
    # B: an add five days out whose scheduling answer is lost (claim 'unknown').
    _place(store, today, fake, 2)                        # seeds evidence
    b = _add(store, today, today + timedelta(days=5))
    fake.data["fault"] = "lost"
    owner_apply(store, fake, b["id"], today=today)
    assert _claims(store, b["id"])[CLAIM] == "unknown"
    # B's file goes after its TTL (plan.cleanup), the claim stays.
    _sweep(store, monkeypatch)
    gone = not plan._path(b["id"]).exists()
    # A, later and unrelated: removes an entry two days out, then undoes it.
    day, w1, sid1 = _place(store, today, fake, 3)
    a = _remove(store, today, sid1)
    owner_apply(store, fake, a["id"], today=today)
    assert _on_day(fake, day) == []
    out = owner_undo(store, fake, a["id"], today=today)
    assert gone, "precondition: cleanup removed B's file"
    assert not out.get("error"), out["error"]
    assert _on_day(fake, day) == [w1]


def test_a_swept_unknown_claim_still_holds_an_undo_on_its_own_day(store, today, monkeypatch):
    """The control of PR1: the same swept B, and A's entry on B's day. The
    relevant unknown placement still blocks (invariant B)."""
    fake = _Faulty()
    day, w1, sid1 = _place(store, today, fake, 5)
    a = _filed_after_the_sweep(monkeypatch, lambda: _remove(store, today, sid1))
    owner_apply(store, fake, a["id"], today=today)
    b = _add(store, today, day)
    fake.data["fault"] = "lost"
    owner_apply(store, fake, b["id"], today=today)
    wb = _on_day(fake, day)
    assert len(wb) == 1 and _claims(store, b["id"])[CLAIM] == "unknown"
    _sweep(store, monkeypatch)
    assert plan._path(a["id"]).exists()
    assert not plan._path(b["id"]).exists()
    _refused_undo(store, fake, a, day, wb, f"{b['id']} (outcome unknown)", today)


def test_cleanup_keeps_the_file_of_an_eventless_scheduling_claim(store, today, monkeypatch):
    """No `schedule` event: the file is the only record of the claim's day,
    so `cleanup` keeps it past the TTL - and the change stays in view with
    that day. The hold stays on that day only (RV4-01, RV4-06)."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _filed_after_the_sweep(monkeypatch, lambda: _remove(store, today, sid1))
    owner_apply(store, fake, a["id"], today=today)
    b = _add(store, today, day)
    _crash_before_the_event(store, fake, b["id"], today, monkeypatch)
    other, w2, sid2 = _place(store, today, fake, 4)
    c = _filed_after_the_sweep(monkeypatch, lambda: _remove(store, today, sid2))
    owner_apply(store, fake, c["id"], today=today)
    assert plan._unsettled_file(store, paths.read_json(plan._path(b["id"])))
    _sweep(store, monkeypatch)
    assert plan._path(b["id"]).exists(), "the claim's day lives only in this file"
    assert plan._path(a["id"]).exists() and plan._path(c["id"]).exists()
    kept = {d["id"]: d for d in plan.changes_on_calendar(store, limit=10)}
    assert day.isoformat() in kept[b["id"]]["kept_days"]
    _refused_undo(store, fake, a, day, [], f"{b['id']} (scheduling in flight)", today)
    out = owner_undo(store, fake, c["id"], today=today)     # another day: not held
    assert not out.get("error"), out
    assert _on_day(fake, other) == [w2]


def test_an_eventless_claim_on_another_day_does_not_hold_the_undo(store, today, monkeypatch):
    """RV4-03 e5: an in-flight claim counts on ITS day, never on every day."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    owner_apply(store, fake, a["id"], today=today)
    b = _add(store, today, day + timedelta(days=3))
    _crash_before_the_event(store, fake, b["id"], today, monkeypatch)
    out = owner_undo(store, fake, a["id"], today=today)
    assert not out.get("error"), out
    assert _on_day(fake, day) == [w1]


def test_without_a_file_the_ledger_names_the_claims_day(store, today):
    """The file deleted outside the app, the claim's `schedule` event (unknown)
    on D+5 still there: the claim holds D+5, not every day."""
    fake = _Faulty()
    day, w1, sid1 = _place(store, today, fake, 5)
    other, w2, sid2 = _place(store, today, fake, 3)
    a = _remove(store, today, sid1)
    c = _remove(store, today, sid2)
    owner_apply(store, fake, a["id"], today=today)
    owner_apply(store, fake, c["id"], today=today)
    b = _add(store, today, day)
    fake.data["fault"] = "lost"
    owner_apply(store, fake, b["id"], today=today)
    wb = _on_day(fake, day)
    plan._path(b["id"]).unlink()
    rows = plan._ledger_rows(store, "operation IN ('schedule','unschedule') AND outcome IN "
                                    "('confirmed','unknown')")
    assert plan._schedule_claims_in_flight(store, a["id"], rows) == [(b["id"], day.isoformat())]
    out = owner_undo(store, fake, c["id"], today=today)
    assert not out.get("error"), out
    assert _on_day(fake, other) == [w2]
    _refused_undo(store, fake, a, day, wb, f"{b['id']}", today)


def test_no_day_evidence_at_all_fails_closed_on_every_day(store, today, monkeypatch):
    """The ONE state left with no day evidence: an eventless claim whose file
    was deleted outside the app (`cleanup` keeps such a file). Unreachable
    through the app's API; if it happens, every undo is held (fail closed)
    and the hold names the proposal."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    owner_apply(store, fake, a["id"], today=today)
    b = _add(store, today, day + timedelta(days=4))
    _crash_before_the_event(store, fake, b["id"], today, monkeypatch)
    plan._path(b["id"]).unlink()
    _refused_undo(store, fake, a, day, [], f"{b['id']} (scheduling in flight)", today)


# ── RV4-06: an eventless claim older than the removal (builder decision) ─────

def test_pr2_an_eventless_claim_older_than_the_removal_still_blocks_its_day(
        store, today, monkeypatch):
    """The reviewer's probe asked for the opposite. Kept fail closed by
    choice: `effect()` commits its event before the provider call, so the
    missing event shows nothing was sent (RV4-12) - but nothing resolves
    such a claim yet (a reconciliation matter); the hold is on that day
    only."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    b = _add(store, today, day)
    _crash_before_the_event(store, fake, b["id"], today, monkeypatch)
    a = _remove(store, today, sid1)            # removal AFTER B's dead claim
    owner_apply(store, fake, a["id"], today=today)
    _refused_undo(store, fake, a, day, [], f"{b['id']} (scheduling in flight)", today)


# ── RV4-05: a declined restore never promises a retry the guard refuses ──────

def _declined_restore(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "change", "kind": "easy",
                                     "minutes": 30}], today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    new = out["items"][0]["workout_id"]
    assert _on_day(fake, day) == [new]
    fake.conditional_schedule_workout = lambda *a: False   # decline once: nothing scheduled
    u1 = owner_undo(store, fake, p["id"], today=today)
    del fake.conditional_schedule_workout
    assert _on_day(fake, day) == [], u1
    return fake, day, w1, p, u1


def test_pr3_a_declined_restore_says_a_new_undo_will_not_put_it_back(store, today):
    fake, day, w1, p, u1 = _declined_restore(store, today)
    told = [w for w in u1.get("warnings") or [] if "could not put" in w]
    assert told and all("will not put it back" in w and "Garmin Connect" in w for w in told), u1
    assert not any("new undo needs a new approval" in w for w in told), u1
    # The block itself is unchanged: the decline's `schedule` event has no
    # confirmed outcome, so a new undo refuses and writes nothing.
    fake.data["calls"] = {}
    u2 = owner_undo(store, fake, p["id"], today=today)
    assert _on_day(fake, day) == [] and _calls(fake, "restore") == 0, u2
    assert plan.read(p["id"], store)["status"] != "undone"


def test_a_declined_restore_keeps_the_replacement_off_on_a_new_apply(store, today):
    """After the declined restore the OWN file still says removed=True, but
    the ledger holds a later (unknown) scheduling of that workout: the
    removal is not established, and a new apply does not put the
    replacement back beside a session that may be there. (The put-back
    hold, `_held_by_unclear_restore`, stops it first; the removal rule
    would too.)"""
    fake, day, w1, p, u1 = _declined_restore(store, today)
    rp = plan.read(p["id"], store)
    assert rp["replaces"][0]["removed"] is True and not rp["replaces"][0].get("restored")
    assert not plan._removal_established(store, p["id"], rp["replaces"][0])
    fake.data["calls"] = {}
    out = owner_apply(store, fake, p["id"], today=today)
    assert _calls(fake, "schedule") == 0 and _calls(fake, "upload") == 0, out
    assert _on_day(fake, day) == [] and out.get("error"), out


class _RefuseSchedule(_Cancel):
    """`refuse_schedule`: the next session is NOT scheduled and nothing is
    sent for it - the read-back that precedes the scheduling fails, so no
    scheduling request goes out and the session stays pending.

    R1-01A R4-AH-04: before, the scheduling itself was refused at connect
    (`ConnectionRefusedError`) and called "proven nothing". That is only a
    class-name hint; such a scheduling is no longer sent again (AH-04), so
    it is not the "placed nothing, pending" state these tests need."""

    def get_workout_by_id(self, workout_id):
        if self.data.pop("refuse_schedule", False):
            raise ConnectionError("gateway")
        return super().get_workout_by_id(workout_id)


def test_an_own_removal_the_ledger_contradicts_holds_its_replacement(store, today):
    """g2 (contract level: the later scheduling is written into the ledger
    directly; through the API the put-back hold covers the one route found,
    see the test above): the swap's removal is confirmed and its file says
    removed=True, the replacement was not scheduled (refused, nothing sent);
    a LATER scheduling of the removed workout then contradicts the file. A
    new apply holds the replacement ("not confirmed off") - an own
    `removed=True` is never enough on its own."""
    fake = _RefuseSchedule()
    day, w1, sid1 = _place(store, today, fake, 2)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    fake.data["refuse_schedule"] = True
    owner_apply(store, fake, swap["id"], today=today)
    rp = plan.read(swap["id"], store)
    assert rp["replaces"][0]["removed"] is True and plan.pending_of(rp) == 1
    assert plan._removal_established(store, swap["id"], rp["replaces"][0])
    _insert_event(store, "p-20260101-000000-0000", "undo", "schedule", "unknown",
                  {"workout_id": int(w1), "day": day.isoformat()})
    fake.data["calls"] = {}
    out = owner_apply(store, fake, swap["id"], today=today)
    assert _calls(fake, "schedule") == 0 and _on_day(fake, day) == [], out
    held = plan.read(swap["id"], store)["items"][0].get("held_by") or []
    assert [h["state"] for h in held] == ["not confirmed off"], held


# ── R4-03 probes: replay under the lock, compare-and-delete ─────────────────

def test_pr4_a_read_waits_for_the_writer_lock_then_replays_once(store, today, monkeypatch):
    """A crashed undo leaves a replayable cancellation; while ANOTHER thread
    holds the writer lock, a read changes nothing durable (its `Store._conn`
    waits - a legitimate block, the holder needs nothing from it); after the
    release it replays exactly once."""
    from reproduce_replay_race import _crashed_undo
    fake = _Cancel()
    pid, day, wid, sid = _crashed_undo(store, today, fake, monkeypatch)

    def state():
        with store._conn() as c:
            row = c.execute("SELECT schedule_id FROM runcoach_workouts WHERE workout_id=?",
                            (int(wid),)).fetchone()
        return (row["schedule_id"] if row else None), _claims(store, pid).get(CLAIM)
    before = state()
    assert before == (sid, "done")
    holding, release, done = threading.Event(), threading.Event(), threading.Event()

    def holder():
        with write_guard.lock_for(store.path):
            holding.set()
            release.wait(30)
    t = threading.Thread(target=holder, daemon=True)
    t.start()
    assert holding.wait(30)
    res = {}

    def reader():
        res["p"] = plan.read(pid, store)
        done.set()
    r = threading.Thread(target=reader, daemon=True)
    r.start()
    assert not done.wait(0.3)                 # negative check only: it waits
    release.set()
    t.join(30)
    assert done.wait(30) and res["p"] is not None
    assert state() == (None, None)            # replayed: association and claim gone
    plan.read(pid, store)
    assert state() == (None, None)            # idempotent


def test_pr5_compare_and_delete_keeps_a_claim_for_another_workout(store):
    with store._conn() as c:
        c.execute("INSERT INTO proposal_items (proposal_id,item_index,claimed_at,state,workout_id)"
                  " VALUES ('p-x',?, 'now','done',42)", (CLAIM,))
    assert store.release_schedule_claim("p-x", 0, only_done_for=41) is False
    with store._conn() as c:
        c.execute("UPDATE proposal_items SET state='sending' WHERE proposal_id='p-x'")
    assert store.release_schedule_claim("p-x", 0, only_done_for=42) is False
    with store._conn() as c:
        c.execute("UPDATE proposal_items SET state='done' WHERE proposal_id='p-x'")
    assert store.release_schedule_claim("p-x", 0, only_done_for=42) is True


def test_pr6_receipt_then_crash_never_duplicates_and_is_never_undone(store, today, monkeypatch):
    """Pre-existing (RV4-08, documented, not changed here): a crash after a
    CONFIRMED receipt, before the claim/association. Fail closed: no second
    scheduling, and the undo never claims "undone" while the entry is there."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    b = _add(store, today, day + timedelta(days=1))
    # R1-01A R4-AI-01: the claim and the record are one call now
    # (`record_claimed_workout`, one transaction); the crash is put in place
    # of it - the same point, after the receipt (was `record_proposal_item`).
    real = store.record_claimed_workout

    def die(pid, idx, wid, **kw):
        if pid == b["id"] and idx == CLAIM:
            raise _Crash()
        return real(pid, idx, wid, **kw)
    monkeypatch.setattr(store, "record_claimed_workout", die)
    with pytest.raises(_Crash):
        owner_apply(store, fake, b["id"], today=today)
    monkeypatch.setattr(store, "record_claimed_workout", real)
    bday = day + timedelta(days=1)
    assert [e["outcome"] for e in _events(store, b["id"], "schedule")] == ["confirmed"]
    fake.data["calls"] = {}
    owner_apply(store, fake, b["id"], today=today)
    u = owner_undo(store, fake, b["id"], today=today)
    assert _calls(fake, "schedule") == 0
    assert u.get("status") != "undone" or _on_day(fake, bday) == []


# ── RV4-04: a refused dependent is not offered again ────────────────────────

def _refused_swap(store, today, *, extra):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    changes = [{"schedule_id": sid1, "action": "change", "kind": "easy", "minutes": 30}]
    if extra:
        changes.append({"action": "add", "day": (day + timedelta(days=2)).isoformat(),
                        "kind": "easy", "minutes": 30})
    p = plan.propose_change(store, changes, today=today)
    fake.data["schedule"][sid1]["workoutId"] = 777_009            # target changed
    _sync_mirror(store, fake, today)
    out = owner_apply(store, fake, p["id"], today=today)
    return fake, p, out


def test_pr7_refused_dependent_is_not_offered_again(store, today):
    from runspector.web import server
    fake, p, out = _refused_swap(store, today, extra=True)
    rp = plan.read(p["id"], store)
    text = plan.describe_result(rp)
    assert plan.pending_of(rp) == 0 and plan.refused_items(rp) == 1, text
    assert "apply this proposal again" not in text, text
    assert "file a new change" in text and "NOT put on Garmin: 1 session(s)" in text, text
    view = server._proposal_view(rp, p["id"])
    assert view["pending"] == 0 and view["refused"] == 1 and view["retry_off"] == 0, view
    # A repeat apply (a new approval) writes nothing and is refused again.
    fake.data["calls"] = {}
    again = owner_apply(store, fake, p["id"], today=today)
    assert _calls(fake, "upload") == 0 and _calls(fake, "schedule") == 0, again
    assert plan.pending_of(plan.read(p["id"], store)) == 0


def test_a_refused_single_swap_is_counted_refused_not_pending(store, today):
    """The open card of a change whose ONLY session was refused: the view says
    refused, so the card offers no apply (web-tests: renderProposal)."""
    from runspector.web import server
    fake, p, out = _refused_swap(store, today, extra=False)
    rp = plan.read(p["id"], store)
    assert rp["status"] == "open"
    assert plan.pending_of(rp) == 0 and plan.refused_items(rp) == 1
    view = server._proposal_view(rp, p["id"])
    assert view["pending"] == 0 and view["refused"] == 1 and view["retry_off"] == 0, view
    assert "file a new change" in plan.describe_result(rp)


# ── RV4-03: reused schedule ids in the supersede rule ───────────────────────

def test_a_cancellation_before_a_restore_that_reused_its_id_does_not_clear_it(store, today):
    """e3: C took W off D (schedule id S); A took X off D; C's undo put W back
    and Garmin handed out S again. C's EARLIER cancellation of (S, W) is not
    a cancellation of that restore: A's undo stays refused."""
    fake = _Cancel()
    day, wx, sx = _place(store, today, fake, 2)
    _d, w, s = _place(store, today, fake, 2, minutes=45)
    c = _remove(store, today, s)
    owner_apply(store, fake, c["id"], today=today)
    a = _remove(store, today, sx)
    owner_apply(store, fake, a["id"], today=today)
    assert _on_day(fake, day) == []
    fake.data["next_schedule_ids"] = [s]                 # Garmin reuses the id
    uc = owner_undo(store, fake, c["id"], today=today)
    assert _on_day(fake, day) == [w] and fake.data["schedule"][s]["workoutId"] == w, uc
    _refused_undo(store, fake, a, day, [w], f"{c['id']} (placed)", today)


def test_a_later_cancellation_of_a_reused_id_for_another_workout_does_not_clear_it(
        store, today):
    """e4: B placed WB on D under id S; the athlete deleted it by hand in
    Garmin Connect (no ledger record); Garmin later reused S for E's WE, and
    E's undo cancelled (S, WE). That is no cancellation of (S, WB): A's undo
    stays refused - the ledger cannot say WB is gone."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    owner_apply(store, fake, a["id"], today=today)
    b = _add(store, today, day)
    s = owner_apply(store, fake, b["id"], today=today)["items"][0]["schedule_id"]
    del fake.data["schedule"][s]                         # by hand, outside the app
    e = _add(store, today, day, minutes=35)
    fake.data["next_schedule_ids"] = [s]
    we = owner_apply(store, fake, e["id"], today=today)["items"][0]["workout_id"]
    assert fake.data["schedule"][s]["workoutId"] == we
    ue = owner_undo(store, fake, e["id"], today=today)
    assert ue.get("status") == "undone" and _on_day(fake, day) == [], ue
    _refused_undo(store, fake, a, day, [], f"{b['id']} (placed)", today)


# ── RV4-03: the removal rule's ledger clauses (contract level) ───────────────

def test_removal_established_reads_only_this_proposals_apply_side_cancellation(store, today):
    """c1/c2/c3, at the contract level (the ledger written directly: these
    combinations are not reachable through the API, see the builder's
    mutation notes): only a CONFIRMED APPLY-side cancellation of exactly
    (schedule id, workout id), and the LATEST of them, against later
    schedulings of the workout."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    r = {"day": day.isoformat(), "schedule_id": sid1, "workout_id": w1, "removed": True}
    ok = plan._removal_established
    # c1: an UNDO-side cancellation of that pair is not this removal.
    _insert_event(store, p["id"], "undo", "unschedule", "confirmed",
                  {"schedule_id": sid1, "workout_id": w1})
    assert ok(store, p["id"], r) is False
    # c2: an apply-side cancellation of the same schedule id, another workout.
    _insert_event(store, p["id"], "apply", "unschedule", "confirmed",
                  {"schedule_id": sid1, "workout_id": w1 + 1})
    assert ok(store, p["id"], r) is False
    # c3: cancelled, scheduled again (id reused), cancelled again: the LATEST
    # cancellation decides.
    _insert_event(store, p["id"], "apply", "unschedule", "confirmed",
                  {"schedule_id": sid1, "workout_id": w1})
    _insert_event(store, "p-20260101-000000-0000", "undo", "schedule", "confirmed",
                  {"workout_id": w1, "day": day.isoformat(), "provider_schedule_id": sid1})
    assert ok(store, p["id"], r) is False
    _insert_event(store, p["id"], "apply", "unschedule", "confirmed",
                  {"schedule_id": sid1, "workout_id": w1})
    assert ok(store, p["id"], r) is True


def test_an_attempt_only_the_ledger_records_holds_a_same_day_addition(store, today):
    """g3, at the contract level: another proposal's removal whose file shows
    no step (`rev` 0, `removed` None) but whose `unschedule` the ledger holds
    was attempted - it holds a same-day addition (Option A); untried, it
    holds nothing."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    r = {"day": day.isoformat(), "schedule_id": sid1, "workout_id": w1, "removed": None}
    assert plan._tried(store, a["id"], r) is False
    assert plan._hold_state(store, a["id"], r, own=False,
                            tried=plan._tried(store, a["id"], r)) is None
    _insert_event(store, a["id"], "apply", "unschedule", "unknown",
                  {"schedule_id": sid1, "workout_id": w1,
                   "failure": {"class": "ConnectionRefusedError", "nothing_sent": True}})
    assert plan._tried(store, a["id"], r) is True
    assert plan._hold_state(store, a["id"], r, own=False,
                            tried=plan._tried(store, a["id"], r)) == "not confirmed off"


# ── h1: the non-blocking lock and a sibling asyncio task ────────────────────

def test_the_non_blocking_lock_yields_false_to_a_sibling_task(store):
    """Another asyncio task of THIS thread holds the writer lock: a
    non-blocking attempt answers False at once (the replay then changes
    nothing); a blocking one is refused rather than deadlocking."""
    async def main():
        held, release = asyncio.Event(), asyncio.Event()

        async def holder():
            with write_guard.lock_for(store.path):
                held.set()
                await release.wait()

        t = asyncio.create_task(holder())
        await held.wait()
        with write_guard.lock_for(store.path, blocking=False) as got:
            answer = got
        with pytest.raises(write_guard.Denied), write_guard.lock_for(store.path):
            pass
        release.set()
        await t
        with write_guard.lock_for(store.path, blocking=False) as got:
            return answer, got
    assert asyncio.run(main()) == (False, True)


def test_the_card_names_the_refused_state_as_plan_does():
    """RV4-04: the card tells a refused session from a waiting one by the
    held state's exact text - the same constant as `plan.NOT_REMOVED`."""
    from pathlib import Path
    js = (Path(plan.__file__).parent / "web" / "static" / "cards.js").read_text()
    assert f'export const NOT_REMOVED = "{plan.NOT_REMOVED}";' in js


# ── RV4-10: another change's NOT_REMOVED holds while it stands, not for good ─

def _foreign_refusal(store, today):
    """B's change of the entry on D ends NOT_REMOVED (its target changed);
    C's independent add on D is then held by B (Option A)."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    b = plan.propose_change(store, [{"schedule_id": sid1, "action": "change", "kind": "easy",
                                     "minutes": 30},
                                    {"action": "add", "day": (day + timedelta(days=2)).isoformat(),
                                     "kind": "easy", "minutes": 30}], today=today)
    fake.data["schedule"][sid1]["workoutId"] = 777_010
    _sync_mirror(store, fake, today)
    owner_apply(store, fake, b["id"], today=today)
    c = plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                     "minutes": 30}], today=today)
    fake.data["calls"] = {}
    oc = owner_apply(store, fake, c["id"], today=today)
    assert _calls(fake, "upload") == 0 and _calls(fake, "schedule") == 0, oc
    assert _on_day(fake, day) == [777_010]
    return fake, day, b, c, oc


def _offered_as_waiting(store, c, b):
    from runspector.web import server
    rc = plan.read(c["id"], store)
    assert rc["items"][0]["held_by"][0]["proposal"] == b["id"]
    assert rc["items"][0]["held_by"][0]["state"] == plan.NOT_REMOVED
    assert plan.pending_of(rc) == 1 and plan.refused_items(rc) == 0
    text = plan.describe_result(rc)
    assert "NOT put on Garmin" not in text and "can no longer be made" not in text, text
    view = server._proposal_view(rc, c["id"])
    assert view["pending"] == 1 and view["refused"] == 0, view
    # RV4-13: pending only because the holding change CAN be undone.
    assert view["stuck_by"] == [] and "stuck_by" not in rc, view
    return rc


def test_a_live_foreign_refusal_holds_the_day_and_says_it_waits(store, today):
    """The control: while B stands, C is held (R4-01 across proposals, N-3) -
    an apply writes nothing - and it is told to wait, not to file a new
    change."""
    fake, day, b, c, oc = _foreign_refusal(store, today)
    assert plan.can_be_undone(store, plan.read(b["id"], store))      # B placed its add
    assert "waits until that change is undone" in oc["error"], oc
    assert "file a new change" not in oc["error"], oc
    told = [w for w in oc["warnings"] if b["id"] in w and "NOT added beside it" in w]
    assert told and all("while that change stands" in w and "file a new change" not in w
                        for w in told), oc
    _offered_as_waiting(store, c, b)
    fake.data["calls"] = {}
    again = owner_apply(store, fake, c["id"], today=today)
    assert _calls(fake, "upload") == 0 and _calls(fake, "schedule") == 0, again
    assert _on_day(fake, day) == [777_010]
    _offered_as_waiting(store, c, b)


def test_n3_a_foreign_refusal_that_cleared_is_offered_and_applies(store, today):
    """The reviewer's N3: B is undone, so B holds D no longer. C was never
    refused for good: it stays pending (the card offers the apply), and the
    apply now puts it on beside the changed entry (Option A)."""
    fake, day, b, c, oc = _foreign_refusal(store, today)
    ub = owner_undo(store, fake, b["id"], today=today)
    assert ub.get("status") == "undone", ub
    assert plan._removals_elsewhere(store, c["id"], {day.isoformat()}) == {}
    _offered_as_waiting(store, c, b)
    fake.data["calls"] = {}
    oc2 = owner_apply(store, fake, c["id"], today=today)
    assert _calls(fake, "upload") == 1 and _calls(fake, "schedule") == 1, oc2
    assert not oc2.get("error"), oc2
    wc = oc2["items"][0]["workout_id"]
    assert sorted(_on_day(fake, day)) == sorted([777_010, wc])
    rc = plan.read(c["id"], store)
    assert plan.pending_of(rc) == 0 and plan.refused_items(rc) == 0 and rc["status"] == "applied"


# ── RV4-13: a holder that cannot be undone refuses, never "apply again" ─────

def _stuck_hold(store, today, fake):
    """B: a change of the entry on D whose target changed - NOT_REMOVED, and
    it placed nothing (its undo has nothing to act on). C adds on D and on
    D+3."""
    day, w1, sid1 = _place(store, today, fake, 2)
    b = plan.propose_change(store, [{"schedule_id": sid1, "action": "change", "kind": "easy",
                                     "minutes": 30}], today=today)
    fake.data["schedule"][sid1]["workoutId"] = 777_011
    _sync_mirror(store, fake, today)
    owner_apply(store, fake, b["id"], today=today)
    c = plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                     "minutes": 30},
                                    {"action": "add", "day": (day + timedelta(days=3)).isoformat(),
                                     "kind": "easy", "minutes": 30}], today=today)
    return day, b, c


def test_n4_a_hold_by_a_change_that_cannot_be_undone_is_refused_not_offered(store, today):
    """The reviewer's N4: B cannot be undone, so its hold lasts until D has
    passed. C's D session is refused: not pending, no "apply this proposal
    again", the card offers no apply, and the athlete is told why."""
    from runspector.web import server
    fake = _Cancel()
    day, b, c = _stuck_hold(store, today, fake)
    assert not plan.can_be_undone(store, plan.read(b["id"], store))
    fake.data["calls"] = {}
    oc = owner_apply(store, fake, c["id"], today=today)
    assert _calls(fake, "upload") == 1 and _calls(fake, "schedule") == 1, oc   # D+3 only
    assert sorted(_on_day(fake, day)) == [777_011]
    assert "cannot be undone" in oc["error"] and "file a new change" in oc["error"], oc
    told = [w for w in oc["warnings"] if b["id"] in w and "NOT added beside it" in w]
    assert told and all("cannot be undone" in w and "cannot go on" in w and
                        "waits until" not in w for w in told), oc
    rc = plan.read(c["id"], store)
    assert rc["stuck_by"] == [b["id"]]
    assert plan.pending_of(rc) == 0 and plan.refused_items(rc) == 1
    text = plan.describe_result(rc)
    assert "apply this proposal again" not in text and "file a new change" in text, text
    view = server._proposal_view(rc, c["id"])
    assert view["pending"] == 0 and view["refused"] == 1, view
    assert view["stuck_by"] == [b["id"]], view
    # Prohibited follow-ons: B's undo frees nothing; another apply writes nothing.
    ub = owner_undo(store, fake, b["id"], today=today)
    assert "nothing of this proposal is on the calendar" in ub["error"], ub
    fake.data["calls"] = {}
    owner_apply(store, fake, c["id"], today=today)
    assert _calls(fake, "upload") == 0 and _calls(fake, "schedule") == 0
    assert sorted(_on_day(fake, day)) == [777_011]


def test_a_holder_that_becomes_undoable_puts_the_session_back_in_reach(store, today):
    """`stuck_by` is computed again on every reconciled read (the predicate undo
    uses): B first placed nothing (its add's scheduling was refused, nothing
    sent) - C's D session is refused; B's re-apply then places its add, B
    can be undone, and C's session is pending again (N3 shows the apply
    once B is undone)."""
    fake = _RefuseSchedule()
    day, w1, sid1 = _place(store, today, fake, 2)
    b = plan.propose_change(store, [{"schedule_id": sid1, "action": "change", "kind": "easy",
                                     "minutes": 30},
                                    {"action": "add", "day": (day + timedelta(days=2)).isoformat(),
                                     "kind": "easy", "minutes": 30}], today=today)
    fake.data["schedule"][sid1]["workoutId"] = 777_012
    _sync_mirror(store, fake, today)
    fake.data["refuse_schedule"] = True
    owner_apply(store, fake, b["id"], today=today)
    assert not plan.can_be_undone(store, plan.read(b["id"], store))
    c = plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                     "minutes": 30}], today=today)
    owner_apply(store, fake, c["id"], today=today)
    rc = plan.read(c["id"], store)
    assert plan.pending_of(rc) == 0 and plan.refused_items(rc) == 1
    owner_apply(store, fake, b["id"], today=today)                    # B's add goes on
    assert plan.can_be_undone(store, plan.read(b["id"], store))
    rc = plan.read(c["id"], store)
    assert plan.pending_of(rc) == 1 and plan.refused_items(rc) == 0
    assert "stuck_by" not in rc
    # While B stands the apply still writes nothing (R4-01, N-3 unchanged).
    fake.data["calls"] = {}
    owner_apply(store, fake, c["id"], today=today)
    assert _calls(fake, "upload") == 0 and _calls(fake, "schedule") == 0
    assert _on_day(fake, day) == [777_012]


def _holder_with_a_second_removal(store, today, fake, *, third=False):
    """B changes the entry on D (its target changed: NOT_REMOVED, nothing
    placed) AND takes another entry off D+1 (confirmed, established). B's
    undo has that one to put back (`third`: and one more off D+2). C adds
    on D."""
    day, w1, sid1 = _place(store, today, fake, 2)
    nxt, w2, sid2 = _place(store, today, fake, 3)
    changes = [{"schedule_id": sid1, "action": "change", "kind": "easy", "minutes": 30},
               {"schedule_id": sid2, "action": "remove"}]
    if third:
        sid3 = _place(store, today, fake, 5)[2]
        changes.append({"schedule_id": sid3, "action": "remove"})
    b = plan.propose_change(store, changes, today=today)
    fake.data["schedule"][sid1]["workoutId"] = 777_013
    _sync_mirror(store, fake, today)
    owner_apply(store, fake, b["id"], today=today)
    assert _on_day(fake, nxt) == []
    c = plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                     "minutes": 30}], today=today)
    owner_apply(store, fake, c["id"], today=today)
    return day, nxt, w2, b, c


def test_a_holder_that_can_only_put_something_back_still_counts_as_undoable(store, today):
    """RV4-13 with `undo`'s own predicate: B placed nothing but has an
    established removal to put back, so its undo works and ends the hold.
    C's session is pending (waits); after B's undo, C's apply puts it on."""
    fake = _Cancel()
    day, nxt, w2, b, c = _holder_with_a_second_removal(store, today, fake)
    assert plan.can_be_undone(store, plan.read(b["id"], store))
    rc = plan.read(c["id"], store)
    assert plan.pending_of(rc) == 1 and plan.refused_items(rc) == 0 and "stuck_by" not in rc
    ub = owner_undo(store, fake, b["id"], today=today)
    assert ub.get("status") == "undone" and _on_day(fake, nxt) == [w2], ub
    fake.data["calls"] = {}
    oc = owner_apply(store, fake, c["id"], today=today)
    assert _calls(fake, "schedule") == 1 and not oc.get("error"), oc
    assert sorted(_on_day(fake, day)) == sorted([777_013, oc["items"][0]["workout_id"]])


def test_a_holder_whose_undo_refuses_on_an_unproven_removal_is_not_undoable(store, today):
    """RV4-13, contract level (the contradicting scheduling is written into
    the ledger directly): B's second removal is no longer established, so
    B's undo refuses before any write - although it has another
    established removal (D+5) to put back - so it cannot end the hold, and
    C's session is refused, never offered."""
    fake = _Cancel()
    day, nxt, w2, b, c = _holder_with_a_second_removal(store, today, fake, third=True)
    _insert_event(store, "p-20260101-000000-0000", "undo", "schedule", "unknown",
                  {"workout_id": int(w2), "day": nxt.isoformat()})
    assert not plan.can_be_undone(store, plan.read(b["id"], store))
    ub = owner_undo(store, fake, b["id"], today=today)
    assert ub["error"].startswith("undo refused, nothing was changed"), ub
    rc = plan.read(c["id"], store)
    assert rc["stuck_by"] == [b["id"]]
    assert plan.pending_of(rc) == 0 and plan.refused_items(rc) == 1
    assert "apply this proposal again" not in plan.describe_result(rc)


# RV4-15 (final review of 8b550d2, P3): two changes that hold each other.
# Adopted from the reviewer's probe `test_f2_true_mutual_hold`. Neither change
# placed anything, so neither can be undone: each session is refused, and the
# read terminates (the recursion guard in `_refresh_foreign_undoable`; with the
# guard removed this raises RecursionError).
def _change_plus_add(store, today, sid, add_day):
    return plan.propose_change(store, [{"schedule_id": sid, "action": "change", "kind": "easy",
                                        "minutes": 30},
                                       {"action": "add", "day": add_day.isoformat(), "kind": "easy",
                                        "minutes": 25}], today=today)


def test_two_changes_that_hold_each_other_are_both_refused_and_the_read_terminates(
        store, today, monkeypatch):
    fake = _Cancel()
    d1, _w1, s1 = _place(store, today, fake, 2)
    d2, _w2, s2 = _place(store, today, fake, 3)
    a = _change_plus_add(store, today, s1, d2)
    b = _change_plus_add(store, today, s2, d1)
    fake.data["schedule"][s1]["workoutId"] = 777_201
    fake.data["schedule"][s2]["workoutId"] = 777_202
    _sync_mirror(store, fake, today)
    real = garmin.upload_workout

    def refuse(*_a, **_k):
        raise ConnectionRefusedError("refused")
    monkeypatch.setattr(garmin, "upload_workout", refuse)
    owner_apply(store, fake, a["id"], today=today)
    monkeypatch.setattr(garmin, "upload_workout", real)
    owner_apply(store, fake, b["id"], today=today)
    owner_apply(store, fake, a["id"], today=today)
    ra, rb = plan.read(a["id"], store), plan.read(b["id"], store)
    ha = [h["proposal"] for it in ra["items"] for h in it.get("held_by") or []]
    hb = [h["proposal"] for it in rb["items"] for h in it.get("held_by") or []]
    assert b["id"] in ha and a["id"] in hb
    assert ra.get("stuck_by") == [b["id"]] and rb.get("stuck_by") == [a["id"]]
    assert not plan.can_be_undone(store, ra) and not plan.can_be_undone(store, rb)
    assert plan.pending_of(ra) == 0 and plan.pending_of(rb) == 0
    # Each change: its own not-removed `change` item and its held add.
    assert plan.refused_items(ra) == 2 and plan.refused_items(rb) == 2
    assert _on_day(fake, d1) and _on_day(fake, d2)
