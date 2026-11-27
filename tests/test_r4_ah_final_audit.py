"""R1-01A, final independent audit of 883b215 (2026-11-21): AH-01 .. AH-05.
The auditor's probes (p01-p03, p05-p08) kept as tests that require the SAFE
behaviour, plus controls and the cases the fixes add. The real
requests/urllib3 TLS probe (p04) is `test_r4_ah_real_stack.py`.

- AH-01: an undo decides "a later change moved it on" BEFORE anything is
  taken off and refuses whole; it never takes its own session off while
  another change's cancellation of it is open, a class-name hint included.
- AH-02: a replacement-group member whose cancellation outcome is open
  spoils its group like a changed target.
- AH-03: once a member did not come off in an apply, the rest of its group
  is not sent a cancellation (refused: withheld; retryable: waits).
- AH-04: a scheduling whose outcome is open is never sent again; only a
  `Denied` proves nothing was placed.
- AH-05: a same-day chain undone newest first - the earlier change's own
  session that another change's undo put back is not "another change's
  placement".

Garmin is always a FakeGarmin-derived double; no network, no sleeps.
"""
from __future__ import annotations

from datetime import timedelta

import requests

from conftest import FakeGarmin, owner_apply, owner_undo, seed_current_evidence
from reproduce_dependencies import _sync_mirror
from runspector import plan
from test_cancellation_contract import _calls, _Cancel, _claims, _events, _on_day, _place


class _Ctl(_Cancel):
    """Per-schedule-id scripted conditional cancellation:
    true | false | ambig | refuse, consumed in order; default true."""

    def conditional_unschedule_workout(self, scheduled_workout_id, workout_id):
        self._n("cancel")
        q = self.data.setdefault("script", {}).get(int(scheduled_workout_id))
        b = q.pop(0) if q else "true"
        self.data.setdefault("sent", []).append((int(scheduled_workout_id), b))
        if b == "true":
            return FakeGarmin.conditional_unschedule_workout(self, scheduled_workout_id, workout_id)
        if b == "false":
            return False
        if b == "ambig":
            return None
        if b == "refuse":
            raise ConnectionRefusedError("refused")
        raise AssertionError(b)


def _two_on_one_day(store, today, fake):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    ids = []
    for m in (40, 45):
        p = plan.propose(store, "easy", duration_min=m, day=day, today=today)
        out = owner_apply(store, fake, p["id"], today=today)
        assert out["status"] == "applied", out
        ids.append((out["items"][0]["workout_id"], out["items"][0]["schedule_id"]))
    return day, ids


def _change(store, today, sid, minutes):
    return plan.propose_change(store, [{"schedule_id": sid, "action": "change", "kind": "easy",
                                        "minutes": minutes}], today=today)


def _apply_ok(store, fake, pid, today):
    out = owner_apply(store, fake, pid, today=today)
    assert out["status"] == "applied" and not out.get("error"), out
    return out["items"][0]["workout_id"], out["items"][0]["schedule_id"]


# ── AH-01 ────────────────────────────────────────────────────────────────────

def _moved_then_hint_cancelled(store, today, fake):
    """V on D; P moves it to D2 (W); Q's conditional cancellation of W is
    refused at connect - recorded unknown, `nothing_sent` by a hint."""
    day, v, sv = _place(store, today, fake, 2)
    d2 = day + timedelta(days=1)
    p = plan.propose_change(store, [{"schedule_id": sv, "action": "move", "day": d2.isoformat()}],
                            today=today)
    w, sw = _apply_ok(store, fake, p["id"], today)
    q = _change(store, today, sw, 35)
    fake.data["mode"] = "refuse_conn"
    owner_apply(store, fake, q["id"], today=today)
    fake.data["mode"] = None
    ev = _events(store, q["id"])
    assert [e["outcome"] for e in ev] == ["unknown"], ev
    assert ev[0]["evidence"]["failure"] == {"class": "ConnectionRefusedError", "nothing_sent": True}
    assert _on_day(fake, d2) == [w] and _on_day(fake, day) == []
    return day, d2, v, p["id"], w, q["id"]


