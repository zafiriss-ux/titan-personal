"""R4-02: an undo never puts an entry back on day D beside a session another
proposal placed - or MAY have placed - there after the entry came off. A
scheduling whose outcome is unknown (lost answer, no valid receipt,
interrupted in flight) blocks exactly like a confirmed one: losing the
answer never grants more (invariant B). Relevance is the day plus ledger
order after the removal; an unknown placement on another day, or before the
removal, does not block. Only a later CONFIRMED cancellation of exactly a
placement's receipt (schedule id, workout id) clears it; an unknown placement
has no receipt, so nothing but an operator's reconciliation does.

The failure modes are injected two ways and named so: `exception_*` tests
raise inside the provider double (an `Exception` or the `_Crash`
BaseException); hard kills (`os._exit`) are in `test_r4_process_safety.py`.
Garmin is always a `_Cancel` double; no network.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from conftest import owner_apply, owner_undo
from dependency_check import LoggingGarmin, assert_replacement_dependency, ledger_violations
from reproduce_dependencies import _LostReceipt
from reproduce_dependencies import (
    test_foreign_placement_blocks_restore_even_when_its_receipt_is_unknown as _repro,
)
from runspector import garmin, plan
from test_cancellation_contract import _calls, _Cancel, _claims, _Crash, _events, _on_day, _place

#: The reproduction, collected under its R4 name (its own file is not test_*.py).
test_repro_foreign_placement_blocks_restore_even_when_its_receipt_is_unknown = _repro

CLAIM = plan.SCHEDULE_CLAIM_BASE                      # the scheduling claim of item 0


def _remove(store, today, sid):
    return plan.propose_change(store, [{"schedule_id": sid, "action": "remove"}], today=today)


def _add(store, today, day, minutes=30):
    return plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                        "minutes": minutes}], today=today)


class _Faulty(_Cancel):
    """`fault` on the next schedule: 'lost' files the entry and raises
    TimeoutError (answer lost after filing); 'crash' files it and dies
    (`_Crash`, a BaseException); 'no_receipt' files it and answers without an
    id."""

    def schedule_workout(self, workout_id, date_str):
        fault = self.data.pop("fault", None)
        res = super().schedule_workout(workout_id, date_str)
        if fault == "lost":
            raise TimeoutError("read timed out")
        if fault == "crash":
            raise _Crash()
        if fault == "no_receipt":
            return {}
        return res


def _a_off_then_b(store, today, fake, *, b_day_offset=0):
    """A takes W1 off D (confirmed); B's same-day (or other-day) add follows."""
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    b = _add(store, today, day + timedelta(days=b_day_offset))
    owner_apply(store, fake, a["id"], today=today)
    assert _on_day(fake, day) == [] and [e["outcome"] for e in _events(store, a["id"])] == \
        ["confirmed"]
    return day, w1, sid1, a, b


def _assert_undo_refused(store, fake, a, day, on_day, *, how):
    fake.data["calls"] = {}
    out = owner_undo(store, fake, a["id"], today=store_today(store))
    assert out["error"].startswith("undo refused, nothing was changed"), out
    assert how in out["error"], out
    assert "check Garmin Connect" in out["error"], out
    assert _calls(fake, "restore") == 0 and _calls(fake, "cancel") == 0, out
    assert sorted(_on_day(fake, day)) == sorted(on_day)
    pa = plan.read(a["id"], store)
    assert pa["status"] == "applied" and not pa.get("undone_at")
    assert pa["replaces"][0]["removed"] is True and not pa["replaces"][0].get("restored")
    # Prohibited next action: the same undo again writes nothing either.
    out2 = owner_undo(store, fake, a["id"], today=store_today(store))
    assert out2["error"].startswith("undo refused") and _calls(fake, "restore") == 0
    return out


def store_today(store):
    from runspector import paths
    return paths.today()


# ── unknown placements block ────────────────────────────────────────────────

