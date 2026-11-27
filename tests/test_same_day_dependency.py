"""R3-02, Owner decision (Option A): a same-day addition depends on the removal.

A removal and an addition on the same calendar day are a dependent
replacement, also without a `for_item` link and also when they are split over
two proposals. The addition goes on Garmin only after the removal is
CONFIRMED (the conditional cancellation answered exactly True); refused,
failed, ambiguous, unsettled or not yet tried, it waits - and the proposal
says so before the approval. Two sessions on one day without a pending
removal stay allowed. Every test checks the calendar double, the writer
events, the claims, the proposal status and what the athlete is told.
Garmin is always a double; nothing touches a network.
"""
from __future__ import annotations

import threading
from datetime import timedelta

import pytest

from conftest import owner_apply, owner_token, seed_current_evidence
from runspector import paths, plan, write_guard
from runspector.store import Store
from runspector.web import server
from test_cancellation_contract import _calls, _Cancel, _claims, _Crash, _events, _on_day, _place


def _remove_and_add(store, today, fake, *, offset=2, minutes=30):
    """W1 on day D, then ONE change: take W1 out, add a session on D (no
    `for_item` link between them)."""
    day, w1, sid1 = _place(store, today, fake, offset)
    p = plan.propose_change(store, [
        {"schedule_id": sid1, "action": "remove"},
        {"action": "add", "day": day.isoformat(), "kind": "easy", "minutes": minutes}],
        today=today)
    fake.data["calls"] = {}
    return day, w1, sid1, p["id"]


def _view(store, pid):
    return server._proposal_view(plan.read(pid, store), pid)


def _held(store, pid):
    return [it.get("held_by") for it in plan.read(pid, store)["items"]]


# ── disclosure before the approval ──────────────────────────────────────────

def test_the_proposal_discloses_the_dependency_before_the_approval(store, today):
    fake = _Cancel()
    day, w1, sid1, pid = _remove_and_add(store, today, fake)
    p = plan.read(pid, store)
    assert "  depends: " in p["preview"] and "is confirmed off" in p["preview"], p["preview"]
    assert "not put on" in p["preview"]
    lines = plan.change_lines(p)
    assert any("added once" in x and "confirmed off (otherwise not added)" in x for x in lines), lines
    view = _view(store, pid)
    assert "  depends: " in view["preview"] and any("added once" in x for x in view["lines"])
    # The disclosure is presentation: the approved digest is of the executable
    # content, which already carries the day of each removal.
    assert p["authority"]["digest"] == write_guard._hash(write_guard.intent(p))
    assert not any("regardless" in x for x in lines + [p["preview"]])


def test_a_plain_addition_carries_no_dependency_text(store, today):
    seed_current_evidence(store, today)
    p = plan.propose(store, "easy", duration_min=30, day=today + timedelta(days=3), today=today)
    assert "depends:" not in p["preview"]


# ── same proposal ───────────────────────────────────────────────────────────

def test_confirmed_removal_then_the_dependent_addition(store, today):
    fake = _Cancel()
    day, w1, sid1, pid = _remove_and_add(store, today, fake)
    out = owner_apply(store, fake, pid, today=today)
    new = out["items"][0]["workout_id"]
    assert out["status"] == "applied" and not out.get("error"), out
    assert _on_day(fake, day) == [new] and _calls(fake, "upload") == 1
    assert [e["outcome"] for e in _events(store, pid)] == ["confirmed"]
    assert out["replaces"][0]["removed"] is True and not out["items"][0].get("held_by")
    assert _claims(store, pid)[0] == "done" and _view(store, pid)["held"] == []


