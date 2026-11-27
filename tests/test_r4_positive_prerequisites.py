"""R4-01: a dependent replacement goes on Garmin only when ITS removal is
positively established (`plan._removal_established`): `removed is True`, not
put back, a CONFIRMED apply-side `unschedule` of exactly that (schedule id,
workout id) in the writer ledger, and no later scheduling of that workout.
`removed=False` (target changed, target gone, gone without our cancellation,
a skipped day), `None`, unknown or contradictory state never satisfies it.
A dependent whose removal ended `removed=False` is REFUSED for this proposal
(`plan.NOT_REMOVED`): never placed, the status not complete, the athlete told
to file a new change. Across proposals (Option A) the same rule holds the day
until it has passed (N-3). Independent same-day doubles still go on.

Garmin is always the `_Cancel` double; no network. The reproducer's own test
(`reproduce_dependencies.py`) is imported below so the gate collects it.
"""
from __future__ import annotations

import json
from datetime import timedelta

from conftest import owner_apply, owner_undo
from dependency_check import LoggingGarmin, assert_replacement_dependency
from reproduce_dependencies import _sync_mirror
from reproduce_dependencies import (
    test_changed_calendar_target_does_not_turn_a_swap_into_an_addition as _repro,
)
from runspector import plan
from test_cancellation_contract import _calls, _Cancel, _claims, _events, _on_day, _place

#: The reproduction, collected under its R4 name (its own file is not test_*.py).
test_repro_changed_calendar_target_does_not_turn_a_swap_into_an_addition = _repro


def _assoc(store, wid):
    return {w["workout_id"]: w["schedule_id"] for w in store.own_workouts()}.get(wid)


def _refused_state(store, fake, pid, day, on_day, *, up=0, cancels=0):
    """Everything a refused dependent must leave: nothing uploaded or
    scheduled, the calendar as it was, no claim on the session, open."""
    p = plan.read(pid, store)
    assert _calls(fake, "upload") == up and _calls(fake, "schedule") == 0
    assert _calls(fake, "cancel") == cancels
    assert sorted(_on_day(fake, day)) == sorted(on_day)
    assert p["replaces"][0]["removed"] is False
    assert all(k < 0 or k is None for k in _claims(store, pid)), _claims(store, pid)
    assert not p["items"][0].get("workout_id") and not p["items"][0].get("schedule_id")
    assert p["items"][0]["held_by"] == [{"proposal": pid, "schedule_id": p["replaces"][0]["schedule_id"],
                                         "day": p["replaces"][0]["day"], "state": plan.NOT_REMOVED}]
    assert p["status"] == "open"
    return p


def _assert_told(out):
    assert out["error"].startswith("not complete") and "file a new change" in out["error"], out
    assert any("NOT added beside it" in w and "file a new change" in w for w in out["warnings"]), out


# ── same proposal: every route to removed=False ──────────────────────────────

def test_a_swap_whose_target_changed_is_refused_and_stays_refused(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    fake.data["schedule"][sid1]["workoutId"] = 777_001
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    out = owner_apply(store, fake, swap["id"], today=today)
    _refused_state(store, fake, swap["id"], day, [777_001])
    _assert_told(out)
    assert _events(store, swap["id"]) == [] and _events(store, swap["id"], "schedule") == []
    assert _assoc(store, w1) == sid1, "the app's record of W1 is not touched"
    # Prohibited next action: applying again writes nothing and says the same.
    out = owner_apply(store, fake, swap["id"], today=today)
    _refused_state(store, fake, swap["id"], day, [777_001])
    _assert_told(out)
    # Undo has nothing to take back.
    out = owner_undo(store, fake, swap["id"], today=today)
    assert "nothing of this proposal is on the calendar" in out["error"] and \
        _calls(fake, "restore") == 0, out


def test_a_swap_whose_target_is_gone_from_the_calendar_is_refused(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    fake.data["schedule"].pop(sid1)                # deleted in Garmin Connect
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    out = owner_apply(store, fake, swap["id"], today=today)
    _refused_state(store, fake, swap["id"], day, [])
    _assert_told(out)
    assert any("did NOT remove schedule" in w for w in out["warnings"]), out


def test_a_change_edit_whose_target_changed_is_refused(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "change", "kind": "easy",
                                     "minutes": 30}], today=today)
    fake.data["schedule"][sid1]["workoutId"] = 777_002
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    out = owner_apply(store, fake, p["id"], today=today)
    _refused_state(store, fake, p["id"], day, [777_002])
    _assert_told(out)