def test_ah01_p08_a_hint_cancelled_session_is_neither_taken_off_nor_replaced(store, today):
    """The auditor's p08: before, the undo took W off (confirmed) and then
    refused to put V back - both gone, and "undo that one first" could not be
    followed. Now nothing is written; the text says the outcome is unknown."""
    fake = _Cancel()
    day, d2, v, p, w, q = _moved_then_hint_cancelled(store, today, fake)
    fake.data["calls"] = {}
    up = owner_undo(store, fake, p, today=today)
    got = {"day": _on_day(fake, day), "d2": _on_day(fake, d2), "cancels": _calls(fake, "cancel"),
           "restores": _calls(fake, "restore"), "status": plan.read(p, store)["status"]}
    assert got == {"day": [], "d2": [w], "cancels": 0, "restores": 0, "status": "applied"}, (got, up)
    err = up.get("error") or ""
    assert "nothing was changed" in err and "a later change moved it on" in err, up
    assert "did not confirm whether that cancellation went through" in err, up
    assert "Undo that change first" not in err, up


def test_ah01_an_undo_never_takes_its_own_session_off_while_another_cancellation_is_open(
        store, today):
    """No put-back at stake (a plain addition): the take-off itself is refused
    by `owner_target` while ANOTHER change's cancellation of that entry is
    open - a class-name hint does not settle it (`foreign_cancellation_open`,
    the reading `_moved_on_by` uses)."""
    fake = _Cancel()
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    add = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    w, sw = _apply_ok(store, fake, add["id"], today)
    q = _change(store, today, sw, 35)
    fake.data["mode"] = "refuse_conn"
    owner_apply(store, fake, q["id"], today=today)
    fake.data["mode"] = None
    fake.data["calls"] = {}
    u = owner_undo(store, fake, add["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _on_day(fake, day) == [w], u
    assert plan.read(add["id"], store)["status"] != "undone"
    text = " ".join(u.get("warnings") or []) + str(u.get("error") or "")
    assert "unclear whether it came off" in text, u


def test_ah01_moved_on_refuses_the_whole_undo_before_any_take_off(store, today):
    """The timing pin: P moves V (D -> D2, session W) AND adds U on D3. A later
    change moves W on (confirmed). P's undo is refused WHOLE before anything
    is written - U stays. Decided after the take-off loop (883b215), U was
    taken off and V not put back."""
    fake = _Cancel()
    day, v, sv = _place(store, today, fake, 2)
    d2, d3, d4 = (day + timedelta(days=k) for k in (1, 2, 3))
    p = plan.propose_change(store, [{"schedule_id": sv, "action": "move", "day": d2.isoformat()},
                                    {"action": "add", "day": d3.isoformat(), "kind": "easy",
                                     "minutes": 30}], today=today)
    op = owner_apply(store, fake, p["id"], today=today)
    assert op["status"] == "applied" and not op.get("error"), op
    by_day = {it["day"]: it for it in op["items"]}
    sw = by_day[d2.isoformat()]["schedule_id"]
    u_wid = by_day[d3.isoformat()]["workout_id"]
    oa = owner_apply(store, fake, plan.propose_change(
        store, [{"schedule_id": sw, "action": "move", "day": d4.isoformat()}],
        today=today)["id"], today=today)
    n = oa["items"][0]["workout_id"]
    assert _on_day(fake, d4) == [n] and _on_day(fake, d3) == [u_wid] and _on_day(fake, d2) == []
    fake.data["calls"] = {}
    up = owner_undo(store, fake, p["id"], today=today)
    got = {"cancels": _calls(fake, "cancel"), "restores": _calls(fake, "restore"),
           "d3": _on_day(fake, d3), "day": _on_day(fake, day), "d4": _on_day(fake, d4),
           "status": plan.read(p["id"], store)["status"]}
    assert got == {"cancels": 0, "restores": 0, "d3": [u_wid], "day": [], "d4": [n],
                   "status": "applied"}, (got, up)
    assert "nothing was changed" in (up.get("error") or "") and "Undo that change first" in up["error"]


# ── AH-02 / AH-03: a replacement is taken off only whole ─────────────────────

def test_ah03_p01_group_not_cut_after_a_decisive_refusal_in_the_same_apply(store, today):
    fake = _Ctl()
    day, [(w1, s1), (w2, s2)] = _two_on_one_day(store, today, fake)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[s1, s2])
    fake.data["script"] = {s1: ["false"]}
    out = owner_apply(store, fake, swap["id"], today=today)
    assert fake.data.get("sent") == [(s1, "false")], (fake.data.get("sent"), out.get("warnings"))
    assert _on_day(fake, day) == sorted([w1, w2])
    # A decline is retryable (the entry may be changed back); V2 waits for
    # that retry - not sent, not flagged.
    reps = plan.read(swap["id"], store)["replaces"]
    assert [(r["removed"], r.get("withheld")) for r in reps] == [(None, None), (None, None)], reps
    assert any("yet: another entry of the same replacement" in x for x in out.get("warnings") or [])


def test_ah03_a_member_refused_for_good_withholds_the_rest_in_the_same_apply(
        store, today, monkeypatch):
    """V1 passes the preflight and is found NOT as approved by the loop's own
    look (it changed in between; the second look is forced here): refused for
    good (`removed=False`). V2 is then withheld exactly as the preflight
    withholds - never sent."""
    fake = _Ctl()
    day, [(w1, s1), (w2, s2)] = _two_on_one_day(store, today, fake)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[s1, s2])
    real = plan._target_as_approved
    seen = []

    def changed_on_second_look(store_, r, *, today):
        seen.append(int(r["schedule_id"]))
        if int(r["schedule_id"]) == s1 and seen.count(s1) > 1:
            return False                 # the loop's look: V1 is not as approved
        return real(store_, r, today=today)
    monkeypatch.setattr(plan, "_target_as_approved", changed_on_second_look)
    out = owner_apply(store, fake, swap["id"], today=today)
    monkeypatch.setattr(plan, "_target_as_approved", real)
    assert fake.data.get("sent") in (None, []), (fake.data.get("sent"), out.get("warnings"))
    reps = plan.read(swap["id"], store)["replaces"]
    assert [(r["removed"], r.get("withheld")) for r in reps] == [(False, None), (False, True)], reps
    assert _on_day(fake, day) == sorted([w1, w2])


