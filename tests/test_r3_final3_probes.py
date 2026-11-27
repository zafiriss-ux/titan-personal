"""Final re-review probes for c01981b: reviewer-authored, CTO-integrated.

The defect probe (L-1) is inverted to assert the safe behaviour: a change file
`cleanup` keeps stays in view. The reviewer's scanner blind-spot probe (module
level `garth`, `requests`, a non-literal `getattr`) is kept as evidence outside
the repo: production code has none of these shapes. Garmin is always the
FakeGarmin double; no network.
"""
from __future__ import annotations

from datetime import timedelta

from conftest import owner_apply
from runspector import paths, plan, write_guard
from test_cancellation_contract import _Cancel, _on_day, _place


def test_f3_kept_unsettled_change_with_a_past_placed_item_stays_listed(store, today,
                                                                            monkeypatch):
    """A change: take W1 off D (= today+3) and add a session on D2 (= today+1,
    another day, so it is placed). The removal is ambiguous ('OK'); W1 stays.
    Two days and a TTL later `cleanup` keeps the file (unsettled), but
    `changes_on_calendar` still lists it with the day named, although its
    placed item's day has passed (L-1)."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 3)
    d2 = today + timedelta(days=1)
    p = plan.propose_change(store, [
        {"schedule_id": sid1, "action": "remove"},
        {"action": "add", "day": d2.isoformat(), "kind": "easy", "minutes": 30}], today=today)
    fake.data.update(mode="keep", answer="OK")
    out = owner_apply(store, fake, p["id"], today=today)
    assert len(_on_day(fake, d2)) == 1 and _on_day(fake, day) == [w1], out
    assert write_guard.cancellation_unresolved(store, sid1)
    later = plan._now() + timedelta(days=plan.TTL_DAYS + 1)
    monkeypatch.setattr(plan, "_now", lambda: later)
    monkeypatch.setattr(paths, "today", lambda: today + timedelta(days=2))
    plan.cleanup(store)
    d = plan.read(p["id"], store)
    assert d is not None and plan._unsettled_file(store, d), "kept by cleanup"
    got = {x["id"]: x for x in plan.changes_on_calendar(store)}
    assert p["id"] in got and day.isoformat() in got[p["id"]]["kept_days"], got


def test_f3_kept_unsettled_change_without_items_is_listed(store, today, monkeypatch):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 3)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    fake.data.update(mode="keep", answer="OK")
    owner_apply(store, fake, p["id"], today=today)
    later = plan._now() + timedelta(days=plan.TTL_DAYS + 1)
    monkeypatch.setattr(plan, "_now", lambda: later)
    monkeypatch.setattr(paths, "today", lambda: today + timedelta(days=2))
    plan.cleanup(store)
    got = {x["id"]: x for x in plan.changes_on_calendar(store)}
    assert p["id"] in got and day.isoformat() in got[p["id"]]["kept_days"], got