def test_unclear_then_gone_on_a_fresh_read_is_refused(store, today):
    """The guard's own calendar read timed out (nothing sent, `unclear`),
    then the entry went in Connect: a fresh read finds it gone - removed
    False, NO ledger event. The replacement is refused, never uploaded."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"},
                                    {"action": "add", "day": day.isoformat(), "kind": "easy",
                                     "minutes": 30}], today=today)
    fake.data.update(calendar_timeout_once=True, calls={})
    owner_apply(store, fake, p["id"], today=today)
    assert plan.read(p["id"], store)["replaces"][0]["unclear"] is True
    fake.data["schedule"].pop(sid1)
    out = owner_apply(store, fake, p["id"], today=today)
    _refused_state(store, fake, p["id"], day, [])
    _assert_told(out)
    assert _events(store, p["id"]) == []


def test_the_dependency_checker_agrees_with_a_refused_swap(store, today):
    fake = LoggingGarmin()
    day, w1, sid1 = _place(store, today, fake, 2)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    fake.data["schedule"][sid1]["workoutId"] = 777_003
    _sync_mirror(store, fake, today)
    owner_apply(store, fake, swap["id"], today=today)
    assert not any(e[0] == "schedule" and e[2] == day.isoformat() for e in fake.log[1:])
    assert_replacement_dependency(store, fake, [swap["id"]])


# ── across proposals ────────────────────────────────────────────────────────

def test_a_foreign_removal_that_ended_removed_false_holds_a_same_day_add(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    fake.data["schedule"][sid1]["workoutId"] = 777_004
    _sync_mirror(store, fake, today)
    owner_apply(store, fake, a["id"], today=today)
    ra = plan.read(a["id"], store)["replaces"][0]
    assert ra["removed"] is False and int(ra["rev"]) > 0
    b = plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                     "minutes": 30}], today=today)
    # Disclosed when B is filed...
    assert "waits until" in b["preview"] and b["items"][0]["foreign_deps"][0]["state"] == \
        plan.NOT_REMOVED, b["preview"]
    fake.data["calls"] = {}
    out = owner_apply(store, fake, b["id"], today=today)
    # ...and held: nothing uploaded, W1's slot not doubled.
    assert _calls(fake, "upload") == 0 and _on_day(fake, day) == [777_004], out
    assert plan.read(b["id"], store)["items"][0]["held_by"] == [
        {"proposal": a["id"], "schedule_id": sid1, "day": day.isoformat(),
         "state": plan.NOT_REMOVED}]
    assert plan.read(b["id"], store)["status"] == "open"
    assert any(a["id"] in w and "NOT added beside it" in w for w in out["warnings"]), out
    # The hold is day-bounded (N-3): A's file is kept and shown until then.
    assert plan._held_until_its_day(store, plan.read(a["id"], store))


def test_an_independent_same_day_double_still_goes_on(store, today):
    """Option A: no removal anywhere, nothing to wait for."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    b = plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                     "minutes": 30}], today=today)
    out = owner_apply(store, fake, b["id"], today=today)
    assert sorted(_on_day(fake, day)) == sorted([w1, out["items"][0]["workout_id"]])
    assert out["status"] == "applied" and not out.get("error"), out


def test_an_established_removal_lets_its_replacement_go_on(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    out = owner_apply(store, fake, swap["id"], today=today)
    new = out["items"][0]["workout_id"]
    assert _on_day(fake, day) == [new] and out["status"] == "applied" and not out.get("error")
    p = plan.read(swap["id"], store)
    assert plan._removal_established(store, swap["id"], p["replaces"][0])
    assert [e["outcome"] for e in _events(store, swap["id"])] == ["confirmed"]


# ── the helper itself (routes no owner approval can reach end-to-end) ───────

def _later_unknown_schedule(store, pid, wid, day):
    with store._conn() as c:
        seq = c.execute("SELECT MAX(seq) AS m FROM writer_events").fetchone()["m"] + 1
        row = c.execute("SELECT * FROM writer_events ORDER BY seq DESC LIMIT 1").fetchone()
        c.execute("INSERT INTO writer_events VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (seq, pid, "undo", row["principal"], row["revision"], row["epoch"],
                   row["digest"], "schedule",
                   json.dumps({"workout_id": int(wid), "day": day}), "unknown"))