def test_ah03_a_retryable_failure_makes_the_rest_wait_then_both_go(store, today):
    """Liveness: V1's cancellation is refused at connect (retry allowed). V2
    is not sent this time and NOT withheld; the next apply takes both off
    and places the replacement."""
    fake = _Ctl()
    day, [(w1, s1), (w2, s2)] = _two_on_one_day(store, today, fake)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[s1, s2])
    fake.data["script"] = {s1: ["refuse"]}
    out1 = owner_apply(store, fake, swap["id"], today=today)
    assert fake.data.get("sent") == [(s1, "refuse")], out1
    reps = plan.read(swap["id"], store)["replaces"]
    assert [(r["removed"], r.get("withheld")) for r in reps] == [(None, None), (None, None)], reps
    assert any("yet: another entry of the same replacement" in x for x in out1.get("warnings") or [])
    fake.data["sent"] = []
    out2 = owner_apply(store, fake, swap["id"], today=today)
    assert fake.data.get("sent") == [(s1, "true"), (s2, "true")], out2
    assert _on_day(fake, day) == [out2["items"][0]["workout_id"]], out2


def test_ah02_p02_unknown_member_does_not_permit_more_than_a_known_spoilt_member(store, today):
    fake = _Ctl()
    day, [(w1, s1), (w2, s2)] = _two_on_one_day(store, today, fake)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[s1, s2])
    fake.data["script"] = {s1: ["ambig"], s2: ["refuse"]}
    out1 = owner_apply(store, fake, swap["id"], today=today)
    assert _on_day(fake, day) == sorted([w1, w2]), out1
    fake.data["sent"] = []
    out2 = owner_apply(store, fake, swap["id"], today=today)
    reps = plan.read(swap["id"], store)["replaces"]
    got = {"sent2": fake.data.get("sent"), "on_day": _on_day(fake, day),
           "flags": [(r.get("removed"), r.get("withheld"), r.get("cancel_unresolved")) for r in reps]}
    assert got["sent2"] == [] and got["on_day"] == sorted([w1, w2]), (got, out2.get("warnings"))
    assert reps[0].get("cancel_unresolved") is True
    assert reps[1]["removed"] is False and reps[1].get("withheld") is True, got


