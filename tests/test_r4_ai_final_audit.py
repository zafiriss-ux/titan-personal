"""R1-01A, final independent audit of e720a7e (2026-11-21): AI-01 .. AI-07
and the two AH survivors the auditor killed (AH1-fco-super, AH1-mark).
The auditor's probes are kept as tests that require the SAFE behaviour.
The real-SIGKILL tests of AI-01 are `test_r4_ai_sigkill.py`.

- AI-01: the scheduling claim `done` and the app's record of the calendar
  id are written in ONE transaction (`Store.record_claimed_workout`). A
  crash inside it leaves the claim `sending` (RV4-08); and a state written
  by the old two-transaction order (claim `done`, no calendar id on record)
  is read as placed-or-uncertain (`plan._placed_unrecorded`), never absent:
  the undo puts no replaced entry back beside it and never closes `undone`.
- AI-05: a put-back that fails with anything but a `Denied` is unclear -
  `restored='unknown'`, the restore claim kept - and the athlete is never
  told "nothing was written" or to put it back by hand.
- AI-06 / AI-07: the AH-03 "unclear, not re-read" seeding and the group
  preflight's past-day check, each pinned by a test that kills its mutant.
- AI-02: the moved-on refusal names the change that holds the session now.
- AH1-fco-super / AH1-mark: the stricter (original) behaviour pinned.

Every crash is a `BaseException` raised at the exact point (an injected
process death); every undo after a crash runs on a FRESH `Store` object on
the same file. Garmin is a FakeGarmin-derived double; no network.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import owner_apply, owner_undo, seed_current_evidence
from runspector import paths, plan
from runspector import store as store_mod
from runspector.store import Store
from test_cancellation_contract import _calls, _Cancel, _claims, _Crash, _events, _on_day, _place

SCHED0 = plan.SCHEDULE_CLAIM_BASE          # the scheduling claim of session 0


class _Die(BaseException):
    """The process dies here."""


def _record(store):
    return {int(w["workout_id"]): w["schedule_id"] for w in store.own_workouts()}


def _die_inside_the_placement_transaction(monkeypatch):
    """Dies INSIDE `record_claimed_workout` for a scheduling: after the claim
    UPDATE ran on the connection, before the record UPSERT (its `created_at`
    is the next thing evaluated) - and before the commit."""
    real = Store.record_claimed_workout

    def rcw(self, proposal_id, index, workout_id, **kw):
        if kw.get("schedule_id") is not None:
            def die():
                raise _Die()
            monkeypatch.setattr(store_mod, "_now", die)
        return real(self, proposal_id, index, workout_id, **kw)
    monkeypatch.setattr(Store, "record_claimed_workout", rcw)


def _die_between_claim_and_record(monkeypatch):
    """The state the OLD two-transaction order left (AI-01 as found): the
    claim committed `done`, the process dead before the record's calendar id
    was written. Written here by the old first step itself."""
    def rcw(self, proposal_id, index, workout_id, **kw):
        if kw.get("schedule_id") is not None:
            self.record_proposal_item(proposal_id, index, workout_id)
            raise _Die()
        return real(self, proposal_id, index, workout_id, **kw)
    real = Store.record_claimed_workout
    monkeypatch.setattr(Store, "record_claimed_workout", rcw)


def _proposal(store, today, fake, kind):
    """(day, replaced workout or None, proposal) - a plain swap, a change,
    or a plain addition."""
    if kind == "addition":
        seed_current_evidence(store, today)
        day = today + timedelta(days=3)
        return day, None, plan.propose(store, "easy", duration_min=30, day=day, today=today)
    day, w1, sid1 = _place(store, today, fake, 2)
    if kind == "change":
        return day, w1, plan.propose_change(store, [{"schedule_id": sid1, "action": "change",
                                                     "kind": "easy", "minutes": 30}], today=today)
    return day, w1, plan.propose(store, "easy", duration_min=30, day=day, today=today,
                                 replaces=[sid1])


def _crash_apply(store, today, fake, kind, monkeypatch, crash):
    day, w1, p = _proposal(store, today, fake, kind)
    with monkeypatch.context() as m:
        crash(m)
        with pytest.raises(_Die):
            owner_apply(store, fake, p["id"], today=today)
    sched = _events(store, p["id"], "schedule")
    assert [e["outcome"] for e in sched] == ["confirmed"], sched
    new = int(sched[0]["evidence"]["workout_id"])
    assert _on_day(fake, day) == [new], "Garmin holds the new session"
    assert _record(store).get(new) is None, "the record holds no calendar id"
    return day, w1, p, new


def _undo_fresh(store, fake, pid, today):
    s2 = Store(store.path)               # what a restarted process opens
    fake.data["calls"] = {}
    u = owner_undo(s2, fake, pid, today=today)
    return s2, u


def _assert_never_beside_never_undone(s2, fake, p, day, w1, new, u):
    after = {"on_day": _on_day(fake, day), "restores": _calls(fake, "restore"),
             "cancels": _calls(fake, "cancel"), "status": plan.read(p["id"], s2)["status"]}
    assert after == {"on_day": [new], "restores": 0, "cancels": 0, "status": "applied"}, (after, u)
    assert w1 is None or w1 not in after["on_day"]
    assert not plan.read(p["id"], s2).get("undone_at")
    assert day.isoformat() in (u.get("uncertain_days") or []), u


# ── AI-01: one transaction ───────────────────────────────────────────────────

def test_ai01_claim_and_record_are_one_transaction(store, monkeypatch):
    """Store level: a death inside `record_claimed_workout` rolls the claim
    back - it stays as it was (`sending`) and no record row is written.
    Two transactions (the old order) would leave the claim `done`."""
    assert store.claim_proposal_item("p-x", SCHED0)
    store.mark_proposal_item_sending("p-x", SCHED0)

    def die():
        raise _Die()
    with monkeypatch.context() as m:
        m.setattr(store_mod, "_now", die)
        with pytest.raises(_Die):
            store.record_claimed_workout("p-x", SCHED0, 4242, name="n", kind="easy",
                                         spec_json="{}", schedule_id=77, scheduled_day=None)
    s2 = Store(store.path)
    assert s2.claim_state("p-x", SCHED0) == "sending"
    assert s2.schedule_claim_holder("p-x", 0) == ("sending", None)
    assert 4242 not in _record(s2)
    s2.record_claimed_workout("p-x", SCHED0, 4242, name="n", kind="easy", spec_json="{}",
                              schedule_id=77, scheduled_day=None)
    assert s2.schedule_claim_holder("p-x", 0) == ("done", 4242) and _record(s2)[4242] == 77


def test_ai01_upload_claim_and_record_are_one_transaction(store, today, monkeypatch):
    """The upload's claim and the record go together too: a death inside
    leaves the upload claim `sending` (an open question, never re-uploaded)
    and no record row."""
    fake = _Cancel()
    seed_current_evidence(store, today)
    p = plan.propose(store, "easy", duration_min=30, day=today + timedelta(days=3), today=today)
    real = Store.record_claimed_workout
    with monkeypatch.context() as m:
        def rcw(self, proposal_id, index, workout_id, **kw):
            if index == 0:
                def die():
                    raise _Die()
                m.setattr(store_mod, "_now", die)
            return real(self, proposal_id, index, workout_id, **kw)
        m.setattr(Store, "record_claimed_workout", rcw)
        with pytest.raises(_Die):
            owner_apply(store, fake, p["id"], today=today)
    assert [e["outcome"] for e in _events(store, p["id"], "upload")] == ["confirmed"]
    s2 = Store(store.path)
    assert _claims(s2, p["id"]) == {0: "sending"}
    assert _record(s2) == {}
    fake.data["calls"] = {}
    owner_apply(s2, fake, p["id"], today=today)
    assert _calls(fake, "upload") == 0 and _calls(fake, "schedule") == 0


@pytest.mark.parametrize("kind", ["swap", "change"])
def test_ai01_death_inside_the_placement_transaction_never_restores_beside(store, today,
                                                                           monkeypatch, kind):
    """Killed inside the one transaction: the claim stays `sending`
    (RV4-08), the record holds no calendar id. A fresh process's undo puts
    nothing back beside the confirmed replacement and does not close."""
    fake = _Cancel()
    day, w1, p, new = _crash_apply(store, today, fake, kind, monkeypatch,
                                   _die_inside_the_placement_transaction)
    assert _claims(store, p["id"])[SCHED0] == "sending"
    s2, u = _undo_fresh(store, fake, p["id"], today)
    _assert_never_beside_never_undone(s2, fake, p, day, w1, new, u)


@pytest.mark.parametrize("kind", ["swap", "change"])
def test_ai01_lost_record_after_a_confirmed_placement_never_restores_beside(store, today,
                                                                            monkeypatch, kind):
    """The auditor's state (old order): claim `done`, record and file
    without a calendar id, the receipt confirmed. Read as placed-or-uncertain
    (`_placed_unrecorded`): the replaced entry is not put back beside it and
    the proposal is not closed `undone` (was: put back, `undone`)."""
    fake = _Cancel()
    day, w1, p, new = _crash_apply(store, today, fake, kind, monkeypatch,
                                   _die_between_claim_and_record)
    assert _claims(store, p["id"])[SCHED0] == "done"
    s2, u = _undo_fresh(store, fake, p["id"], today)
    _assert_never_beside_never_undone(s2, fake, p, day, w1, new, u)
    assert any("is not put back" in w for w in u.get("warnings") or []), u


@pytest.mark.parametrize("crash", [_die_inside_the_placement_transaction,
                                   _die_between_claim_and_record],
                         ids=["inside-transaction", "lost-record"])
def test_ai01_addition_is_told_truthfully(store, today, monkeypatch, crash):
    """A plain addition: the undo never says "nothing of this proposal is on
    the calendar" while its confirmed session is there; it names the day and
    is not complete."""
    fake = _Cancel()
    day, _, p, new = _crash_apply(store, today, fake, "addition", monkeypatch, crash)
    s2, u = _undo_fresh(store, fake, p["id"], today)
    err = u.get("error") or ""
    assert "nothing of this proposal is on the calendar" not in err, u
    # R1-01A R4-AJ-07: said as CONFIRMED with the record lost (was "nothing
    # of this proposal is confirmed on the calendar; <day> may still hold a
    # session of it - Garmin did not confirm the outcome").
    assert "Garmin confirmed a session of this change on that day" in err, u
    assert day.isoformat() in err and "Garmin did not confirm" not in err, u
    assert "this undo is not complete" in err, u
    assert _on_day(fake, day) == [new] and _calls(fake, "cancel") == 0
    assert plan.read(p["id"], s2)["status"] == "applied"


@pytest.mark.parametrize("crash", [_die_inside_the_placement_transaction,
                                   _die_between_claim_and_record],
                         ids=["inside-transaction", "lost-record"])
def test_ai01_not_pending_not_sent_again_named_on_the_card(store, today, monkeypatch, crash):
    """Liveness and text: never counted pending, never scheduled again, the
    day named as uncertain, and a re-apply says why instead of "another
    apply is scheduling it"."""
    fake = _Cancel()
    day, _, p, new = _crash_apply(store, today, fake, "addition", monkeypatch, crash)
    s2 = Store(store.path)
    r = plan.read(p["id"], s2)
    assert plan.pending_of(r, today) == 0 and r["uncertain_days"] == [day.isoformat()], r
    fake.data["calls"] = {}
    a = owner_apply(s2, fake, p["id"], today=today)
    assert _calls(fake, "schedule") == 0 and _calls(fake, "upload") == 0
    assert _on_day(fake, day) == [new]
    text = " ".join(a.get("warnings") or [])
    assert "another apply is scheduling it" not in text, text
    assert day.isoformat() in text and "not sent again" in text, text