def test_removal_established_needs_positive_evidence(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    owner_apply(store, fake, swap["id"], today=today)
    r = plan.read(swap["id"], store)["replaces"][0]
    ok = plan._removal_established
    assert ok(store, swap["id"], r) is True
    assert ok(store, swap["id"], {**r, "removed": False}) is False
    assert ok(store, swap["id"], {**r, "removed": None}) is False
    assert ok(store, swap["id"], {**r, "restored": True}) is False
    assert ok(store, swap["id"], {**r, "restored": "unknown"}) is False
    assert ok(store, swap["id"], {**r, "workout_id": int(w1) + 1}) is False   # another identity
    assert ok(store, swap["id"], {**r, "schedule_id": None}) is False
    assert ok(store, "p-20260101-000000-0000", r) is False                  # not THIS proposal's
    assert ok(None, swap["id"], r) is False                                  # no ledger: closed
    # A later scheduling of the same workout, even unknown, contradicts it.
    _later_unknown_schedule(store, swap["id"], w1, day.isoformat())
    assert ok(store, swap["id"], r) is False


def test_a_skipped_past_day_removal_is_not_a_removal():
    """`removed=False` for a day that had passed (unreachable end-to-end under
    the day-bound approval): it never frees its own dependents, and as an
    untried removal it holds nothing for another proposal."""
    r = {"day": "2026-06-01", "schedule_id": 1, "workout_id": 2, "removed": False}
    assert plan._hold_state(None, "p-x", r, own=True) == plan.NOT_REMOVED
    assert plan._hold_state(None, "p-x", r, own=False) is None
    assert plan._hold_state(None, "p-x", {**r, "rev": 1}, own=False) == plan.NOT_REMOVED
    assert plan._hold_state(None, "p-x", {**r, "removed": None}, own=True) == "not confirmed off"
    assert plan._hold_state(None, "p-x", {**r, "removed": None, "unclear": True},
                            own=False) == "unsettled"


def test_undo_refuses_a_removal_the_ledger_no_longer_establishes(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    new = owner_apply(store, fake, swap["id"], today=today)["items"][0]["workout_id"]
    _later_unknown_schedule(store, "p-20260101-000000-0000", w1, day.isoformat())
    fake.data["calls"] = {}
    out = owner_undo(store, fake, swap["id"], today=today)
    assert out["error"].startswith("undo refused, nothing was changed") and \
        "not established" in out["error"], out
    assert _calls(fake, "cancel") == 0 and _calls(fake, "restore") == 0
    assert _on_day(fake, day) == [new] and plan.read(swap["id"], store)["status"] == "applied"


def test_a_cross_day_move_whose_old_day_was_not_removed_is_refused(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    to = day + timedelta(days=2)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "move",
                                     "day": to.isoformat()}], today=today)
    fake.data["schedule"][sid1]["workoutId"] = 777_005
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    out = owner_apply(store, fake, p["id"], today=today)
    assert _calls(fake, "upload") == 0 and _calls(fake, "schedule") == 0, out
    assert _on_day(fake, to) == [] and _on_day(fake, day) == [777_005]
    assert plan.read(p["id"], store)["items"][0]["held_by"][0]["state"] == plan.NOT_REMOVED
    _assert_told(out)


def test_a_foreign_file_removed_true_contradicted_by_a_later_scheduling_holds_a_same_day_add(
        store, today):
    """Stale local state across proposals: A's file says W1 is off (removed
    True, confirmed in the ledger), but a LATER scheduling of W1 - outcome
    unknown, e.g. a put-back whose answer was lost - is newer durable
    evidence that W1 may be back on D. The file's `removed=True` is not
    accepted: B's same-day addition is held as "not confirmed off"."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    owner_apply(store, fake, a["id"], today=today)
    assert plan.read(a["id"], store)["replaces"][0]["removed"] is True
    _later_unknown_schedule(store, a["id"], w1, day.isoformat())
    ra = plan.read(a["id"], store)["replaces"][0]
    assert ra["removed"] is True and not ra.get("restored")          # the file still says off
    assert not plan._removal_established(store, a["id"], ra)
    b = plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                     "minutes": 30}], today=today)
    fake.data["calls"] = {}
    out = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "upload") == 0 and _calls(fake, "schedule") == 0, out
    assert _on_day(fake, day) == []
    pb = plan.read(b["id"], store)
    assert pb["items"][0]["held_by"] == [{"proposal": a["id"], "schedule_id": sid1,
                                          "day": day.isoformat(), "state": "not confirmed off"}]
    assert pb["status"] == "open" and not pb["items"][0].get("workout_id")
    assert any(a["id"] in w for w in out["warnings"]), out
