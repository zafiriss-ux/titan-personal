"""Independent contract-adversarial probes for 68dbc17 (R3-01 / R3-02 / Option A).

REVIEWER-AUTHORED, CTO-INTEGRATED. Written by the independent final reviewer,
not the builder, and integrated by the CTO round that fixed findings F-1 to
F-5. The four defect probes (F-1 reused schedule id, F-2 never-approved
foreign removal, F-3 unsettled hold past the TTL, F-4 undo across proposals)
were inverted to assert the SAFE behaviour the review demanded; every control
probe is kept exactly as the reviewer wrote it. Garmin is always the
FakeGarmin double; no network.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import owner_apply, owner_undo
from runspector import plan, write_guard
from runspector.web import server
from test_cancellation_contract import _calls, _Cancel, _claims, _events, _on_day, _place


def _remove(store, today, sid):
    return plan.propose_change(store, [{"schedule_id": sid, "action": "remove"}], today=today)


def _add(store, today, day, minutes=30):
    return plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                        "minutes": minutes}], today=today)


# ── Option A: a never-approved removal elsewhere holds an independent add ──

def test_probe_unapproved_foreign_removal_holds_an_independent_double(store, today):
    """A: 'take W1 off D' - filed, never approved, never applied.
    B: 'add a second session on D' - the athlete wants a double, W1 stays.
    INVERTED (F-2): a removal that was never attempted holds nothing. B's
    approval text promises a plain addition and B places it: two sessions
    on D, nothing held, A untouched."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    b = _add(store, today, day)
    fake.data["calls"] = {}
    pb = plan.read(b["id"], store)
    # No dependency to disclose: A was never attempted.
    assert "depends:" not in pb["preview"]
    assert all("confirmed off" not in x for x in plan.change_lines(pb))
    assert any(x.endswith("- added") for x in plan.change_lines(pb)), plan.change_lines(pb)
    view = server._proposal_view(pb, b["id"])
    assert view["held"] == [] and "depends" not in view["preview"]
    out = owner_apply(store, fake, b["id"], today=today)
    wb = out["items"][0]["workout_id"]
    assert _calls(fake, "upload") == 1 and sorted(_on_day(fake, day)) == sorted([w1, wb]), out
    assert "held_by" not in plan.read(b["id"], store)["items"][0]
    assert not out.get("error") and plan.read(b["id"], store)["status"] == "applied"
    assert plan.read(a["id"], store)["status"] == "open" and _events(store, a["id"]) == []
    assert not any("confirmed off" in w for w in out["warnings"])


# ── Option A hold lapses with the proposal TTL while the ledger is unresolved ──

def test_probe_unsettled_cancellation_stops_holding_after_ttl(store, today, monkeypatch):
    """A: removal-only, applied, provider answered ambiguously ('OK') and
    removed nothing: W1 is still on D, the ledger says unresolved.
    INVERTED (F-3): once A is older than TTL_DAYS the hold is still there -
    it comes from the writer ledger, not the file - and `cleanup()` keeps A's
    file while its cancellation is unsettled. B's same-day add is held,
    nothing uploaded, the day named."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    fake.data.update(mode="keep", answer="OK")
    owner_apply(store, fake, a["id"], today=today)
    assert write_guard.cancellation_unresolved(store, sid1)
    assert _on_day(fake, day) == [w1]
    fake.data.update(mode=None)
    later = plan._now() + timedelta(days=plan.TTL_DAYS + 1)
    monkeypatch.setattr(plan, "_now", lambda: later)
    b = _add(store, today, day)
    assert plan.read(a["id"], store) is not None, "A's file (and its unsettled entry) is kept"
    fake.data["calls"] = {}
    out = owner_apply(store, fake, b["id"], today=today)
    assert write_guard.cancellation_unresolved(store, sid1), "still unresolved in the ledger"
    assert _calls(fake, "upload") == 0 and _calls(fake, "cancel") == 0, out
    assert _on_day(fake, day) == [w1], out
    held = plan.read(b["id"], store)["items"][0]["held_by"]
    assert held == [{"proposal": a["id"], "schedule_id": sid1, "day": day.isoformat(),
                     "state": "unsettled"}], held
    assert out.get("error") and "not complete" in out["error"], out
    assert any(day.isoformat() in w and "operator reconciliation" in w for w in out["warnings"])
    assert plan.read(b["id"], store)["status"] == "open"


# ── undo of a split replacement: not symmetric with apply ──

def test_probe_undo_of_foreign_removal_restores_beside_dependent_addition(store, today):
    """A takes W1 off D (confirmed); B's same-day add was placed after that
    and is now on D. INVERTED (F-4): the undo of A would put W1 back beside
    B's session - the same-day duplicate Option A forbids on the apply side.
    It is refused whole, before any write: nothing restored, nothing taken
    off, A not undone, the refusal says why."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    b = _add(store, today, day)
    owner_apply(store, fake, a["id"], today=today)
    assert _on_day(fake, day) == []
    ob = owner_apply(store, fake, b["id"], today=today)
    wb = ob["items"][0]["workout_id"]
    assert _on_day(fake, day) == [wb]
    fake.data["calls"] = {}
    out = owner_undo(store, fake, a["id"], today=today)
    assert _calls(fake, "restore") == 0 and _calls(fake, "cancel") == 0, out
    assert _on_day(fake, day) == [wb], out
    assert out.get("error", "").startswith("undo refused, nothing was changed"), out
    assert b["id"] in out["error"] and day.isoformat() in out["error"], out
    assert plan.read(a["id"], store)["status"] != "undone"


