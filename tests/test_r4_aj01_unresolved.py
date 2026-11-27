"""R1-01A AJ-01 / Codex T3 - UNRESOLVED (Owner decision 2026-11-21, Option A:
left open, disclosed and bounded). This file is the reachability evidence.

AJ-01: a complete undo (every effect confirmed on Garmin) whose process dies
at the one file save that carries `undone_at` is NOT terminal afterwards
(`test_r4_aj_final_audit::test_aj01_unresolved_...` pins it). Its
precondition is an undo with a CONFIRMED cancellation (an addition's undo)
or a confirmed cancellation plus a confirmed put-back (a change's undo).

The evidence here, by running code:

1. With the pinned adapter (the class `garmin.login` builds), an undo of an
   addition and of a change never reaches a cancellation or a put-back:
   both fail closed before any remote call, and the writer ledger never
   holds an `unschedule` event - so the AJ-01 window is never entered.
2. `garmin.unschedule` and `garmin.restore_schedule` - the only two sites
   that write a cancellation or a put-back - refuse a pinned client before
   the write guard records anything.
3. A guard: the moment the pinned adapter (or the class `login` builds)
   gains a conditional cancellation or a conditional scheduling, the guard
   test fails and says AJ-01 has to be reopened first.

The crash window itself (reached only through a capable test double) is in
`test_r4_aj_sigkill::test_aj01_unresolved_window_...`: no false terminal
state, no reuse of the dead undo's grant, nothing written without a fresh
Owner grant, and no duplicate on the day.
"""
from __future__ import annotations

import importlib.util
from datetime import date, timedelta

import garminconnect
import pytest

from conftest import owner_apply, owner_undo, seed_current_evidence
from runspector import garmin, plan, write_guard
from test_cancellation_contract import _calls, _Cancel, _on_day

REOPEN = ("AJ-01 / T3 is UNRESOLVED and was left open ONLY because the pinned Garmin "
          "adapter cannot cancel or put back conditionally (Owner decision, Option A). "
          "The adapter now offers {name}: reopen AJ-01 (a complete undo killed at its "
          "terminal save is not terminal) and resolve it BEFORE relying on this capability.")

#: The capabilities that make an undo's cancellation or put-back possible -
#: written out, so editing `OPTIONAL_CLIENT_CAPABILITIES` cannot shrink it.
AJ01_ENABLERS = frozenset({"conditional_unschedule_workout", "conditional_schedule_workout"})


class _Pinned(_Cancel):
    """The pinned garminconnect's shape for the write path: it has neither
    conditional call (`garminconnect.Garmin` has neither - see the guard)."""
    conditional_unschedule_workout = None
    conditional_schedule_workout = None


def _ledger(store, op=None):
    with store._conn() as c:
        q = "SELECT operation, outcome FROM writer_events"
        rows = c.execute(q + (" WHERE operation=?" if op else ""), (op,) if op else ()).fetchall()
    return [(r["operation"], r["outcome"]) for r in rows]


def _production_garmin_module():
    """A fresh copy of `runspector.garmin`, untouched by the suite's
    `adapter_class` patch (conftest points it at the test double)."""
    spec = importlib.util.spec_from_file_location("runspector._aj01_prod_garmin", garmin.__file__)
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = "runspector"
    spec.loader.exec_module(mod)
    return mod


# ── 4. the guard ────────────────────────────────────────────────────────────

def test_aj01_unresolved_guard_the_pinned_adapter_has_no_capability_that_reaches_it():
    prod = _production_garmin_module()
    cls = prod.adapter_class()
    assert cls is garminconnect.Garmin, "the production adapter changed: re-check AJ-01 first"
    client = garminconnect.Garmin()          # what `garmin.login` builds (no network here)
    assert set(prod.OPTIONAL_CLIENT_CAPABILITIES) >= AJ01_ENABLERS
    for name in sorted(AJ01_ENABLERS | set(prod.OPTIONAL_CLIENT_CAPABILITIES)):
        assert not hasattr(cls, name), REOPEN.format(name=name)
        assert not hasattr(client, name), REOPEN.format(name=name)
    assert prod.can_cancel_safely() is False, REOPEN.format(name="a conditional cancellation")
    assert prod.can_restore_safely() is False, REOPEN.format(name="a conditional scheduling")