def test_ah02_p02_control_known_spoilt_member_withholds(store, today):
    fake = _Ctl()
    day, [(w1, s1), (w2, s2)] = _two_on_one_day(store, today, fake)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[s1, s2])
    fake.data["script"] = {s1: ["refuse"], s2: ["refuse"]}
    owner_apply(store, fake, swap["id"], today=today)
    fake.data["schedule"][s1]["workoutId"] = 777_001          # V1 changed in Connect
    _sync_mirror(store, fake, today)
    fake.data["sent"] = []
    out2 = owner_apply(store, fake, swap["id"], today=today)
    assert fake.data.get("sent") == [], out2
    reps = plan.read(swap["id"], store)["replaces"]
    assert reps[1].get("withheld") is True and reps[1]["removed"] is False


# ── AH-04: a scheduling whose outcome is open is never sent again ────────────

class _SslAfterFiling(_Cancel):
    """The provider FILES the entry and the answer is lost to a TLS error
    while the response is read - what requests raises as SSLError."""

    def schedule_workout(self, workout_id, date_str):
        res = super().schedule_workout(workout_id, date_str)
        if self.data.pop("ssl_once", False):
            raise requests.exceptions.SSLError("EOF occurred in violation of protocol (_ssl.c:2427)")
        return res


def test_ah04_p03_ssl_error_after_filing_never_leads_to_a_second_placement(store, today):
    fake = _SslAfterFiling()
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    fake.data["ssl_once"] = True
    out1 = owner_apply(store, fake, p["id"], today=today)
    wid = out1["items"][0]["workout_id"]
    assert _on_day(fake, day) == [wid], out1
    assert [e["outcome"] for e in _events(store, p["id"], "schedule")] == ["unknown"]
    r1 = plan.read(p["id"], store)
    summary = plan.describe_result(r1)
    assert plan.pending_of(r1, today) == 0, summary
    assert "will not be written twice" not in summary and "Still NOT on Garmin" not in summary
    assert "NOT scheduled" not in summary and "is unclear" in summary, summary
    out2 = owner_apply(store, fake, p["id"], today=today)
    assert _on_day(fake, day) == [wid], out2
    assert [e["outcome"] for e in _events(store, p["id"], "schedule")] == ["unknown"]


def test_ah04_an_open_scheduling_holds_even_after_its_claim_was_released(store, today):
    """The ledger, not only the claim: a claim released by an older version
    (or by hand) grants no second scheduling while the event is open."""
    fake = _SslAfterFiling()
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    fake.data["ssl_once"] = True
    owner_apply(store, fake, p["id"], today=today)
    assert _claims(store, p["id"]).get(plan.SCHEDULE_CLAIM_BASE) == "unknown"
    store.release_proposal_item(p["id"], plan.SCHEDULE_CLAIM_BASE)
    fake.data["calls"] = {}
    out = owner_apply(store, fake, p["id"], today=today)
    assert _calls(fake, "schedule") == 0 and len(_on_day(fake, day)) == 1, out
    assert any("is not sent again" in x for x in out.get("warnings") or []), out


def test_ah04_a_proven_no_op_scheduling_is_still_retried(store, today):
    """Control: a `Denied` (nothing sent, by construction) releases the claim;
    the next apply gives the session its day, once. The summary may then say
    "apply this proposal again"."""
    from runspector import write_guard

    class DeniedOnce(_Cancel):
        def schedule_workout(self, workout_id, date_str):
            if self.data.pop("deny_once", False):
                raise write_guard.Denied("refused before sending")
            return super().schedule_workout(workout_id, date_str)

    fake = DeniedOnce()
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    fake.data["deny_once"] = True
    out1 = owner_apply(store, fake, p["id"], today=today)
    r1 = plan.read(p["id"], store)
    assert _on_day(fake, day) == [] and plan.pending_of(r1, today) == 1
    summary = plan.describe_result(r1)
    assert "Still NOT on Garmin: 1 session(s) - apply this proposal again" in summary, summary
    assert "is not sent again" in summary and "will not be written twice" not in summary, summary
    assert any("NOT scheduled" in x and "apply the proposal again" in x
               for x in out1.get("warnings") or []), out1
    out2 = owner_apply(store, fake, p["id"], today=today)
    assert _on_day(fake, day) == [out2["items"][0]["workout_id"]], out2