def test_probe_same_proposal_undo_refuses_put_back_beside_kept_replacement(store, today):
    """Control for the probe above: inside ONE proposal the undo never puts
    W1 back while the replacement would not come off (decisive False)."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [
        {"schedule_id": sid1, "action": "remove"},
        {"action": "add", "day": day.isoformat(), "kind": "easy", "minutes": 30}], today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    wb = out["items"][0]["workout_id"]
    assert _on_day(fake, day) == [wb]
    fake.data.update(mode="keep", answer=False, calls={})
    out = owner_undo(store, fake, p["id"], today=today)
    assert _calls(fake, "restore") == 0 and _on_day(fake, day) == [wb], out
    assert out["status"] != "undone"


# ── R3-01, independent shapes ──

class _AlwaysEqual:
    def __eq__(self, other):
        return True

    def __bool__(self):
        return True

    __hash__ = object.__hash__


@pytest.mark.parametrize("answer", [_AlwaysEqual(), 1.0, True.__class__.__mro__[1](1)],
                         ids=["eq-everything", "float-1", "int-1"])
def test_probe_eq_true_lookalikes_are_ambiguous_in_undo(store, today, answer):
    """An answer that compares equal to True is not `True`. Undo, provider
    actually removed the replacement: not undone, nothing put back, day named,
    the cancellation never sent again."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "change", "kind": "easy",
                                     "minutes": 30}], today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    wb, sb = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    fake.data.update(mode="remove", answer=answer, calls={})
    out = owner_undo(store, fake, p["id"], today=today)
    assert _on_day(fake, day) == [] and _calls(fake, "restore") == 0, out
    assert out["status"] != "undone" and out.get("uncertain_days"), out
    ev = _events(store, p["id"])[-1]
    assert ev["outcome"] == "unknown" and ev["evidence"]["failure"]["nothing_sent"] is False
    assert plan.read(p["id"], store)["items"][0]["schedule_id"] == sb
    assert write_guard.cancellation_unresolved(store, sb)
    fake.data.update(mode=None, calls={})
    out2 = owner_undo(store, fake, p["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _calls(fake, "restore") == 0, out2
    assert plan.read(p["id"], store)["status"] != "undone"
    assert wb not in _on_day(fake, day)


def test_probe_denied_wrapping_ambiguous_is_not_a_no_op():
    from runspector.write_guard import AmbiguousOutcome, Denied
    try:
        try:
            raise AmbiguousOutcome("x")
        except AmbiguousOutcome as inner:
            raise Denied("wrapped") from inner
    except Denied as exc:
        assert plan._created_nothing(exc) is False
    assert not issubclass(AmbiguousOutcome, Denied)


def test_probe_ambiguous_in_apply_keeps_claims_and_blocks_replacement(store, today):
    """Apply, ambiguous answer, provider DID remove W1: no 'removed', the
    replacement is not placed, the replaces claim is released (so a later
    apply may run) but the cancellation is never re-sent and the add still
    waits; the route is not ok."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [
        {"schedule_id": sid1, "action": "remove"},
        {"action": "add", "day": day.isoformat(), "kind": "easy", "minutes": 30}], today=today)
    fake.data.update(mode="remove", answer={"success": True}, calls={})
    out = owner_apply(store, fake, p["id"], today=today)
    assert _on_day(fake, day) == [] and _calls(fake, "upload") == 0, out
    r = plan.read(p["id"], store)["replaces"][0]
    assert r.get("removed") is None and r.get("cancel_unresolved") is True
    assert out.get("error") and "not complete" in out["error"]
    fake.data.update(mode=None, calls={})
    out = owner_apply(store, fake, p["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _calls(fake, "upload") == 0, out
    assert plan.read(p["id"], store)["replaces"][0].get("removed") is None
    assert -1 not in _claims(store, p["id"]) or _claims(store, p["id"])[-1] != "confirmed"


# ── F1 ledger replay vs. a reused schedule id ──

def test_probe_undo_replay_forgets_a_reapplied_session_on_a_reused_schedule_id(store, today):
    """Two sessions placed; undo takes #0 off (confirmed) and #1 is declined,
    so the proposal stays applied with #0 pending. A re-apply schedules #0's
    workout again and Garmin hands out the SAME schedule id. Every reconciled
    read then replayed the old confirmed 'undo' cancellation (matched only on
    schedule id + workout id) and forgot the live entry: a third apply
    scheduled the same workout a second time on the same day. INVERTED (F-1)."""
    fake = _Cancel()
    from conftest import seed_current_evidence
    seed_current_evidence(store, today)
    d0, d1 = today + timedelta(days=2), today + timedelta(days=4)
    p = plan.propose_change(store, [
        {"action": "add", "day": d0.isoformat(), "kind": "easy", "minutes": 30},
        {"action": "add", "day": d1.isoformat(), "kind": "easy", "minutes": 35}], today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    (w0, s0), (w1, s1) = [(it["workout_id"], it["schedule_id"]) for it in out["items"]]
    fake.data.update(answers={s1: False}, calls={})
    out = owner_undo(store, fake, p["id"], today=today)
    assert _on_day(fake, d0) == [] and _on_day(fake, d1) == [w1], out
    assert plan.read(p["id"], store)["status"] == "applied"
    fake.data.update(answers={}, next_schedule_ids=[s0], calls={})
    out = owner_apply(store, fake, p["id"], today=today)
    assert _on_day(fake, d0) == [w0] and _calls(fake, "schedule") == 1, out
    # INVERTED (F-1): the re-apply's scheduling is LATER in the ledger than
    # the old confirmed cancellation, so the reconciled proposal keeps it...
    assert plan.read(p["id"], store)["items"][0]["schedule_id"] == s0
    fake.data["calls"] = {}
    out = owner_apply(store, fake, p["id"], today=today)
    # ...and the next apply schedules nothing: exactly one session on d0.
    assert _calls(fake, "schedule") == 0, out
    assert _on_day(fake, d0) == [w0], (out, fake.data["schedule"])


# ── Option A across proposals with an UNSETTLED removal (mutation G survivor) ──

@pytest.mark.parametrize("mode", ["keep", "remove"])
def test_probe_split_replacement_waits_for_an_unsettled_foreign_removal(store, today, mode):
    """A: removal-only, provider answers ambiguously ({'status': 'unknown'});
    'keep' leaves W1 on D, 'remove' really took it off. B's add on D waits,
    held_by names A with state 'unsettled', nothing uploaded, nothing re-sent,
    the route is not ok and B stays open."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    b = _add(store, today, day)
    fake.data.update(mode=mode, answer={"status": "unknown"}, calls={})
    owner_apply(store, fake, a["id"], today=today)
    assert write_guard.cancellation_unresolved(store, sid1)
    fake.data.update(mode=None, calls={})
    out = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "upload") == 0 and _calls(fake, "cancel") == 0, out
    assert _on_day(fake, day) == ([w1] if mode == "keep" else [])
    held = plan.read(b["id"], store)["items"][0]["held_by"]
    assert held == [{"proposal": a["id"], "schedule_id": sid1, "day": day.isoformat(),
                     "state": "unsettled"}], held
    assert out.get("error") and "not complete" in out["error"], out
    assert plan.read(b["id"], store)["status"] == "open"