def test_aj01_unresolved_guard_fires_when_the_adapter_gains_a_cancellation(monkeypatch):
    """The guard's own check: give the pinned class the capability and the
    guard fails with the reopen message."""
    monkeypatch.setattr(garminconnect.Garmin, "conditional_unschedule_workout",
                        lambda self, sid, wid: True, raising=False)
    with pytest.raises(AssertionError, match="reopen AJ-01"):
        test_aj01_unresolved_guard_the_pinned_adapter_has_no_capability_that_reaches_it()


# ── 2. the only two write sites refuse a pinned client before any record ─────

def test_aj01_unresolved_the_write_sites_refuse_a_pinned_client_before_any_record(store):
    class Real(garminconnect.Garmin):
        def __getattribute__(self, name):
            if name in {"get_scheduled_workouts", "get_workout_by_id", "unschedule_workout",
                        "schedule_workout"}:
                raise AssertionError(f"touched the calendar: {name}")
            return super().__getattribute__(name)

    client = Real.__new__(Real)
    before = _ledger(store)
    with pytest.raises(write_guard.Denied, match="no conditional cancellation"):
        garmin.unschedule(client, 777)
    with pytest.raises(write_guard.Denied):
        garmin.restore_schedule(client, 888, date(2026, 6, 12), "0" * 64)
    assert _ledger(store) == before


# ── 1. the undo never reaches the window with the pinned adapter ─────────────

@pytest.mark.parametrize("kind", ["addition", "change_filed_now", "change_applied_earlier"])
def test_aj01_unresolved_pinned_adapter_an_undo_never_confirms_a_cancellation(
        store, today, monkeypatch, kind):
    """The AJ-01 precondition - an undo whose cancellation (and, for a change,
    put-back) Garmin confirmed - run against the pinned adapter:

    - addition: its undo is refused before any remote call;
    - change_filed_now: a change is refused when it is filed (it needs a
      cancellation), so there is nothing to apply or undo;
    - change_applied_earlier: a change applied while a capable adapter was
      configured (history), undone with the pinned adapter: refused before
      any remote call - no cancellation, no put-back.

    The ledger never gains an `unschedule` event from the undo, nothing is
    ever `undone`, and the calendar is untouched."""
    import garminconnect as gc
    seed_current_evidence(store, today)
    day = today + timedelta(days=3)
    a = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    target, fake = a["id"], _Pinned()
    if kind == "change_applied_earlier":
        fake = _Cancel()                  # history: a capable adapter applied the change
    out = owner_apply(store, fake, a["id"], today=today)
    assert out["status"] == "applied" and out["items"][0]["schedule_id"], out
    if kind == "change_filed_now":
        monkeypatch.setattr(garmin, "adapter_class", lambda: gc.Garmin)
        with pytest.raises(ValueError, match="no safe way to take a calendar entry off"):
            plan.propose_change(store, [{"schedule_id": out["items"][0]["schedule_id"],
                                         "action": "change", "kind": "easy", "minutes": 30}],
                                today=today)
    if kind == "change_applied_earlier":
        q = plan.propose_change(store, [{"schedule_id": out["items"][0]["schedule_id"],
                                         "action": "change", "kind": "easy", "minutes": 30}],
                                today=today)
        qa = owner_apply(store, fake, q["id"], today=today)
        assert qa["status"] == "applied" and not qa.get("error"), qa
        target = q["id"]
        fake = _Pinned(**fake.data)       # the pinned adapter from here on
    monkeypatch.setattr(garmin, "adapter_class", lambda: gc.Garmin)
    assert not garmin.can_cancel_safely() and not garmin.can_restore_safely()
    placed = _on_day(fake, day)
    assert len(placed) == 1
    cancels_before = _ledger(store, "unschedule")
    fake.data["calls"] = {}
    u = owner_undo(store, fake, target, today=today)
    assert (_calls(fake, "cancel"), _calls(fake, "restore"), _calls(fake, "schedule")) == (0, 0, 0), u
    assert _on_day(fake, day) == placed, u
    after = plan.read(target, store)
    assert after.get("status") != "undone" and not after.get("undone_at"), u
    assert _ledger(store, "unschedule") == cancels_before, _ledger(store)
    if kind != "change_applied_earlier":
        assert cancels_before == [], cancels_before
    assert "no safe way to take a calendar entry off" in str(u.get("error")), u
    # R1-01A R4-T3-notice: with the pinned adapter nothing changes - there is
    # no undo-side cancellation, so no notice.
    assert "interrupted_undo" not in after and plan.interrupted_undo(store, after) == []
