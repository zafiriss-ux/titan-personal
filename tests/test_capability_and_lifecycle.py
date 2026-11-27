"""R1-01A D2 and D4.

D2: when the configured Garmin adapter has no safe (atomic, conditional)
cancellation, a proposal whose execution needs an entry taken off - a removal,
a swap, a move - is refused when it is filed, before any approval is asked for.
Additive proposals are unaffected. The capability comes from the adapter class
(`garmin.can_cancel_safely`), never from a call to Garmin.

D4: a confirmed, complete undo closes the proposal ("undone"). A partial,
failed, refused or uncertain undo does not. A closed proposal is never applied
or undone again, and the card offers no button for it.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import FakeGarmin, owner_apply, owner_click, owner_undo
from runspector import garmin, paths, plan
from runspector.web import server
from test_week_changes import _app, _the_return_week


def _no_proposal_filed():
    return not list(paths.proposals_dir().glob("p-*.json"))


# ── D2: refused when filed ──────────────────────────────────────────────────

def test_the_pinned_garmin_client_has_no_safe_cancellation(real_adapter):
    assert garmin.can_cancel_safely() is False
    assert garmin.can_cancel_safely(FakeGarmin) is True


@pytest.mark.parametrize("edit", [
    {"schedule_id": 12, "action": "remove"},
    {"schedule_id": 16, "action": "move", "day": "+3"},
    {"schedule_id": 12, "action": "change", "kind": "threshold", "minutes": 45},
])
def test_a_change_that_takes_an_entry_off_is_refused_when_filed(store, today, real_adapter, edit):
    monday = _the_return_week(store, today)          # entries the app itself placed
    before = list(paths.proposals_dir().glob("p-*.json"))
    edit = dict(edit)
    if edit.get("day") == "+3":
        edit["day"] = (monday + timedelta(days=3)).isoformat()
    with pytest.raises(ValueError, match="no safe way to take a calendar entry off") as err:
        plan.propose_change(store, [edit], today=today)
    assert "Garmin Connect yourself" in str(err.value)
    assert list(paths.proposals_dir().glob("p-*.json")) == before, "nothing filed"


def test_a_swap_is_refused_whole_never_filed_as_an_extra_session(store, today, real_adapter):
    monday = _the_return_week(store, today)
    before = list(paths.proposals_dir().glob("p-*.json"))
    with pytest.raises(ValueError, match="no safe way to take a calendar entry off"):
        plan.propose(store, "easy", duration_min=30, day=monday + timedelta(days=1),
                     replaces=[12], today=today)
    assert list(paths.proposals_dir().glob("p-*.json")) == before


def test_an_additive_session_is_still_filed(store, today, real_adapter):
    _the_return_week(store, today)
    p = plan.propose(store, "easy", duration_min=30, day=today + timedelta(days=2), today=today)
    assert p["status"] == "open" and not p.get("replaces")


def test_an_open_swap_filed_earlier_is_not_shown_as_executable(store, today, monkeypatch):
    """A proposal filed while a capable adapter was configured (or before this
    check existed) is shown with the reason and no apply button."""
    monday = _the_return_week(store, today)
    p = plan.propose_change(store, [{"schedule_id": 12, "action": "remove"}], today=today)
    import garminconnect
    monkeypatch.setattr(garmin, "adapter_class", lambda: garminconnect.Garmin)
    view = server._proposal_view(plan.read(p["id"], store))
    assert "no safe way to take a calendar entry off" in view.get("unsupported", ""), view
    # ...and the apply, if pressed anyway, is refused before anything is written.
    fake = type("RealShape", (FakeGarmin,), {"conditional_unschedule_workout": None})(
        schedule={12: {"workoutId": 4012, "date": (monday + timedelta(days=1)).isoformat()}})
    owner_apply(store, fake, p["id"], today=today)
    assert 12 in fake.data["schedule"]


# ── D4: the lifecycle of an undo ─────────────────────────────────────────────

def _applied_move(store, today, monkeypatch):
    monday = _the_return_week(store, today)
    fri, sat = monday + timedelta(days=4), monday + timedelta(days=5)
    p = plan.propose_change(store, [{"schedule_id": 16, "action": "move", "day": fri.isoformat()}],
                            today=today)
    fake = FakeGarmin(schedule={16: {"workoutId": 4016, "date": sat.isoformat()}})
    out = owner_apply(store, fake, p["id"], today=today)
    assert out.get("status") == "applied", out
    return p["id"], fake


def test_a_confirmed_undo_closes_the_proposal(store, today, monkeypatch):
    pid, fake = _applied_move(store, today, monkeypatch)
    out = owner_undo(store, fake, pid, today=today)
    assert out["status"] == "undone" and out.get("undone_at"), out
    after = plan.read(pid, store)
    assert after["status"] == "undone" and after["undone_at"] == out["undone_at"]
    assert pid not in [p["id"] for p in plan.open_proposals(store)]
    assert pid not in [p["id"] for p in plan.changes_on_calendar(store)]
    assert "closed" in plan.describe_undo(out)


def test_a_closed_proposal_is_never_applied_or_undone_again(store, today, monkeypatch):
    pid, fake = _applied_move(store, today, monkeypatch)
    owner_undo(store, fake, pid, today=today)
    schedule = dict(fake.data["schedule"])
    out = owner_apply(store, fake, pid, today=today)
    assert out.get("status") == "blocked" and "undone and is closed" in out["error"], out
    out = owner_undo(store, fake, pid, today=today)
    assert out.get("status") == "blocked" and "undone and is closed" in out["error"], out
    assert fake.data["schedule"] == schedule, "nothing written"


def test_a_failed_undo_is_not_called_undone(store, today, monkeypatch):
    pid, fake = _applied_move(store, today, monkeypatch)

    class Refuses(FakeGarmin):
        def unschedule_workout(self, sid):
            raise ConnectionRefusedError("garmin refused")

    down = Refuses(schedule=dict(fake.data["schedule"]))
    down.data["library"] = fake.data.get("library", {})
    out = owner_undo(store, down, pid, today=today)
    assert out.get("status") != "undone" and not out.get("undone_at"), out
    assert plan.read(pid, store)["status"] == "applied"


def test_an_uncertain_undo_is_not_called_undone(store, today, monkeypatch):
    pid, fake = _applied_move(store, today, monkeypatch)

    class LostAnswer(FakeGarmin):
        def schedule_workout(self, wid, d):        # the put-back of Saturday
            raise TimeoutError("read timed out")

    unclear = LostAnswer(schedule=dict(fake.data["schedule"]))
    unclear.data["library"] = fake.data.get("library", {})
    out = owner_undo(store, unclear, pid, today=today)
    assert out.get("status") != "undone" and not out.get("undone_at"), out
    assert plan.read(pid, store)["status"] != "undone"


def test_undo_is_refused_up_front_where_the_adapter_cannot_cancel(store, today, monkeypatch):
    pid, fake = _applied_move(store, today, monkeypatch)
    real_shape = type("RealShape", (FakeGarmin,), {"conditional_unschedule_workout": None})(
        schedule=dict(fake.data["schedule"]))
    before = dict(real_shape.data["schedule"])
    out = owner_undo(store, real_shape, pid, today=today)
    assert "no safe way to take a calendar entry off" in str(out.get("error")), out
    assert real_shape.data["schedule"] == before and plan.read(pid, store)["status"] == "applied"


def test_the_card_shows_a_closed_proposal_without_buttons_and_no_undo_it_cannot_do(
        store, today, monkeypatch):
    pid, fake = _applied_move(store, today, monkeypatch)
    applied_view = server._proposal_view(plan.read(pid, store))
    assert applied_view["can_undo"] is True
    import garminconnect
    monkeypatch.setattr(garmin, "adapter_class", lambda: garminconnect.Garmin)
    assert server._proposal_view(plan.read(pid, store))["can_undo"] is False, \
        "no undo advertised on a connection that cannot cancel safely"
    monkeypatch.setattr(garmin, "adapter_class", lambda: FakeGarmin)
    owner_undo(store, fake, pid, today=today)
    view = server._proposal_view(plan.read(pid, store))
    assert view["status"] == "undone" and view["undone_at"]


def test_the_web_buttons_refuse_a_closed_proposal(store, today, monkeypatch):
    pid, fake = _applied_move(store, today, monkeypatch)
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: fake)
    app = _app(store)
    out, code = owner_click(app, "undo", {"proposal_id": pid})
    assert code == 200 and plan.read(pid, store)["status"] == "undone", out
    out, code = owner_click(app, "apply", {"proposal_id": pid})
    assert code == 409 and "undone and is closed" in out["error"], out
