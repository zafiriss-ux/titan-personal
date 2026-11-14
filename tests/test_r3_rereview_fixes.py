"""R3 re-review N-3 and N-4: the builder's own tests (the reviewer's probes
are in `test_r3_rereview_probes.py`; N-1 is in
`test_writer_contract_completeness.py`). Garmin is always the `_Cancel`
double; no network.

- N-3 (CTO decision): a refused or failed removal in another proposal holds
  same-day additions until ITS day has passed, whatever the TTL; `cleanup`
  keeps the file until then and may delete it afterwards.
- N-4: a file `cleanup` keeps past the TTL is listed by `changes_on_calendar`
  with `kept_days`, and the web view carries them.
"""
from __future__ import annotations

from datetime import timedelta

from conftest import owner_apply
from dependency_check import violations
from runspector import paths, plan
from runspector.web import server
from test_cancellation_contract import _Cancel, _place


def _refused_removal(store, today, fake):
    day, w1, sid1 = _place(store, today, fake, 2)
    a = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    fake.data.update(mode="keep", answer=False)
    owner_apply(store, fake, a["id"], today=today)
    fake.data.update(mode=None)
    return day, w1, sid1, a


def test_cleanup_keeps_a_refused_removal_until_its_day_has_passed(store, today, monkeypatch):
    fake = _Cancel()
    day, w1, sid1, a = _refused_removal(store, today, fake)
    later = plan._now() + timedelta(days=plan.TTL_DAYS + 1)
    monkeypatch.setattr(plan, "_now", lambda: later)
    plan.cleanup(store)                 # the placing proposal goes, A stays
    assert plan.read(a["id"]) is not None
    shown = {d["id"]: d for d in plan.changes_on_calendar(store)}
    assert shown[a["id"]]["kept_days"] == [day.isoformat()]
    assert server._proposal_view(shown[a["id"]], a["id"])["kept_days"] == [day.isoformat()]
    # The day has passed: the hold is over and the file may go.
    monkeypatch.setattr(paths, "today", lambda: day + timedelta(days=1))
    assert not plan._held_until_its_day(store, plan.read(a["id"], store))
    assert plan._removals_elsewhere(store, "p-none", {day.isoformat()}) == {}
    assert plan.cleanup(store) == 1 and plan.read(a["id"]) is None


def test_a_removal_never_attempted_is_not_kept_past_the_ttl(store, today, monkeypatch):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    later = plan._now() + timedelta(days=plan.TTL_DAYS + 1)
    monkeypatch.setattr(plan, "_now", lambda: later)
    assert not plan._held_until_its_day(store, plan.read(a["id"], store))
    plan.cleanup(store)
    assert plan.read(a["id"]) is None


def test_an_undone_proposal_holds_nothing_and_is_not_kept(store, today):
    d = {"id": "p-x", "status": "undone", "undone_at": "2026-06-10T08:00:00",
         "replaces": [{"day": "2099-01-01", "rev": 1, "removed": None, "schedule_id": 1}]}
    assert not plan._held_until_its_day(store, d)


def test_the_checker_drops_a_refused_removal_once_its_day_has_passed():
    removal = {"id": "p-a", "change": True, "status": "open", "items": [],
               "replaces": [{"day": "2026-06-12", "workout_id": 901, "schedule_id": 501}]}
    addition = {"id": "p-b", "change": True, "status": "applied",
                "items": [{"day": "2026-06-12", "workout_id": 904}], "replaces": []}
    log = [("cancel", 501, 901, "false", False), ("schedule", 904, "2026-06-12")]
    assert violations(log, [removal, addition], set(), today="2026-06-12")
    assert violations(log, [removal, addition], set(), today="2026-06-13") == []