@pytest.mark.parametrize("point", ["before-the-transaction", "after-the-record"])
def test_ai01_control_neighbouring_crash_points(store, today, monkeypatch, point):
    """Controls (the auditor's): a death after the confirmed receipt but
    before the claim/record transaction (claim `sending`), and one after it
    (the record holds the id): both fail closed / undo as placed."""
    from runspector import garmin
    fake = _Cancel()
    day, w1, p = _proposal(store, today, fake, "swap")
    with monkeypatch.context() as m:
        if point == "before-the-transaction":
            real = Store.record_claimed_workout

            def rcw(self, proposal_id, index, workout_id, **kw):
                if kw.get("schedule_id") is not None:
                    raise _Die()
                return real(self, proposal_id, index, workout_id, **kw)
            m.setattr(Store, "record_claimed_workout", rcw)
        else:
            def push(*a, **k):
                raise _Die()
            m.setattr(garmin, "push_to_device", push)
        with pytest.raises(_Die):
            owner_apply(store, fake, p["id"], today=today)
    new = int(_events(store, p["id"], "schedule")[0]["evidence"]["workout_id"])
    s2, u = _undo_fresh(store, fake, p["id"], today)
    on, st = _on_day(fake, day), plan.read(p["id"], s2)["status"]
    assert not (w1 in on and new in on), (on, u)
    assert not (st == "undone" and new in on), (on, st)
    if point == "after-the-record":
        assert on == [w1] and st == "undone", (on, st, u)    # placed: taken off, put back