def test_refusal_keeps_the_old_session_and_holds_the_addition(store, today):
    fake = _Cancel()
    day, w1, sid1, pid = _remove_and_add(store, today, fake)
    fake.data.update(mode="keep", answer=False)
    out = owner_apply(store, fake, pid, today=today)
    assert _on_day(fake, day) == [w1], "the old session stays - alone"
    assert _calls(fake, "upload") == 0 and _calls(fake, "schedule") == 0
    ev = _events(store, pid)
    assert [e["outcome"] for e in ev] == ["unknown"] and ev[0]["evidence"]["failure"]["nothing_sent"]
    p = plan.read(pid, store)
    assert p["status"] == "open" and p["replaces"][0]["removed"] is None and plan.retry_of(p) == 1
    assert not p["items"][0].get("workout_id") and 0 not in _claims(store, pid)
    assert p["items"][0]["held_by"] == [{"proposal": pid, "schedule_id": sid1,
                                         "day": day.isoformat(), "state": "not confirmed off"}]
    # R3 final review F-7: the view also carries the session's name and the
    # removal's title and day, for the card's plain line.
    assert _view(store, pid)["held"] == [{"day": day.isoformat(), "name": "Easy run 30 min", "by": [
        {"proposal": pid, "schedule_id": sid1, "state": "not confirmed off",
         "title": "Easy run 40 min", "day": day.isoformat()}]}]
    text = " ".join(out["warnings"])
    assert "is not put on Garmin" in text and "only once that is confirmed off" in text, text
    assert "could not remove" in text and "both are on the calendar" not in text
    # Retried with a yes: off first, then the addition - and the hold is gone.
    fake.data["mode"] = None
    out = owner_apply(store, fake, pid, today=today)
    assert _on_day(fake, day) == [out["items"][0]["workout_id"]] and _calls(fake, "cancel") == 2
    assert not plan.read(pid, store)["items"][0].get("held_by")


@pytest.mark.parametrize("removes", [False, True], ids=["old-still-there", "provider-removed"])
def test_ambiguous_cancellation_holds_the_addition_and_is_never_inferred(store, today, removes):
    fake = _Cancel()
    day, w1, sid1, pid = _remove_and_add(store, today, fake)
    fake.data.update(mode="remove" if removes else "keep", answer={"status": "unknown"})
    out = owner_apply(store, fake, pid, today=today)
    assert _on_day(fake, day) == ([] if removes else [w1]) and _calls(fake, "upload") == 0
    assert "not complete" in out["error"] and out["uncertain_days"] == [day.isoformat()], out
    held = plan.read(pid, store)["items"][0]["held_by"]
    assert held and held[0]["state"] == "unsettled", held
    # Applied again: a complete fresh read (entry gone or not) is no proof -
    # no re-send, no inference, still held, still unknown.
    fake.data.update(mode=None)
    out = owner_apply(store, fake, pid, today=today)
    assert _calls(fake, "cancel") == 1 and _calls(fake, "upload") == 0, out
    assert [e["outcome"] for e in _events(store, pid)] == ["unknown"]
    p = plan.read(pid, store)
    assert p["replaces"][0]["removed"] is None and p["items"][0]["held_by"][0]["state"] == "unsettled"
    assert _on_day(fake, day) == ([] if removes else [w1])


def test_every_same_day_removal_must_be_confirmed_no_pairing(store, today):
    fake = _Cancel()
    day, wa, sa = _place(store, today, fake, 3, minutes=40)
    _, wb, sb = _place(store, today, fake, 3, minutes=35)
    p = plan.propose_change(store, [
        {"schedule_id": sa, "action": "remove"}, {"schedule_id": sb, "action": "remove"},
        {"action": "add", "day": day.isoformat(), "kind": "easy", "minutes": 30},
        {"action": "add", "day": day.isoformat(), "kind": "easy", "minutes": 25}], today=today)
    pid = p["id"]
    fake.data["calls"] = {}
    fake.data["answers"] = {sa: True, sb: False}
    out = owner_apply(store, fake, pid, today=today)
    assert _on_day(fake, day) == [wb], "one came off, one stays, nothing added"
    assert _calls(fake, "upload") == 0
    assert sorted(e["outcome"] for e in _events(store, pid)) == ["confirmed", "unknown"]
    p = plan.read(pid, store)
    rs = {r["schedule_id"]: r["removed"] for r in p["replaces"]}
    assert rs == {sa: True, sb: None}
    # No invented pairing: BOTH additions wait on the one not confirmed off.
    assert [[h["schedule_id"] for h in it["held_by"]] for it in p["items"]] == [[sb], [sb]]
    assert sum("is not put on Garmin" in w for w in out["warnings"]) == 2
    fake.data["answers"] = {sb: True}
    out = owner_apply(store, fake, pid, today=today)
    assert len(_on_day(fake, day)) == 2 and wb not in _on_day(fake, day) and \
        _calls(fake, "upload") == 2
    assert all(not it.get("held_by") for it in plan.read(pid, store)["items"])