def test_exception_lost_answer_after_filing_blocks_the_undo(store, today):
    fake = _Faulty()
    day, w1, sid1, a, b = _a_off_then_b(store, today, fake)
    fake.data["fault"] = "lost"
    ob = owner_apply(store, fake, b["id"], today=today)
    wb = ob["items"][0]["workout_id"]
    assert _on_day(fake, day) == [wb]                       # Garmin filed it
    assert [e["outcome"] for e in _events(store, b["id"], "schedule")] == ["unknown"]
    assert _claims(store, b["id"])[CLAIM] == "unknown"
    assert ob["items"][0].get("schedule_id") is None and ob["items"][0].get("schedule_unknown")
    out = _assert_undo_refused(store, fake, a, day, [wb], how=f"{b['id']} (outcome unknown)")
    assert "may have placed" in out["error"]
    # B is not scheduled a second time by a re-apply (its claim stays unknown).
    fake.data["calls"] = {}
    owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "schedule") == 0 and _on_day(fake, day) == [wb]


def test_exception_crash_interrupted_placement_blocks_the_undo(store, today):
    fake = _Faulty()
    day, w1, sid1, a, b = _a_off_then_b(store, today, fake)
    fake.data["fault"] = "crash"
    with pytest.raises(_Crash):
        owner_apply(store, fake, b["id"], today=today)
    assert len(_on_day(fake, day)) == 1
    wb = _on_day(fake, day)[0]
    assert [e["outcome"] for e in _events(store, b["id"], "schedule")] == ["unknown"]
    assert _claims(store, b["id"])[CLAIM] == "sending"
    _assert_undo_refused(store, fake, a, day, [wb], how=f"{b['id']} (outcome unknown)")


def test_exception_in_flight_claim_without_an_event_blocks_the_undo(store, today, monkeypatch):
    """The scheduling claim went 'sending' and the process died before the
    effect recorded anything: no ledger event, the claim alone says it may
    have gone out."""
    fake = _Cancel()
    day, w1, sid1, a, b = _a_off_then_b(store, today, fake)

    real = garmin.schedule

    def die(*a_, **k):
        raise _Crash()
    monkeypatch.setattr(garmin, "schedule", die)
    with pytest.raises(_Crash):
        owner_apply(store, fake, b["id"], today=today)
    monkeypatch.setattr(garmin, "schedule", real)
    assert _events(store, b["id"], "schedule") == [] and _claims(store, b["id"])[CLAIM] == "sending"
    assert _on_day(fake, day) == []
    _assert_undo_refused(store, fake, a, day, [], how=f"{b['id']} (scheduling in flight)")


def test_exception_no_receipt_blocks_the_undo(store, today):
    fake = _Faulty()
    day, w1, sid1, a, b = _a_off_then_b(store, today, fake)
    fake.data["fault"] = "no_receipt"
    ob = owner_apply(store, fake, b["id"], today=today)
    wb = ob["items"][0]["workout_id"]
    assert [e["outcome"] for e in _events(store, b["id"], "schedule")] == ["unknown"]
    _assert_undo_refused(store, fake, a, day, [wb], how=f"{b['id']} (outcome unknown)")


# ── relevance: day and ledger order ─────────────────────────────────────────

def test_an_unknown_placement_on_another_day_does_not_block(store, today):
    fake = _Faulty()
    day, w1, sid1, a, b = _a_off_then_b(store, today, fake, b_day_offset=1)
    fake.data["fault"] = "lost"
    owner_apply(store, fake, b["id"], today=today)
    assert [e["outcome"] for e in _events(store, b["id"], "schedule")] == ["unknown"]
    fake.data["calls"] = {}
    out = owner_undo(store, fake, a["id"], today=today)
    assert _calls(fake, "restore") == 1 and _on_day(fake, day) == [w1], out
    assert out["status"] == "undone" and not out.get("error"), out