def test_ai01_reader_rule_counts_no_settled_session(store, today):
    """The reader rule is about lost records only: a session this proposal's
    own undo took off (confirmed) and one another change moved on are not
    `placed_unrecorded`."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    owner_apply(store, fake, p["id"], today=today)
    u = owner_undo(store, fake, p["id"], today=today)
    assert u["status"] == "undone" and _on_day(fake, day) == [w1]
    assert plan._placed_unrecorded(store, plan.read(p["id"], store)) == set()
    day2, w2, sid2 = _place(store, today, fake, 4)
    q = plan.propose_change(store, [{"schedule_id": sid2, "action": "move",
                                     "day": (day2 + timedelta(days=1)).isoformat()}], today=today)
    assert not owner_apply(store, fake, q["id"], today=today).get("error")
    for f in paths.proposals_dir().glob("p-*.json"):
        d = plan.read(f.stem, store)
        if d and d["id"] != q["id"]:
            assert not any(it.get("placed_unrecorded") for it in d["items"]), d


def test_ai01_a_done_claim_without_any_ledger_receipt_still_counts(store, today):
    """The claim half of the reader rule: a scheduling claim `done` with no
    calendar id on record and NO `schedule` event in the ledger at all (a
    database written before the ledger existed, or a ledger read that lost
    the row). The claim says Garmin placed it: uncertain, never pending."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=3)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    wid = 900_555
    assert store.claim_proposal_item(p["id"], 0)
    store.record_claimed_workout(p["id"], 0, wid, name="n", kind="easy", spec_json="{}")
    assert store.claim_proposal_item(p["id"], SCHED0)
    store.record_proposal_item(p["id"], SCHED0, wid)
    assert _events(store, p["id"], "schedule") == []
    r = plan.read(p["id"], store)
    assert plan._placed_unrecorded(store, r) == {0}
    assert r["items"][0].get("placed_unrecorded") is True
    assert r["uncertain_days"] == [day.isoformat()] and plan.pending_of(r, today) == 0, r


