"""The replacement dependency (`tests/dependency_check.py`) checked across
apply and undo, partial failures and recovery - and the checker's own
negative self-tests. Garmin is always a double; nothing touches a network.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import owner_apply, owner_undo, seed_current_evidence
from dependency_check import (
    LoggingGarmin,
    assert_replacement_dependency,
    filed,
    violations,
)
from runspector import plan
from runspector.store import Store
from test_cancellation_contract import _calls, _Crash, _events, _on_day


def _placed(store, today, fake, offset=2, minutes=40):
    if store.get_day(today) is None:
        seed_current_evidence(store, today)
    day = today + timedelta(days=offset)
    p = filed(fake, plan.propose(store, "easy", duration_min=minutes, day=day, today=today))
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied", out
    return p["id"], day, out["items"][0]["workout_id"], out["items"][0]["schedule_id"]


def _change(store, today, fake, edits):
    return filed(fake, plan.propose_change(store, edits, today=today))["id"]


def _check(store, fake, *pids):
    assert_replacement_dependency(store, fake, pids)


# ── apply ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("first", ["refused", "raised-before-send"])
def test_apply_refused_then_confirmed(store, today, first):
    fake = LoggingGarmin()
    p0, day, w1, s1 = _placed(store, today, fake)
    pid = _change(store, today, fake, [{"schedule_id": s1, "action": "remove"},
                                       {"action": "add", "day": day.isoformat(), "kind": "easy",
                                        "minutes": 30}])
    fake.data.update(mode="keep", answer=False) if first == "refused" else \
        fake.data.update(mode="refuse_conn")
    owner_apply(store, fake, pid, today=today)
    _check(store, fake, p0, pid)
    assert _on_day(fake, day) == [w1]
    fake.data["mode"] = None
    out = owner_apply(store, fake, pid, today=today)
    assert _on_day(fake, day) == [out["items"][0]["workout_id"]]
    assert [e[0] for e in fake.log][-2:] == ["cancel", "schedule"]
    _check(store, fake, p0, pid)


@pytest.mark.parametrize("removes", [False, True])
def test_apply_ambiguous_never_places_and_never_resends(store, today, removes):
    fake = LoggingGarmin()
    p0, day, w1, s1 = _placed(store, today, fake)
    pid = _change(store, today, fake, [{"schedule_id": s1, "action": "change", "minutes": 30,
                                        "kind": "easy"}])
    fake.data.update(mode="remove" if removes else "keep", answer={"status": "unknown"})
    owner_apply(store, fake, pid, today=today)
    fake.data["mode"] = None
    owner_apply(store, fake, pid, today=today)
    _check(store, fake, p0, pid)
    assert [e[0] for e in fake.log].count("cancel") == 1
    assert not any(e[0] == "schedule" and e[1] != w1 for e in fake.log)
    _check(store, fake, p0, pid)


def test_apply_crash_then_restart_never_places(store, today):
    fake = LoggingGarmin()
    p0, day, w1, s1 = _placed(store, today, fake)
    pid = _change(store, today, fake, [{"schedule_id": s1, "action": "remove"},
                                       {"action": "add", "day": day.isoformat(), "kind": "easy",
                                        "minutes": 30}])
    fake.data.update(mode="crash_remove")
    with pytest.raises(_Crash):
        owner_apply(store, fake, pid, today=today)
    fresh = Store(store.path)
    fresh.reap_stale_claims(minutes=-1)
    fake.data["mode"] = None
    owner_apply(fresh, fake, pid, today=today)
    _check(fresh, fake, p0, pid)
    assert _on_day(fake, day) == [] and fake.log[-1][0] == "cancel"
    _check(fresh, fake, p0, pid)


def test_apply_crash_after_a_confirmed_removal_recovers_then_places(store, today, monkeypatch):
    fake = LoggingGarmin()
    p0, day, w1, s1 = _placed(store, today, fake)
    pid = _change(store, today, fake, [{"schedule_id": s1, "action": "remove"},
                                       {"action": "add", "day": day.isoformat(), "kind": "easy",
                                        "minutes": 30}])
    real = plan._after_removal

    def die(*a, **k):
        raise _Crash()
    monkeypatch.setattr(plan, "_after_removal", die)
    with pytest.raises(_Crash):
        owner_apply(store, fake, pid, today=today)
    monkeypatch.setattr(plan, "_after_removal", real)
    fresh = Store(store.path)
    fresh.reap_stale_claims(minutes=-1)
    out = owner_apply(fresh, fake, pid, today=today)
    assert _on_day(fake, day) == [out["items"][0]["workout_id"]]
    assert [e[0] for e in fake.log].count("cancel") == 1, "replayed from the ledger, not re-sent"
    _check(fresh, fake, p0, pid)


def test_apply_partial_one_day_confirmed_one_refused(store, today):
    fake = LoggingGarmin()
    pa, da, wa, sa = _placed(store, today, fake, 2)
    pb, db, wb, sb = _placed(store, today, fake, 4)
    pid = _change(store, today, fake, [
        {"schedule_id": sa, "action": "change", "minutes": 30, "kind": "easy"},
        {"schedule_id": sb, "action": "change", "minutes": 25, "kind": "easy"}])
    fake.data["answers"] = {sa: True, sb: False}
    owner_apply(store, fake, pid, today=today)
    _check(store, fake, pa, pb, pid)
    assert len(_on_day(fake, da)) == 1 and wa not in _on_day(fake, da)
    assert _on_day(fake, db) == [wb]
    _check(store, fake, pa, pb, pid)


@pytest.mark.parametrize("order", ["removal-first", "addition-first"])
def test_a_split_replacement_across_proposals(store, today, order):
    fake = LoggingGarmin()
    p0, day, w1, s1 = _placed(store, today, fake)
    a = _change(store, today, fake, [{"schedule_id": s1, "action": "remove"}])
    b = _change(store, today, fake, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                      "minutes": 30}])
    if order == "addition-first":
        # R3 final review F-2: A was never attempted, so B is independent and
        # goes on beside W1; A applied afterwards takes W1 off.
        out = owner_apply(store, fake, b, today=today)
        wb = out["items"][0]["workout_id"]
        _check(store, fake, p0, a, b)
        assert sorted(_on_day(fake, day)) == sorted([w1, wb])
        owner_apply(store, fake, a, today=today)
        assert _on_day(fake, day) == [wb]
        _check(store, fake, p0, a, b)
        return
    fake.data.update(mode="keep", answer=False)
    owner_apply(store, fake, a, today=today)
    owner_apply(store, fake, b, today=today)
    _check(store, fake, p0, a, b)
    assert _on_day(fake, day) == [w1]
    fake.data["mode"] = None
    owner_apply(store, fake, a, today=today)
    owner_apply(store, fake, b, today=today)
    assert len(_on_day(fake, day)) == 1 and w1 not in _on_day(fake, day)
    _check(store, fake, p0, a, b)


def test_an_independent_second_session_passes(store, today):
    fake = LoggingGarmin()
    p0, day, w1, s1 = _placed(store, today, fake)
    pid = _change(store, today, fake, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                        "minutes": 20}])
    owner_apply(store, fake, pid, today=today)
    assert len(_on_day(fake, day)) == 2
    _check(store, fake, p0, pid)


# ── undo ────────────────────────────────────────────────────────────────────

def _applied_change(store, today, fake):
    p0, day, w1, s1 = _placed(store, today, fake)
    pid = _change(store, today, fake, [{"schedule_id": s1, "action": "change", "minutes": 30,
                                        "kind": "easy"}])
    out = owner_apply(store, fake, pid, today=today)
    return p0, pid, day, w1, out["items"][0]["workout_id"]


@pytest.mark.parametrize("answer", [False, {"status": "unknown"}, None, 1])
def test_undo_never_puts_back_beside_a_replacement_not_confirmed_off(store, today, answer):
    fake = LoggingGarmin()
    p0, pid, day, w1, new = _applied_change(store, today, fake)
    fake.data.update(mode="keep", answer=answer)
    owner_undo(store, fake, pid, today=today)
    _check(store, fake, p0, pid)
    assert _on_day(fake, day) == [new] and not any(e[0] == "restore" for e in fake.log)
    fake.data["mode"] = None
    out = owner_undo(store, fake, pid, today=today)
    if answer is False:      # a refusal proved nothing changed: retried, then put back
        assert out["status"] == "undone" and _on_day(fake, day) == [w1]
        assert [e[0] for e in fake.log][-2:] == ["cancel", "restore"]
    else:                    # unsettled: never re-sent, never put back
        assert not any(e[0] == "restore" for e in fake.log) and _on_day(fake, day) == [new]
    _check(store, fake, p0, pid)


def test_undo_crash_after_a_confirmed_cancellation_recovers_then_puts_back(store, today,
                                                                         monkeypatch):
    fake = LoggingGarmin()
    p0, pid, day, w1, new = _applied_change(store, today, fake)
    real = Store.record_workout

    def die(self, wid, **kw):
        if kw.get("schedule_id", 1) is None and int(wid) == int(new):
            raise _Crash()
        return real(self, wid, **kw)
    monkeypatch.setattr(Store, "record_workout", die)
    with pytest.raises(_Crash):
        owner_undo(store, fake, pid, today=today)
    monkeypatch.setattr(Store, "record_workout", real)
    fresh = Store(store.path)
    out = owner_undo(fresh, fake, pid, today=today)
    assert out["status"] == "undone" and _on_day(fake, day) == [w1]
    _check(fresh, fake, p0, pid)


def test_undo_partial_puts_nothing_back(store, today):
    fake = LoggingGarmin()
    pa, da, wa, sa = _placed(store, today, fake, 2)
    pb, db, wb, sb = _placed(store, today, fake, 4)
    pid = _change(store, today, fake, [
        {"schedule_id": sa, "action": "change", "minutes": 30, "kind": "easy"},
        {"schedule_id": sb, "action": "change", "minutes": 25, "kind": "easy"}])
    out = owner_apply(store, fake, pid, today=today)
    news = {it["day"]: it["schedule_id"] for it in out["items"]}
    fake.data["answers"] = {news[da.isoformat()]: True, news[db.isoformat()]: {"status": "?"}}
    undo = owner_undo(store, fake, pid, today=today)
    _check(store, fake, pa, pb, pid)
    assert undo.get("status") != "undone" and not any(e[0] == "restore" for e in fake.log)
    assert _on_day(fake, da) == [] and wb not in _on_day(fake, db)
    assert any(e["outcome"] == "unknown" for e in _events(store, pid))
    _check(store, fake, pa, pb, pid)


# ── the checker's own negative self-tests ───────────────────────────────────

_D = "2026-06-12"


def _swap_state(change=True, **r_extra):
    return [{"id": "p-a", "change": change, "status": "applied",
             "items": [{"day": _D, "workout_id": 902}],
             "replaces": [{"day": _D, "workout_id": 901, "schedule_id": 501, **r_extra}]}]


@pytest.mark.parametrize("log,confirmed", [
    ([("cancel", 501, 901, "false", False), ("schedule", 902, _D)], set()),
    ([("cancel", 501, 901, "other", True), ("schedule", 902, _D)], set()),
    ([("cancel", 501, 901, "raise", True), ("schedule", 902, _D)], set()),
    ([("schedule", 902, _D), ("cancel", 501, 901, "true", True)], {901}),
    ([("cancel", 501, 901, "true", True), ("schedule", 902, _D)], set()),   # ledger never confirmed
], ids=["refused", "ambiguous-but-gone", "raised", "scheduled-first", "unconfirmed-ledger"])
def test_the_checker_flags_a_violation(log, confirmed):
    assert violations(log, _swap_state(), confirmed)


def test_the_checker_passes_a_confirmed_replacement_and_an_authorized_one():
    ok = [("cancel", 501, 901, "true", True), ("schedule", 902, _D)]
    assert violations(ok, _swap_state(), {901}) == []
    bad = [("cancel", 501, 901, "false", False), ("schedule", 902, _D)]
    assert violations(bad, _swap_state(), set(), authorized=frozenset({902})) == []


def test_the_checker_tells_an_independent_second_session_from_a_duplicate():
    state = [{"id": "p-x", "change": True, "status": "applied",
              "items": [{"day": _D, "workout_id": 903}], "replaces": []}]
    assert violations([("schedule", 903, _D)], state, set()) == []


def test_the_checker_flags_a_split_replacement_and_a_premature_put_back():
    removal = {"id": "p-a", "change": True, "status": "applied", "items": [],
               "replaces": [{"day": _D, "workout_id": 901, "schedule_id": 501}]}
    addition = {"id": "p-b", "change": True, "status": "open",
                "items": [{"day": _D, "workout_id": 904}], "replaces": []}
    log = [("file", "p-a"), ("file", "p-b"), ("cancel", 501, 901, "false", False),
           ("schedule", 904, _D)]
    assert violations(log, [removal, addition], set())
    # Filed only AFTER the addition went up: not its prerequisite.
    later = [("file", "p-b"), ("schedule", 904, _D), ("file", "p-a")]
    assert violations(later, [removal, addition], set()) == []
    put_back = [("schedule", 902, _D), ("cancel", 502, 902, "other", True), ("restore", 901, _D)]
    assert violations(put_back, _swap_state(), set())


def test_the_checker_ignores_a_removal_never_attempted():
    """R3 final review F-2: a removal filed elsewhere but never tried is not a
    prerequisite of a same-day addition."""
    removal = {"id": "p-a", "change": True, "status": "open", "items": [],
               "replaces": [{"day": _D, "workout_id": 901, "schedule_id": 501}]}
    addition = {"id": "p-b", "change": True, "status": "applied",
                "items": [{"day": _D, "workout_id": 904}], "replaces": []}
    log = [("file", "p-a"), ("file", "p-b"), ("schedule", 904, _D)]
    assert violations(log, [removal, addition], set()) == []


def test_the_checker_flags_a_put_back_beside_a_later_session_of_another_proposal():
    """R3 final review F-4: undo across proposals."""
    removal = {"id": "p-a", "change": True, "status": "applied", "items": [],
               "replaces": [{"day": _D, "workout_id": 901, "schedule_id": 501}]}
    addition = {"id": "p-b", "change": True, "status": "applied",
                "items": [{"day": _D, "workout_id": 904}], "replaces": []}
    after = [("cancel", 501, 901, "true", True), ("schedule", 904, _D), ("restore", 901, _D)]
    assert violations(after, [removal, addition], {901})
    # Placed BEFORE the removal: not what took its place - no violation.
    before = [("schedule", 904, _D), ("cancel", 501, 901, "true", True), ("restore", 901, _D)]
    assert violations(before, [removal, addition], {901}) == []
    # Confirmed off again before the put-back: no violation.
    gone = after[:2] + [("cancel", 505, 904, "true", True), ("restore", 901, _D)]
    assert violations(gone, [removal, addition], {901, 904}) == []
    # Another day: no violation.
    other = [("cancel", 501, 901, "true", True), ("schedule", 904, "2026-06-13"),
             ("restore", 901, _D)]
    assert violations(other, [removal, addition], {901}) == []


def test_undo_across_proposals_never_puts_back_beside_a_later_addition(store, today):
    fake = LoggingGarmin()
    p0, day, w1, s1 = _placed(store, today, fake)
    a = _change(store, today, fake, [{"schedule_id": s1, "action": "remove"}])
    b = _change(store, today, fake, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                      "minutes": 30}])
    owner_apply(store, fake, a, today=today)
    wb = owner_apply(store, fake, b, today=today)["items"][0]["workout_id"]
    out = owner_undo(store, fake, a, today=today)
    _check(store, fake, p0, a, b)
    assert out["error"].startswith("undo refused, nothing was changed") and \
        _on_day(fake, day) == [wb], out
    # Once B is undone, A's undo puts W1 back - and the checker agrees.
    owner_undo(store, fake, b, today=today)
    assert _on_day(fake, day) == []
    out = owner_undo(store, fake, a, today=today)
    assert _on_day(fake, day) == [w1] and out["status"] == "undone", out
    _check(store, fake, p0, a, b)


def test_the_double_logs_what_reached_it(store, today):
    fake = LoggingGarmin()
    p0, day, w1, s1 = _placed(store, today, fake)
    assert ("schedule", w1, day.isoformat()) in fake.log and _calls(fake, "schedule") == 1