# ── AH-05: same-day chains undone newest first ───────────────────────────────

def test_ah05_p05_two_changes_same_day_undone_newest_first(store, today):
    fake = _Cancel()
    day, v, sv = _place(store, today, fake, 2)
    p = _change(store, today, sv, 30)
    w, sw = _apply_ok(store, fake, p["id"], today)
    q = _change(store, today, sw, 35)
    x, sx = _apply_ok(store, fake, q["id"], today)
    assert _on_day(fake, day) == [x]
    uq = owner_undo(store, fake, q["id"], today=today)
    assert not uq.get("error") and _on_day(fake, day) == [w], uq
    assert plan.read(q["id"], store)["status"] == "undone"
    up = owner_undo(store, fake, p["id"], today=today)
    got = {"on_day": _on_day(fake, day), "error": up.get("error"),
           "p_status": plan.read(p["id"], store)["status"]}
    assert got == {"on_day": [v], "error": None, "p_status": "undone"}, got


def test_ah05_p06_three_changes_same_day_undone_newest_first(store, today):
    fake = _Cancel()
    day, v, sv = _place(store, today, fake, 2)
    p = _change(store, today, sv, 30)
    w, sw = _apply_ok(store, fake, p["id"], today)
    q = _change(store, today, sw, 35)
    x, sx = _apply_ok(store, fake, q["id"], today)
    r = _change(store, today, sx, 25)
    _apply_ok(store, fake, r["id"], today)
    for pid, back in ((r["id"], x), (q["id"], w), (p["id"], v)):
        u = owner_undo(store, fake, pid, today=today)
        assert not u.get("error") and _on_day(fake, day) == [back], (pid, u)
        assert plan.read(pid, store)["status"] == "undone"


def test_ah05_p07_control_move_then_undo_newest_first(store, today):
    fake = _Cancel()
    day, v, sv = _place(store, today, fake, 2)
    d2 = day + timedelta(days=1)
    p = plan.propose_change(store, [{"schedule_id": sv, "action": "move", "day": d2.isoformat()}],
                            today=today)
    w, sw = _apply_ok(store, fake, p["id"], today)
    q = _change(store, today, sw, 35)
    _apply_ok(store, fake, q["id"], today)
    uq = owner_undo(store, fake, q["id"], today=today)
    assert not uq.get("error"), uq
    up = owner_undo(store, fake, p["id"], today=today)
    got = {"on_day": _on_day(fake, day), "on_d2": _on_day(fake, d2), "error": up.get("error"),
           "p_status": plan.read(p["id"], store)["status"]}
    assert got == {"on_day": [v], "on_d2": [], "error": None, "p_status": "undone"}, got


def test_ah05_a_foreign_put_back_still_refuses_and_says_that_change_is_undone(store, today):
    """F-4 unchanged for a genuine foreign session: X and V on D; P removes V;
    Q swaps X for Y on D; Q's undo puts X back on D (Q's restoration, after
    P's removal). P's undo is refused - X is not P's - and the text does not
    say "undo that change first": Q is already undone."""
    fake = _Cancel()
    day, x, sx = _place(store, today, fake, 2)
    p_v = plan.propose(store, "easy", duration_min=45, day=day, today=today)
    v = owner_apply(store, fake, p_v["id"], today=today)["items"][0]
    p = plan.propose_change(store, [{"schedule_id": v["schedule_id"], "action": "remove"}],
                            today=today)
    owner_apply(store, fake, p["id"], today=today)
    q = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sx])
    _apply_ok(store, fake, q["id"], today)
    uq = owner_undo(store, fake, q["id"], today=today)
    assert not uq.get("error") and _on_day(fake, day) == [x], uq
    assert plan.read(q["id"], store)["status"] == "undone"
    fake.data["calls"] = {}
    up = owner_undo(store, fake, p["id"], today=today)
    err = up.get("error") or ""
    assert _calls(fake, "restore") == 0 and _on_day(fake, day) == [x], up
    assert "would sit beside a session another change placed" in err, up
    assert "already undone" in err and "undo that change first" not in err, up