def test_partial_completion_keeps_its_evidence(store, today):
    fake = _Cancel()
    day_a, wa, sa = _place(store, today, fake, 2)
    day_b, wb, sb = _place(store, today, fake, 4)
    p = plan.propose_change(store, [
        {"schedule_id": sa, "action": "remove"}, {"schedule_id": sb, "action": "remove"},
        {"action": "add", "day": day_a.isoformat(), "kind": "easy", "minutes": 30},
        {"action": "add", "day": day_b.isoformat(), "kind": "easy", "minutes": 30}], today=today)
    pid = p["id"]
    fake.data["calls"] = {}
    fake.data["answers"] = {sa: True, sb: False}
    owner_apply(store, fake, pid, today=today)
    p = plan.read(pid, store)
    items = {it["day"]: it for it in p["items"]}
    assert items[day_a.isoformat()].get("schedule_id") and not items[day_a.isoformat()].get("held_by")
    assert not items[day_b.isoformat()].get("workout_id") and items[day_b.isoformat()]["held_by"]
    assert _on_day(fake, day_a) == [items[day_a.isoformat()]["workout_id"]]
    assert _on_day(fake, day_b) == [wb] and p["status"] == "applied"
    assert plan.retry_of(p) == 1 and plan.pending_of(p, today) == 1
    claims = _claims(store, pid)
    idx_a = p["items"].index(items[day_a.isoformat()])
    assert claims[idx_a] == "done" and (1 - idx_a) not in claims


def test_crash_in_the_cancellation_holds_the_addition_after_restart(store, today):
    fake = _Cancel()
    day, w1, sid1, pid = _remove_and_add(store, today, fake)
    fake.data.update(mode="crash_remove")
    with pytest.raises(_Crash):
        owner_apply(store, fake, pid, today=today)
    fresh = Store(store.path)
    fresh.reap_stale_claims(minutes=-1)
    fake.data.update(mode=None)
    out = owner_apply(fresh, fake, pid, today=today)
    assert _calls(fake, "cancel") == 1 and _calls(fake, "upload") == 0, out
    assert [e["outcome"] for e in _events(fresh, pid)] == ["unknown"]
    p = plan.read(pid, fresh)
    assert p["items"][0]["held_by"][0]["state"] == "unsettled" and _on_day(fake, day) == []
    assert "not complete" in out["error"]


def test_two_applies_at_once_never_place_the_addition_beside_the_kept_session(store, today):
    fake = _Cancel()
    day, w1, sid1, pid = _remove_and_add(store, today, fake)
    fake.data.update(mode="keep", answer=False)
    tokens = [owner_token(store, pid, "apply", today=today) for _ in range(2)]
    paths_today = paths.today
    results, errors = [], []

    def run(tok):
        try:
            results.append(plan.apply(store, fake, pid, authorization=tok, today=today))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=run, args=(t,)) for t in tokens]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert paths.today is paths_today and not errors, errors
    assert len(results) == 2
    assert _on_day(fake, day) == [w1] and _calls(fake, "upload") == 0
    assert 1 <= _calls(fake, "cancel") <= 2, "serialised: each sends at most once"
    assert all(e["outcome"] == "unknown" for e in _events(store, pid))
    assert plan.read(pid, store)["items"][0]["held_by"]


# ── across proposals: splitting is no proof of independence ────────────────

@pytest.mark.parametrize("order", ["removal-refused-first", "addition-first"])
def test_a_split_replacement_still_waits_for_the_removal(store, today, order):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    b = plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                     "minutes": 30}], today=today)
    fake.data["calls"] = {}
    if order == "addition-first":
        # R3 final review F-2: a removal never approved or never attempted
        # holds nothing - B is an independent addition and goes on beside W1;
        # A, applied afterwards, then takes W1 off.
        out = owner_apply(store, fake, b["id"], today=today)
        wb = out["items"][0]["workout_id"]
        assert sorted(_on_day(fake, day)) == sorted([w1, wb]) and out["status"] == "applied", out
        assert not plan.read(b["id"], store)["items"][0].get("held_by")
        owner_apply(store, fake, a["id"], today=today)
        assert _on_day(fake, day) == [wb]
        return
    fake.data.update(mode="keep", answer=False)
    owner_apply(store, fake, a["id"], today=today)
    state = "not confirmed off"
    out = owner_apply(store, fake, b["id"], today=today)
    assert _on_day(fake, day) == [w1] and _calls(fake, "upload") == 0, out
    held = plan.read(b["id"], store)["items"][0]["held_by"]
    assert held == [{"proposal": a["id"], "schedule_id": sid1, "day": day.isoformat(),
                     "state": state}], held
    assert any(a["id"] in w and "is not put on Garmin" in w for w in out["warnings"])
    assert plan.read(b["id"], store)["status"] == "open" and _events(store, b["id"]) == []
    # Once A's removal is confirmed off, B's addition goes on.
    fake.data.update(mode=None)
    owner_apply(store, fake, a["id"], today=today)
    assert _on_day(fake, day) == []
    out = owner_apply(store, fake, b["id"], today=today)
    assert _on_day(fake, day) == [out["items"][0]["workout_id"]] and out["status"] == "applied"
    assert not plan.read(b["id"], store)["items"][0].get("held_by")