# ── AI-05: a put-back's class-name hint ──────────────────────────────────────

class SSLError(Exception):
    pass


class _FiledThenSSL(_Cancel):
    def conditional_schedule_workout(self, workout_id, date_str, expected_digest):
        res = super().conditional_schedule_workout(workout_id, date_str, expected_digest)
        if self.data.pop("ssl_after_filing", False):
            raise SSLError("decryption failed or bad record mac")
        return res


def test_ai05_put_back_hint_after_filing_is_unclear_never_redo_it_yourself(store, today):
    """The auditor's probe: Garmin FILED the put-back, then the transport
    raised `SSLError` (a `_created_nothing` hint). Unclear: `restored` is
    'unknown', the restore claim kept 'unknown', never sent again, and no
    text says "nothing was written", tells the athlete to put it back
    themselves, or calls their own session one of this change to remove."""
    fake = _FiledThenSSL()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    assert not owner_apply(store, fake, p["id"], today=today).get("error")
    fake.data["ssl_after_filing"] = True
    u = owner_undo(store, fake, p["id"], today=today)
    assert _on_day(fake, day) == [w1]                          # Garmin did put it back
    after = plan.read(p["id"], store)
    assert after["replaces"][0]["restored"] == "unknown" and after["status"] == "applied"
    assert _claims(store, p["id"])[plan.RESTORE_CLAIM_INDEX] == "unknown"
    fake.data["calls"] = {}
    u2 = owner_undo(store, fake, p["id"], today=today)
    assert _calls(fake, "restore") == 0 and _on_day(fake, day).count(w1) == 1
    for out in (u, u2):
        text = " ".join(out.get("warnings") or []) + " " + (out.get("error") or "")
        assert "nothing was written" not in text, text
        assert "yourself" not in text, text
        assert "take it off there" not in text, text
        assert "your earlier session is back" in text or "is back on" in text, text