def test_an_unknown_placement_before_the_removal_does_not_block(store, today):
    fake = _Faulty()
    day, w1, sid1 = _place(store, today, fake, 2)
    b = _add(store, today, day)
    fake.data["fault"] = "lost"
    wb = owner_apply(store, fake, b["id"], today=today)["items"][0]["workout_id"]
    a = _remove(store, today, sid1)
    owner_apply(store, fake, a["id"], today=today)
    assert _on_day(fake, day) == [wb]
    fake.data["calls"] = {}
    out = owner_undo(store, fake, a["id"], today=today)
    assert _calls(fake, "restore") == 1 and sorted(_on_day(fake, day)) == sorted([w1, wb]), out
    assert out["status"] == "undone", out


# ── superseding evidence ────────────────────────────────────────────────────

def test_a_confirmed_cancellation_of_exactly_that_placement_clears_it(store, today):
    fake = _Cancel()
    day, w1, sid1, a, b = _a_off_then_b(store, today, fake)
    ob = owner_apply(store, fake, b["id"], today=today)
    sb = ob["items"][0]["schedule_id"]
    assert owner_undo(store, fake, b["id"], today=today)["status"] == "undone"
    assert [(e["evidence"]["schedule_id"], e["outcome"]) for e in _events(store, b["id"])] == \
        [(sb, "confirmed")]
    out = owner_undo(store, fake, a["id"], today=today)
    assert _on_day(fake, day) == [w1] and out["status"] == "undone", out


def test_an_unrelated_later_cancellation_on_the_day_does_not_clear_an_unknown(store, today):
    """B's placement on D is unknown; afterwards C takes ANOTHER session off D
    (confirmed). Same day, same kind of event, later seq - but not B's entry:
    A's undo stays refused."""
    fake = _Faulty()
    day, w1, sid1 = _place(store, today, fake, 2)
    _, w2, sid2 = _place(store, today, fake, 2, minutes=45)
    a = _remove(store, today, sid1)
    b = _add(store, today, day)
    c = _remove(store, today, sid2)
    owner_apply(store, fake, a["id"], today=today)
    fake.data["fault"] = "lost"
    wb = owner_apply(store, fake, b["id"], today=today)["items"][0]["workout_id"]
    owner_apply(store, fake, c["id"], today=today)
    assert [e["outcome"] for e in _events(store, c["id"])] == ["confirmed"]
    assert _on_day(fake, day) == [wb]
    _assert_undo_refused(store, fake, a, day, [wb], how=f"{b['id']} (outcome unknown)")


# ── the dependency checker ──────────────────────────────────────────────────

def _ev(seq, pid, action, op, outcome, **evidence):
    return {"seq": seq, "proposal": pid, "action": action, "operation": op, "outcome": outcome,
            "evidence": evidence}


D = "2026-06-12"


@pytest.mark.parametrize("events,in_flight,flagged", [
    ([_ev(1, "p-a", "apply", "unschedule", "confirmed", workout_id=1, schedule_id=11),
      _ev(2, "p-b", "apply", "schedule", "unknown", workout_id=2, day=D),
      _ev(3, "p-a", "undo", "schedule", "confirmed", workout_id=1, day=D)], [], True),
    ([_ev(1, "p-b", "apply", "schedule", "unknown", workout_id=2, day=D),
      _ev(2, "p-a", "apply", "unschedule", "confirmed", workout_id=1, schedule_id=11),
      _ev(3, "p-a", "undo", "schedule", "confirmed", workout_id=1, day=D)], [], False),
    ([_ev(1, "p-a", "apply", "unschedule", "confirmed", workout_id=1, schedule_id=11),
      _ev(2, "p-b", "apply", "schedule", "unknown", workout_id=2, day="2026-06-13"),
      _ev(3, "p-a", "undo", "schedule", "confirmed", workout_id=1, day=D)], [], False),
    ([_ev(1, "p-a", "apply", "unschedule", "confirmed", workout_id=1, schedule_id=11),
      _ev(3, "p-a", "undo", "schedule", "confirmed", workout_id=1, day=D)], [("p-b", D)], True),
], ids=["unknown-after-removal", "unknown-before-removal", "other-day", "in-flight-claim"])
def test_the_checker_flags_a_put_back_beside_an_unknown_placement(events, in_flight, flagged):
    assert bool(ledger_violations(events, in_flight)) is flagged