def test_an_undone_or_expired_removal_holds_nothing(store, today, monkeypatch):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    b = plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                     "minutes": 30}], today=today)
    later = plan._now() + timedelta(days=plan.TTL_DAYS + 1)
    real_read = plan.read

    def aged(pid, store=None):          # A filed long ago, never applied: expired
        d = real_read(pid, store)
        if d and pid == a["id"]:
            d["created"] = (later - timedelta(days=plan.TTL_DAYS + 2)).isoformat()
        return d
    monkeypatch.setattr(plan, "read", aged)
    monkeypatch.setattr(plan, "_now", lambda: later)
    assert plan._removals_elsewhere(store, b["id"], {day.isoformat()}) == {}


# ── legitimate independent workouts ─────────────────────────────────────────

def test_a_second_session_on_a_day_without_a_pending_removal_goes_on(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                     "minutes": 20}], today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert len(_on_day(fake, day)) == 2 and w1 in _on_day(fake, day), out
    assert out["status"] == "applied" and not out.get("error")
    assert "depends:" not in p["preview"] and not out["items"][0].get("held_by")


def test_an_addition_on_another_day_is_not_held_by_a_refused_removal(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    other = today + timedelta(days=5)
    p = plan.propose_change(store, [
        {"schedule_id": sid1, "action": "remove"},
        {"action": "add", "day": other.isoformat(), "kind": "easy", "minutes": 30}], today=today)
    fake.data.update(mode="keep", answer=False)
    out = owner_apply(store, fake, p["id"], today=today)
    assert _on_day(fake, day) == [w1] and len(_on_day(fake, other)) == 1, out
    assert not plan.read(p["id"], store)["items"][0].get("held_by")


# ── approvals given before this rule ────────────────────────────────────────

def test_an_approval_from_before_a_policy_change_cannot_execute(store, today, monkeypatch):
    """Any change to the writer's code is a new executable policy
    (`write_guard.policy_digest` hashes every module): the writer is disabled
    until the owner accepts it, accepting it bumps the revision and voids every
    outstanding grant, and a proposal sealed before then is stale - it needs a
    new proposal and a new approval. An old same-day remove+add approval
    therefore never runs under the new dependency rule unseen."""
    fake = _Cancel()
    day, w1, sid1, pid = _remove_and_add(store, today, fake)
    old_token = owner_token(store, pid, "apply", today=today)
    assert old_token
    sealed = plan.read(pid, store)["authority"]
    monkeypatch.setattr(write_guard, "policy_digest", lambda: "f" * 64)
    out = plan.apply(store, fake, pid, authorization=old_token, today=today)
    assert out["status"] == "blocked" and "policy changed" in out["error"], out
    assert owner_token(store, pid, "apply", today=today) is None
    row = write_guard._row(store)
    write_guard.accept_policy(store, principal="owner", expected_policy=row["policy"],
                              expected_sequence=row["policy_sequence"], accepted_policy="f" * 64)
    out = plan.apply(store, fake, pid, authorization=old_token, today=today)
    assert out["status"] == "blocked", out
    assert owner_token(store, pid, "apply", today=today) is None, "stale: a new proposal is needed"
    assert write_guard._row(store)["revision"] != sealed["revision"]
    assert _on_day(fake, day) == [w1] and _calls(fake, "cancel") == 0 and _calls(fake, "upload") == 0
    assert _events(store, pid) == [] and plan.read(pid, store)["status"] == "open"
