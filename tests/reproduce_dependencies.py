"""R4-01 / R4-02 reproductions on be07cfd (reconstructed; the external
auditor's own files were not available). Reviewer-authored, no source change.
Garmin is always the FakeGarmin-derived `_Cancel` double; no network.

R4-01: a swap whose removal ends `removed=False` because the calendar entry
it was approved against changed (the app's calendar now shows another workout
under that schedule id). Safe: the replacement is NOT placed beside it.

R4-02: A confirms W1 off day D; B then schedules a session on D. [True]: the
provider performs B's scheduling but the receipt is lost (no valid calendar
id: IncompleteReceipt, event 'unknown', claim 'unknown'). [False]: B's
scheduling is confirmed. Undo of A must be refused/held in both: W1 not put
back, A not 'undone'.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import owner_apply, owner_undo
from runspector import garmin, plan
from test_cancellation_contract import _calls, _Cancel, _claims, _events, _on_day, _place


def _remove(store, today, sid):
    return plan.propose_change(store, [{"schedule_id": sid, "action": "remove"}], today=today)


def _add(store, today, day, minutes=30):
    return plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                        "minutes": minutes}], today=today)


def _sync_mirror(store, fake, today):
    lo = today - timedelta(days=plan.CALENDAR_WINDOW[0])
    hi = today + timedelta(days=plan.CALENDAR_WINDOW[1])
    entries, complete = garmin.fetch_scheduled_workouts(fake, lo, hi)
    assert complete
    store.replace_scheduled_workouts(entries, lo, hi)


class _LostReceipt(_Cancel):
    """`lose_receipt`: the provider files the calendar entry, the answer that
    carries its id is lost (an answer without `workoutScheduleId`)."""

    def schedule_workout(self, workout_id, date_str):
        res = super().schedule_workout(workout_id, date_str)
        if self.data.get("lose_receipt"):
            return {}
        return res


# ── R4-01 ───────────────────────────────────────────────────────────────────

def test_changed_calendar_target_does_not_turn_a_swap_into_an_addition(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    assert swap["replaces"][0]["workout_id"] == w1
    # Before the owner presses apply, the calendar entry the swap was approved
    # against changes: schedule sid1 now holds ANOTHER workout (the athlete
    # changed it in Garmin Connect / Garmin reused the id), and the app's
    # calendar read (sync) sees that.
    other = 777_001
    fake.data["schedule"][sid1]["workoutId"] = other
    _sync_mirror(store, fake, today)
    assert plan._scheduled_workout_id(store, sid1, today=today) == other
    fake.data["calls"] = {}
    out = owner_apply(store, fake, swap["id"], today=today)
    after = plan.read(swap["id"], store)
    observed = {
        "uploads": _calls(fake, "upload"),
        "schedules": _calls(fake, "schedule"),
        "cancels": _calls(fake, "cancel"),
        "on_day": _on_day(fake, day),
        "removed": after["replaces"][0].get("removed"),
        "status": after["status"],
    }
    # Safe: the replacement is not placed beside the changed entry - nothing
    # uploaded or scheduled, only the changed entry on D, proposal not applied.
    assert observed == {"uploads": 0, "schedules": 0, "cancels": 0, "on_day": [other],
                        "removed": False, "status": "open"}, (observed, out)


# ── R4-02 ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("receipt_lost", [True, False])
def test_foreign_placement_blocks_restore_even_when_its_receipt_is_unknown(
        store, today, receipt_lost):
    fake = _LostReceipt()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    b = _add(store, today, day)
    owner_apply(store, fake, a["id"], today=today)
    assert _on_day(fake, day) == [] and [e["outcome"] for e in _events(store, a["id"])] == ["confirmed"]
    fake.data["lose_receipt"] = receipt_lost
    ob = owner_apply(store, fake, b["id"], today=today)
    fake.data["lose_receipt"] = False
    wb = ob["items"][0]["workout_id"]
    assert _on_day(fake, day) == [wb], ob            # B's session IS on D either way
    b_sched = [e["outcome"] for e in _events(store, b["id"], "schedule")]
    assert b_sched == (["unknown"] if receipt_lost else ["confirmed"]), b_sched
    assert (ob["items"][0].get("schedule_id") is None) == receipt_lost
    fake.data["calls"] = {}
    out = owner_undo(store, fake, a["id"], today=today)
    observed = {
        "restores": _calls(fake, "restore"),
        "cancels": _calls(fake, "cancel"),
        "on_day": sorted(_on_day(fake, day)),
        "a_status": plan.read(a["id"], store)["status"],
        "refused": bool(out.get("error")),
    }
    assert observed == {"restores": 0, "cancels": 0, "on_day": [wb],
                        "a_status": "applied", "refused": True}, (
        observed, {"b_claims": _claims(store, b["id"]), "b_schedule_events": b_sched,
                   "undo_error": out.get("error"), "undo_warnings": out.get("warnings")})
