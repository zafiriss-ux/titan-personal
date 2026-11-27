"""R4-03 reproduction on be07cfd (reconstructed; the external auditor's own
file was not available). Reviewer-authored, no source change. Garmin is
always the FakeGarmin-derived `_Cancel` double; no network.

Precondition: an undo of proposal P took session W (schedule S) off Garmin -
the ledger CONFIRMED the cancellation - and the process died before the app's
record, the claim and the proposal file followed. `plan.read(P, store)`
recovers that (`_reconcile` -> `_replay_confirmed_cancellations`).

[True]: a reader starts that recovery and is paused deterministically after
its last ledger read in the replay (`_last_confirmed_schedule` returned, i.e.
the snapshot on which it decides to replay the cancellation). Meanwhile a
writer (an owner-approved apply of P) recovers, schedules W again and Garmin
hands back the same calendar id S - a newer confirmed scheduling. The reader
then resumes on its stale decision.
[False]: the same steps sequentially (control).

Safe: the newer W->S association is not cleared, its claim is not released,
a further apply schedules no duplicate, and a repeated read changes nothing.
Synchronisation is threading.Event with timeouts only; no sleeps.
"""
from __future__ import annotations

import threading
from datetime import timedelta

import pytest

from conftest import owner_apply, owner_undo, seed_current_evidence
from runspector import plan
from test_cancellation_contract import _calls, _Cancel, _claims, _Crash, _events, _on_day

T = 10  # seconds; a timeout here is a failure, never a pacing device


def _assoc(store, wid):
    return {w["workout_id"]: w["schedule_id"] for w in store.own_workouts()}.get(wid)


def _crashed_undo(store, today, fake, monkeypatch):
    """P placed W on D as S; its undo's cancellation is CONFIRMED in the
    ledger, then the process dies (BaseException) before the app's record,
    the scheduling claim and the proposal file are updated."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied", out
    wid, sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    real = store.record_workout

    def die(*a, **k):
        raise _Crash()

    monkeypatch.setattr(store, "record_workout", die)
    with pytest.raises(_Crash):
        owner_undo(store, fake, p["id"], today=today)
    monkeypatch.setattr(store, "record_workout", real)
    assert _on_day(fake, day) == []
    assert [(e["action"], e["outcome"]) for e in _events(store, p["id"])] == [("undo", "confirmed")]
    assert _assoc(store, wid) == sid                         # the record lags
    assert _claims(store, p["id"])[plan.SCHEDULE_CLAIM_BASE] == "done"
    return p["id"], day, wid, sid


@pytest.mark.parametrize("concurrent", [True, False])
def test_reconciled_read_cannot_clear_a_newer_schedule_and_release_its_claim(
        store, today, monkeypatch, concurrent):
    fake = _Cancel()
    pid, day, wid, sid = _crashed_undo(store, today, fake, monkeypatch)
    claim = plan.SCHEDULE_CLAIM_BASE - 0
    # Garmin hands the same calendar id out again for the re-scheduling.
    fake.data["next_schedule_ids"] = [sid]

    def writer():
        out = owner_apply(store, fake, pid, today=today)
        assert out["items"][0]["schedule_id"] == sid, out
        assert _events(store, pid, "schedule")[-1]["outcome"] == "confirmed"
        assert _assoc(store, wid) == sid and _claims(store, pid)[claim] == "done"
        assert _on_day(fake, day) == [wid]
        return out

    if concurrent:
        paused, resume = threading.Event(), threading.Event()
        real_last = plan._last_confirmed_schedule
        errors: list[BaseException] = []

        def hooked(st):
            snap = real_last(st)          # the reader's ledger snapshot, decision follows
            if threading.current_thread().name == "r4-reader" and not paused.is_set():
                paused.set()
                if not resume.wait(T):
                    raise TimeoutError("reader was never resumed")
            return snap

        monkeypatch.setattr(plan, "_last_confirmed_schedule", hooked)

        def reader():
            try:
                plan.read(pid, store)
            except BaseException as exc:  # noqa: BLE001 - reported below
                errors.append(exc)

        t = threading.Thread(target=reader, name="r4-reader", daemon=True)
        t.start()
        assert paused.wait(T), "reader never reached the replay decision"
        try:
            writer()                      # the newer confirmed scheduling
        finally:
            resume.set()
        t.join(T)
        assert not t.is_alive() and not errors, errors
        monkeypatch.setattr(plan, "_last_confirmed_schedule", real_last)
    else:
        plan.read(pid, store)             # recovery completes first
        writer()
        plan.read(pid, store)             # then the same read again

    after_race = {"assoc": _assoc(store, wid), "claim": _claims(store, pid).get(claim),
                  "item_schedule_id": plan.read(pid, store)["items"][0]["schedule_id"]}
    again = {"assoc": _assoc(store, wid), "claim": _claims(store, pid).get(claim),
             "item_schedule_id": plan.read(pid, store)["items"][0]["schedule_id"]}
    fake.data["calls"] = {}
    out = owner_apply(store, fake, pid, today=today)
    observed = {
        "after_race": after_race,
        "repeated_read": again,
        "further_apply_schedules": _calls(fake, "schedule"),
        "on_day": _on_day(fake, day),
    }
    newer = {"assoc": sid, "claim": "done", "item_schedule_id": sid}
    assert observed == {"after_race": newer, "repeated_read": newer,
                        "further_apply_schedules": 0, "on_day": [wid]}, (
        observed, {"further_apply_error": out.get("error"),
                   "schedule_events": [(e["seq"], e["action"], e["outcome"],
                                        e["evidence"].get("provider_schedule_id"))
                                       for e in _events(store, pid, "schedule")],
                   "unschedule_events": [(e["seq"], e["action"], e["outcome"])
                                         for e in _events(store, pid)]})
