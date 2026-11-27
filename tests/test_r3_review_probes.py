"""Independent R3 review probes for HEAD 1055bab (uncommitted, reviewer-owned).

Each probe asserts SAFE behaviour under the Owner contracts; a failing probe is
a finding. Garmin is always a double (FakeGarmin subclasses); no network.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import FakeGarmin, owner_apply, owner_undo, seed_current_evidence
from runspector import plan, write_guard
from runspector.store import Store
from test_cancellation_contract import _calls, _Cancel, _claims, _Crash, _events, _on_day, _place, _replacing


def _all_text(out: dict) -> str:
    return " ".join([str(out.get("error") or "")] + list(out.get("warnings") or []))


# ── R3-01: exact-bool contract, every malformed answer, direct boundary ─────

@pytest.mark.parametrize("answer", [1, 1.0, "True", True.__class__.__mro__, 0, 0.0, "False",
                                    None, {"ok": True}, [True], type("B", (), {"__bool__":
                                                                              lambda s: True})()],
                         ids=lambda a: type(a).__name__)
def test_probe_unschedule_never_confirmed_without_exact_true(store, today, answer):
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=True)
    up = _calls(fake, "upload")
    fake.data.update(mode="keep", answer=answer)
    out = owner_apply(store, fake, pid, today=today)
    ev = _events(store, pid)
    assert [e["outcome"] for e in ev] == ["unknown"], ev
    assert write_guard.cancellation_unresolved(store, sid1)
    r = plan.read(pid, store)["replaces"][0]
    assert r["removed"] is not True and r.get("cancel_unresolved") is True
    assert _calls(fake, "upload") == up, "replacement must wait"
    assert day.isoformat() in (out.get("uncertain_days") or [])
    # restart + retry: never re-sent
    fresh = Store(store.path)
    fresh.reap_stale_claims(minutes=-1)
    owner_apply(fresh, fake, pid, today=today)
    assert _calls(fake, "cancel") == 1 and _calls(fake, "upload") == up


def test_probe_denied_raised_by_provider_inside_call_with_ambiguous_context(store, today):
    """A refusal whose context is an AmbiguousOutcome is not a no-op."""
    class Odd(_Cancel):
        def conditional_unschedule_workout(self, sid, wid):
            self._n("cancel")
            try:
                raise write_guard.AmbiguousOutcome("lost")
            except write_guard.AmbiguousOutcome:
                raise write_guard.Denied("declined")  # noqa: B904 - implicit __context__ is the probe
    fake = Odd()
    day, w1, sid1, pid = _replacing(store, today, fake, change=False)
    owner_apply(store, fake, pid, today=today)
    assert write_guard.cancellation_unresolved(store, sid1)


# ── R2-01 re-check at upload/schedule: malformed receipts never confirmed ──

@pytest.mark.parametrize("bad", [None, {}, {"workoutId": True}, {"workoutId": "007"},
                                 {"workoutId": 0}, {"workoutId": -3}, {"workoutId": 1.5},
                                 {"workoutId": 2**63}, "OK", [1]], ids=repr)
def test_probe_upload_malformed_receipt_is_unknown(store, today, bad):
    class F(FakeGarmin):
        def upload_running_workout(self, w):
            self.upload_workout(w.to_dict())
            return bad
    seed_current_evidence(store, today)
    p = plan.propose(store, "easy", duration_min=40, day=today + timedelta(days=2), today=today)
    f = F()
    out = owner_apply(store, f, p["id"], today=today)
    assert not out["items"][0].get("workout_id")
    assert out["items"][0].get("upload_unknown") is True
    assert _claims(store, p["id"]).get(0) == "unknown"
    assert [e["outcome"] for e in _events(store, p["id"], "upload")] == ["unknown"]
    again = owner_apply(store, f, p["id"], today=today)
    assert len(f.data.get("library", {})) == 1, ("re-uploaded", again)


@pytest.mark.parametrize("bad", [None, {"workoutScheduleId": True}, {"workoutScheduleId": "0"},
                                 {"workoutScheduleId": " 5"}, {"id": 5}], ids=repr)
def test_probe_schedule_malformed_receipt_is_unknown_and_not_retried(store, today, bad):
    class F(FakeGarmin):
        def schedule_workout(self, wid, d):
            super().schedule_workout(wid, d)
            return bad
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    f = F()
    out = owner_apply(store, f, p["id"], today=today)
    it = out["items"][0]
    assert it.get("schedule_id") is None and it.get("schedule_unknown") is True
    assert [e["outcome"] for e in _events(store, p["id"], "schedule")] == ["unknown"]
    owner_apply(store, f, p["id"], today=today)
    assert len(f.data["schedule"]) == 1, "scheduled twice"
    assert "On Garmin" not in plan.describe_result(out) or "unclear" in plan.describe_result(out)


# ── R3-02: dependency rule ───────────────────────────────────────────────────

def test_probe_cross_day_move_waits_for_refused_removal(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    to = day + timedelta(days=2)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "move",
                                     "day": to.isoformat()}], today=today)
    up, sch = _calls(fake, "upload"), _calls(fake, "schedule")
    fake.data.update(mode="keep", answer=False)
    out = owner_apply(store, fake, p["id"], today=today)
    assert _calls(fake, "upload") == up and _calls(fake, "schedule") == sch, out
    assert _on_day(fake, to) == [] and _on_day(fake, day) == [w1]
    fake.data["mode"] = None
    out = owner_apply(store, fake, p["id"], today=today)
    assert _on_day(fake, day) == [] and len(_on_day(fake, to)) == 1, out


def test_probe_multi_day_swap_holds_every_item_on_any_refusal(store, today):
    """Plain swap records no relation: any refused entry holds all items."""
    fake = _Cancel()
    d1, w1, s1 = _place(store, today, fake, 2)
    d2, w2, s2 = _place(store, today, fake, 4)
    p = plan.propose(store, "easy", duration_min=30, day=d1, today=today, replaces=[s1, s2])
    up = _calls(fake, "upload")
    fake.data["answers"] = {int(s1): True, int(s2): False}
    out = owner_apply(store, fake, p["id"], today=today)
    assert _calls(fake, "upload") == up, out
    assert plan.retry_of(plan.read(p["id"], store)) == 1


def test_probe_independent_add_on_other_day_not_blocked_by_unresolved(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    other = today + timedelta(days=4)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"},
                                    {"action": "add", "day": other.isoformat(), "kind": "easy",
                                     "minutes": 30}], today=today)
    fake.data.update(mode="keep", answer=None)
    owner_apply(store, fake, p["id"], today=today)
    assert len(_on_day(fake, other)) == 1


# ── crash windows after a CONFIRMED effect, before the file is saved ────────

def test_probe_apply_crash_after_confirmed_cancellation_restart_tells_truth(store, today,
                                                                           monkeypatch):
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=False)
    real = plan._after_removal

    def boom(*a, **k):
        raise _Crash()
    monkeypatch.setattr(plan, "_after_removal", boom)
    with pytest.raises(_Crash):
        owner_apply(store, fake, pid, today=today)
    monkeypatch.setattr(plan, "_after_removal", real)
    assert [e["outcome"] for e in _events(store, pid)] == ["confirmed"]
    assert _on_day(fake, day) == [], "the entry IS off on Garmin"
    fresh = Store(store.path)
    fresh.reap_stale_claims(minutes=-1)
    out = owner_apply(fresh, fake, pid, today=today)
    text = _all_text(out) + plan.describe_result(out)
    assert "still on the calendar" not in text, text
    r = plan.read(pid, fresh)["replaces"][0]
    # The ledger says confirmed: the proposal must not lose that removal
    # (otherwise undo cannot put it back and the replacement waits forever).
    assert r.get("removed") is True or _on_day(fake, day), (r, text)


def test_probe_undo_crash_after_confirmed_cancellation_restart_tells_truth(store, today,
                                                                          monkeypatch):
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=True)
    out = owner_apply(store, fake, pid, today=today)
    new = out["items"][0]["workout_id"]
    real = Store.record_workout
    armed = {"on": True}

    def boom(self, wid, **kw):
        if armed["on"] and kw.get("schedule_id", 1) is None and int(wid) == int(new):
            armed["on"] = False
            raise _Crash()
        return real(self, wid, **kw)
    monkeypatch.setattr(Store, "record_workout", boom)
    with pytest.raises(_Crash):
        owner_undo(store, fake, pid, today=today)
    monkeypatch.setattr(Store, "record_workout", real)
    assert _on_day(fake, day) == [], "replacement IS off on Garmin"
    fresh = Store(store.path)
    out = owner_undo(fresh, fake, pid, today=today)
    text = _all_text(out) + plan.describe_undo(out)
    assert "could not take it off" not in text, text


# ── P2-04: what the athlete is told ─────────────────────────────────────────

@pytest.mark.parametrize("answer", [None, 1, {"status": "unknown"}], ids=repr)
def test_probe_removal_only_ambiguous_never_says_nothing_taken_off(store, today, answer):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    fake.data.update(mode="remove", answer=answer)    # it DID come off, answer ambiguous
    out = owner_apply(store, fake, p["id"], today=today)
    assert _on_day(fake, day) == []
    assert "nothing was taken off" not in str(out.get("error") or ""), out.get("error")


def test_probe_undo_after_ambiguous_apply_cancel_does_not_tell_to_take_off_old(store, today):
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=True)
    fake.data.update(mode="keep", answer=None)
    owner_apply(store, fake, pid, today=today)
    out = owner_undo(store, fake, pid, today=today)
    assert out.get("status") != "undone"
    # The only thing on that day is the athlete's OWN old entry; "take it off"
    # would make the athlete delete the session the undo should keep.
    assert "take it off there" not in str(out.get("error") or ""), out.get("error")