def test_the_checker_passes_the_refused_undo(store, today):
    fake = LoggingGarmin()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    b = _add(store, today, day)
    owner_apply(store, fake, a["id"], today=today)
    real = fake.schedule_workout

    def lost(workout_id, date_str):
        real(workout_id, date_str)
        raise TimeoutError("read timed out")
    fake.schedule_workout = lost
    owner_apply(store, fake, b["id"], today=today)
    fake.schedule_workout = real
    owner_undo(store, fake, a["id"], today=today)
    assert not any(e[0] == "restore" for e in fake.log)
    assert_replacement_dependency(store, fake, [a["id"], b["id"]])


def test_a_confirmed_later_session_still_blocks_as_before(store, today):
    """The conservative F-4 guard is unchanged: a confirmed, independent later
    session of another proposal blocks too."""
    fake = _LostReceipt()
    day, w1, sid1, a, b = _a_off_then_b(store, today, fake)
    wb = owner_apply(store, fake, b["id"], today=today)["items"][0]["workout_id"]
    _assert_undo_refused(store, fake, a, day, [wb], how=f"{b['id']} (placed)")


def test_an_unrelated_later_cancellation_on_the_day_does_not_clear_a_confirmed_placement(
        store, today):
    """B CONFIRMED a session on D after A's removal; afterwards C takes
    ANOTHER session off D (confirmed). Same day, later seq, a cancellation -
    but not of B's receipt (schedule id, workout id): A's undo stays refused."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    _, w2, sid2 = _place(store, today, fake, 2, minutes=45)
    a = _remove(store, today, sid1)
    b = _add(store, today, day)
    c = _remove(store, today, sid2)
    owner_apply(store, fake, a["id"], today=today)
    wb = owner_apply(store, fake, b["id"], today=today)["items"][0]["workout_id"]
    owner_apply(store, fake, c["id"], today=today)
    assert [e["outcome"] for e in _events(store, c["id"])] == ["confirmed"]
    assert _on_day(fake, day) == [wb]
    _assert_undo_refused(store, fake, a, day, [wb], how=f"{b['id']} (placed)")


def _insert_event(store, pid, action, op, outcome, evidence):
    with store._conn() as c:
        row = c.execute("SELECT * FROM writer_events ORDER BY seq DESC LIMIT 1").fetchone()
        c.execute("INSERT INTO writer_events VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (row["seq"] + 1, pid, action, row["principal"], row["revision"], row["epoch"],
                   row["digest"], op, json.dumps(evidence), outcome))


def test_a_confirmed_placement_without_a_valid_receipt_blocks_the_undo(store, today):
    """A `schedule` event recorded confirmed but without a valid calendar id
    (not producible by `garmin.schedule`, which confirms only with one) is
    not a placement that a cancellation can be shown to cover: it blocks."""
    fake = _Cancel()
    day, w1, sid1, a, b = _a_off_then_b(store, today, fake)
    _insert_event(store, "p-ledger-only", "apply", "schedule", "confirmed",
                  {"workout_id": 4242, "day": day.isoformat()})
    _assert_undo_refused(store, fake, a, day, [], how="p-ledger-only (no valid receipt)")


def test_the_dependency_checker_flags_a_put_back_beside_an_unknown_placement_from_the_store(
        store, today):
    """`assert_replacement_dependency` reads the ledger itself: a put-back of
    W1 on D recorded after an unknown placement of another proposal on D
    fails it (the ledger is written directly - the app refuses this undo)."""
    fake = LoggingGarmin()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    owner_apply(store, fake, a["id"], today=today)
    _insert_event(store, "p-other", "apply", "schedule", "unknown",
                  {"workout_id": 4243, "day": day.isoformat()})
    _insert_event(store, a["id"], "undo", "schedule", "confirmed",
                  {"workout_id": w1, "day": day.isoformat(), "provider_schedule_id": 777})
    with pytest.raises(AssertionError, match="unknown outcome"):
        assert_replacement_dependency(store, fake, [a["id"]])