def test_ai05_control_an_exact_decline_still_says_nothing_was_written(store, today):
    """Control: the provider's exact False (a `Denied`) still PROVES nothing
    was put back - said so, the claim released (unchanged)."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    assert not owner_apply(store, fake, p["id"], today=today).get("error")
    real = _Cancel.conditional_schedule_workout
    fake.conditional_schedule_workout = lambda *a, **k: False
    u = owner_undo(store, fake, p["id"], today=today)
    fake.conditional_schedule_workout = real.__get__(fake)
    assert _on_day(fake, day) == []
    assert any("nothing was written" in w for w in u["warnings"]), u["warnings"]
    assert plan.RESTORE_CLAIM_INDEX not in _claims(store, p["id"])
    assert plan.read(p["id"], store)["replaces"][0].get("restored") != "unknown"


# ── AI-06: the AH-03 "unclear, not re-read" seeding ──────────────────────────

def test_ai06_unclear_member_not_re_read_holds_its_group_mate(store, today):
    """The auditor's kill of AH2-defer: a swap of E1 (D) and E2 (D+1); E1's
    cancellation unclear (owner_target's raw read timed out: no event). On
    the next apply the mirror refresh times out once (E1 not re-read) and
    the raw read for E2 would succeed: E2 must still wait."""
    fake = _Cancel()
    day, e1, s1 = _place(store, today, fake, 2)
    day2, e2, s2 = _place(store, today, fake, 3)
    sw = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[s1, s2])
    fake.data["calendar_timeout_once"] = True
    o1 = owner_apply(store, fake, sw["id"], today=today)
    r = plan.read(sw["id"], store)["replaces"]
    assert r[0].get("unclear") and not r[0].get("cancel_unresolved"), (r, o1.get("warnings"))
    assert _on_day(fake, day) == [e1] and _on_day(fake, day2) == [e2]
    fake.data["calendar_timeout_once"] = True
    fake.data["calls"] = {}
    o2 = owner_apply(store, fake, sw["id"], today=today)
    assert _on_day(fake, day2) == [e2], ("E2 taken off while E1 is unclear", o2.get("warnings"))
    assert _on_day(fake, day) == [e1]


# ── AI-02: name the change that holds the session now ────────────────────────

def _move(store, today, sid, d):
    return plan.propose_change(store, [{"schedule_id": sid, "action": "move",
                                        "day": d.isoformat()}], today=today)


@pytest.mark.parametrize("mark_lost", [False, True], ids=["mark-kept", "mark-lost"])
def test_ai02_moved_on_chain_names_the_live_mover(store, today, monkeypatch, mark_lost):
    """P swaps E->W on D; Q moves W and is undone (W back on D under a new
    id); R moves W again, its `taken_off_by` mark lost or kept. P's undo
    refuses (safe) and names R, which holds W now - not only Q, undone."""
    fake = _Cancel()
    day, e, sid_e = _place(store, today, fake, 2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid_e])
    op = owner_apply(store, fake, p["id"], today=today)
    w, sw = op["items"][0]["workout_id"], op["items"][0]["schedule_id"]
    q = _move(store, today, sw, day + timedelta(days=1))
    assert not owner_apply(store, fake, q["id"], today=today).get("error")
    uq = owner_undo(store, fake, q["id"], today=today)
    assert plan.read(q["id"], store)["status"] == "undone", uq
    assert _on_day(fake, day) == [w]
    sw2 = plan.read(p["id"], store)["items"][0]["schedule_id"]
    assert sw2 and sw2 != sw
    with monkeypatch.context() as m:
        if mark_lost:
            m.setattr(plan, "_mark_taken_off", lambda *a, **k: None)
        r = _move(store, today, sw2, day + timedelta(days=3))
        assert not owner_apply(store, fake, r["id"], today=today).get("error")
    fake.data["calls"] = {}
    up = owner_undo(store, fake, p["id"], today=today)
    err = up.get("error") or ""
    assert _calls(fake, "restore") == 0 and _calls(fake, "cancel") == 0
    assert e not in _on_day(fake, day)
    assert "a later change moved it on" in err and r["id"] in err, err
    assert q["id"] not in err, ("Q is undone and holds nothing now", err)
    assert plan.read(p["id"], store)["status"] == "applied"


# ── AH1-fco-super / AH1-mark: the stricter behaviour pinned ──────────────────

def test_ah1_fco_super_a_later_confirmation_settles_a_reused_calendar_id(store, today):
    """The auditor's kill of AH1-fco-super: Q's hint-failed cancellation of
    P's entry S is later CONFIRMED by Q's retry; Garmin hands S out again to
    R's new session. R's undo takes it off and closes: the open foreign
    question about S was settled by that confirmation."""
    from test_cancellation_contract import _Cancel as C
    fake = C()
    day, w, s = _place(store, today, fake, 2)
    q = plan.propose_change(store, [{"schedule_id": s, "action": "change", "kind": "easy",
                                     "minutes": 35}], today=today)
    fake.data["mode"] = "refuse_conn"
    owner_apply(store, fake, q["id"], today=today)
    fake.data["mode"] = None
    oq = owner_apply(store, fake, q["id"], today=today)
    assert [e["outcome"] for e in _events(store, q["id"])] == ["unknown", "confirmed"], oq
    d3 = today + timedelta(days=4)
    fake.data["next_schedule_ids"] = [s]
    r = plan.propose(store, "easy", duration_min=25, day=d3, today=today)
    orr = owner_apply(store, fake, r["id"], today=today)
    assert orr["items"][0]["schedule_id"] == s, orr
    ur = owner_undo(store, fake, r["id"], today=today)
    assert _on_day(fake, d3) == [] and plan.read(r["id"], store)["status"] == "undone", ur


def test_ah1_mark_refuses_after_a_crash_in_the_movers_untake(store, today, monkeypatch):
    """The auditor's kill of AH1-mark: Q moved P's W and Q's undo put W back
    (confirmed, record updated) but died in `_untake` (the mark stays). P's
    undo refuses on the mark ("moved it on"), cancels nothing - the stricter
    behaviour: the mark is never ignored."""
    fake = _Cancel()
    day, e, s_e = _place(store, today, fake, 2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[s_e])
    op = owner_apply(store, fake, p["id"], today=today)
    w, sw = op["items"][0]["workout_id"], op["items"][0]["schedule_id"]
    q = plan.propose_change(store, [{"schedule_id": sw, "action": "move",
                                     "day": (day + timedelta(days=1)).isoformat()}], today=today)
    assert not owner_apply(store, fake, q["id"], today=today).get("error")
    with monkeypatch.context() as m:
        def die(*a, **k):
            raise _Crash()
        m.setattr(plan, "_untake", die)
        with pytest.raises(_Crash):
            owner_undo(store, fake, q["id"], today=today)
    assert _on_day(fake, day) == [w]
    assert plan.read(p["id"], store)["items"][0].get("taken_off_by") == q["id"]
    fake.data["calls"] = {}
    up = owner_undo(store, fake, p["id"], today=today)
    assert "moved it on" in (up.get("error") or "") and _calls(fake, "cancel") == 0, up
    assert _calls(fake, "restore") == 0 and _on_day(fake, day) == [w]
