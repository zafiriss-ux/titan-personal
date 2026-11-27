"""Adversarial review (role C) of b80daf2 (P2-04) and 0a32d72 (P1-01..03).

Negative probes against the undo path of the guarded Garmin writer. Each test
asserts the REQUIRED behaviour (I1-I4 of the review brief); a failing test is
evidence of a defect, a passing one is a probe the fix withstood. Garmin is
`FakeGarmin`; nothing here talks to a network.
"""
from __future__ import annotations

import json
import threading
from datetime import timedelta

import pytest

from conftest import FakeGarmin, owner_apply, owner_click, owner_token, owner_undo, \
    seed_current_evidence
from runspector import garmin, logic, plan, snapshot, tools, write_guard
from runspector.web import server



def _on_day(fake: FakeGarmin, day) -> list[int]:
    return sorted(int(s["workoutId"]) for s in fake.data.get("schedule", {}).values()
                  if s["date"] == day.isoformat())


def _events(store, pid: str) -> list[dict]:
    with store._conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT seq, action, operation, outcome, evidence FROM writer_events "
            "WHERE proposal=? ORDER BY seq", (pid,))]


def _claims(store, pid: str) -> dict[int, str]:
    with store._conn() as c:
        return {r["item_index"]: r["state"] for r in c.execute(
            "SELECT item_index, state FROM proposal_items WHERE proposal_id=?", (pid,))}


def _show(d) -> str:
    return json.dumps(d, default=str, indent=1)


def _app(store):
    a = server.App.__new__(server.App)
    a.store, a.demo = store, False
    a.token = "test-owner-session"
    return a


def _swap(store, today, fake, day, *, old_kind="easy", old_min=40):
    """An app-placed session on `day`, then a plain swap for an easy 30 min,
    applied. Returns (old_wid, swap proposal id, new_wid)."""
    old = plan.propose(store, old_kind, duration_min=old_min, day=day, today=today)
    out = owner_apply(store, fake, old["id"], today=today)
    assert out["status"] == "applied", out
    old_wid, old_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[old_sid])
    out = owner_apply(store, fake, swap["id"], today=today)
    assert out["status"] == "applied", out
    new_wid = out["items"][0]["workout_id"]
    assert _on_day(fake, day) == [new_wid]
    return old_wid, swap["id"], new_wid


class _Flaky(FakeGarmin):
    """Switchable failures: `lose_schedule` (filed, answer lost), `crash_schedule`
    (filed, then the process dies), `refuse_cancel` (set of schedule ids),
    `lose_cancel` (removed, answer lost), `push_fails`."""

    def schedule_workout(self, workout_id, date_str):
        res = super().schedule_workout(workout_id, date_str)
        if self.data.get("crash_schedule"):
            raise _Crash()
        if self.data.get("lose_schedule"):
            raise TimeoutError("read timed out")
        return res

    def unschedule_workout(self, scheduled_workout_id):
        if int(scheduled_workout_id) in self.data.get("refuse_cancel", ()):
            raise ConnectionRefusedError("garmin refused")
        super().unschedule_workout(scheduled_workout_id)
        if self.data.get("lose_cancel"):
            raise TimeoutError("read timed out")

    def push_workout_to_device(self, workout_id=None, device_id=None):
        if self.data.get("push_fails"):
            raise ConnectionRefusedError("watch is off")
        return super().push_workout_to_device(workout_id, device_id)


class _Crash(BaseException):
    """The process dies here (kill -9 / power loss stand-in)."""


# ── A. uncertain restore, then "Put the remaining 1 on watch" ────────────────

def test_a_reapply_after_uncertain_restore_puts_two_sessions_on_one_day(store, today):
    """I1/I3: the undo's put-back of the old session has an unknown outcome
    (it IS on Garmin). The proposal stays 'applied' with pending_of == 1, so
    the card offers 'Put the remaining 1 on watch'; apply then puts the new
    session back on the same day beside the old one."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    old_wid, pid, new_wid = _swap(store, today, fake, day)
    fake.data["lose_schedule"] = True
    undo = owner_undo(store, fake, pid, today=today)
    fake.data["lose_schedule"] = False
    assert _on_day(fake, day) == [old_wid], "precondition: the put-back really landed"
    after = plan.read(pid, store)
    assert after["replaces"][0]["restored"] == "unknown", after["replaces"]
    assert undo["status"] == "applied"
    view = server._proposal_view(after)
    reapply = owner_apply(store, fake, pid, today=today)
    diag = {"undo_warnings": undo.get("warnings"), "uncertain_days": undo.get("uncertain_days"),
            "pending_after_undo": plan.pending_of(after, today), "view_pending": view["pending"],
            "reapply_status": reapply.get("status"), "reapply_error": reapply.get("error"),
            "calendar_day": _on_day(fake, day), "events": _events(store, pid)}
    # REQUIRED: nothing offers or performs a write that can double the day
    # while the put-back of the old session is unresolved.
    assert sorted(_on_day(fake, day)) != sorted([old_wid, new_wid]), _show(diag)


def test_a2_uncertain_restore_is_named_as_an_uncertain_day(store, today):
    """I1: the uncertain put-back makes the undo non-terminal AND names the day."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    _old, pid, _new = _swap(store, today, fake, day)
    fake.data["lose_schedule"] = True
    undo = owner_undo(store, fake, pid, today=today)
    assert undo["status"] != "undone" and not undo.get("undone_at"), undo
    assert day.isoformat() in (undo.get("uncertain_days") or []), _show(undo)
    assert "NOT complete" in plan.describe_undo(undo)


# ── B. the process dies during the put-back; a later apply reaps the claim ───

def _crash_during_restore(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    old_wid, pid, new_wid = _swap(store, today, fake, day)
    fake.data["crash_schedule"] = True
    with pytest.raises(_Crash):
        owner_undo(store, fake, pid, today=today)
    fake.data["crash_schedule"] = False
    assert _on_day(fake, day) == [old_wid], "precondition: put back before the crash"
    return fake, day, old_wid, pid


def test_b_restart_after_crash_mid_restore_then_reaper_restores_twice(store, today):
    """I1 (no auto-retry of an uncertain step): a put-back filed just before
    the process died must never be sent again - not after the reaper (run by
    EVERY apply, after CLAIM_STALE_MINUTES), not by a second undo. Round 1:
    the claim was 'in_flight', reaped, and the old session went on twice."""
    fake, day, old_wid, pid = _crash_during_restore(store, today)
    claims = _claims(store, pid)
    unknown = [e for e in _events(store, pid) if e["outcome"] == "unknown"]
    assert [(e["action"], e["operation"]) for e in unknown] == [("undo", "schedule")], unknown
    # 30+ minutes later any apply runs the reaper (store.reap_stale_claims()).
    with store._conn() as c:
        c.execute("UPDATE proposal_items SET claimed_at='2000-01-01T00:00:00+00:00'")
    store.reap_stale_claims()
    # REQUIRED: the claim of a put-back that may have happened survives the
    # reaper (it is a question, not litter).
    assert _claims(store, pid).get(plan.RESTORE_CLAIM_INDEX) in ("sending", "unknown"), \
        _claims(store, pid)
    again = owner_undo(store, fake, pid, today=today)
    diag = {"claims_before": claims, "again": {k: again.get(k) for k in
            ("status", "undone", "restored", "warnings", "uncertain_days", "error")},
            "calendar_day": _on_day(fake, day), "events": _events(store, pid)}
    # REQUIRED: the put-back whose outcome is unknown is never sent again.
    assert _on_day(fake, day).count(old_wid) == 1, _show(diag)


def test_b2_restart_after_crash_mid_restore_without_reaper(store, today):
    """Control for B: within CLAIM_STALE_MINUTES the held claim stops a retry,
    and the unknown writer event keeps the undo non-terminal."""
    fake, day, old_wid, pid = _crash_during_restore(store, today)
    again = owner_undo(store, fake, pid, today=today)
    assert _on_day(fake, day).count(old_wid) == 1, again
    assert again.get("status") != "undone" and day.isoformat() in (again.get("uncertain_days")
                                                                   or []), _show(again)


# ── C. the web undo route over an uncertain proposal ─────────────────────────

def test_c_web_undo_route_says_nothing_is_on_the_calendar_while_a_day_is_uncertain(
        store, today, monkeypatch):
    """I1 (UI/text): after the first undo of a package with a lost scheduling
    answer, the card still offers the undo (applied, ids present). The second
    click is answered by the ROUTE's own pre-check, which never reaches
    plan.undo and says 'nothing of this proposal is on the calendar'."""
    seed_current_evidence(store, today)
    days = [today + timedelta(days=n) for n in (1, 2, 3)]
    p = plan.propose_change(store, [{"action": "add", "day": d.isoformat(), "kind": "easy",
                                     "minutes": 30} for d in days], today=today)
    fake = _Flaky()
    calls = {"n": 0}
    real = fake.schedule_workout

    def lose_second(wid, d):
        calls["n"] += 1
        res = real(wid, d)
        if calls["n"] == 2:
            raise TimeoutError("read timed out")
        return res

    fake.schedule_workout = lose_second
    out = owner_apply(store, fake, p["id"], today=today)
    lost = int(out["items"][1]["workout_id"])
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: fake)
    app = _app(store)
    first, code1 = owner_click(app, "undo", {"proposal_id": p["id"]})
    assert code1 == 200 and "NOT complete" in first["result"], first
    view = server._proposal_view(plan.read(p["id"], store))
    second, code2 = owner_click(app, "undo", {"proposal_id": p["id"]})
    diag = {"first": first, "code1": code1, "view": view, "second": second, "code2": code2,
            "calendar_day2": _on_day(fake, days[1])}
    assert _on_day(fake, days[1]) == [lost]
    # REQUIRED: the route never tells the athlete nothing is there while a day
    # may still hold a session of the proposal; it names that day.
    text = json.dumps(second)
    assert days[1].isoformat() in text and "nothing of this proposal is on the calendar\"" \
        not in text, _show(diag)


def test_c2_web_undo_ok_true_for_an_incomplete_undo(store, today, monkeypatch):
    """I1 (UI): the route answers {"ok": true} for an undo that is NOT complete
    and its 'proposal' omits uncertain_days; cards.js then calls
    onProposal(id, {undone: true}), which drops the change from the strip."""
    seed_current_evidence(store, today)
    days = [today + timedelta(days=n) for n in (1, 2)]
    p = plan.propose_change(store, [{"action": "add", "day": d.isoformat(), "kind": "easy",
                                     "minutes": 30} for d in days], today=today)
    fake = _Flaky()
    real = fake.schedule_workout
    calls = {"n": 0}

    def lose_second(wid, d):
        calls["n"] += 1
        res = real(wid, d)
        if calls["n"] == 2:
            raise TimeoutError("read timed out")
        return res

    fake.schedule_workout = lose_second
    owner_apply(store, fake, p["id"], today=today)
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: fake)
    out, code = owner_click(_app(store), "undo", {"proposal_id": p["id"]})
    assert code == 200
    # REQUIRED: an incomplete undo is not reported as ok, or the response
    # carries the uncertainty in machine-readable form.
    assert out.get("ok") is not True or "uncertain_days" in (out.get("proposal") or {}), _show(out)


# ── D. a watch push that failed ──────────────────────────────────────────────

def test_d_failed_watch_push_leaves_undo_never_complete_and_self_contradicting(store, today):
    """A push refused outright (ConnectionRefused - provably nothing sent)
    leaves its writer event 'unknown' forever. The undo takes the calendar
    entry off (confirmed) but reports '<day> may still hold a session ...
    Garmin's answer was lost', is never closed, and the NEXT undo says the
    opposite: 'nothing of this proposal is on the calendar any more'."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky(push_fails=True)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied" and out["items"][0]["pushed"] is False, out
    first = owner_undo(store, fake, p["id"], today=today)
    assert _on_day(fake, day) == [], "the calendar entry came off, confirmed"
    second = owner_undo(store, fake, p["id"], today=today)
    diag = {"first_status": first.get("status"), "first_text": plan.describe_undo(first),
            "second": second.get("error"), "events": _events(store, p["id"]),
            "pending_of": plan.pending_of(plan.read(p["id"], store), today)}
    # REQUIRED (at least): the two answers agree about whether the day may
    # still hold a session of the proposal.
    first_unsure = day.isoformat() in (first.get("uncertain_days") or [])
    second_unsure = day.isoformat() in str(second.get("error"))
    assert first_unsure == second_unsure, _show(diag)


# ── E. evidence changes between the take-off and the put-back ───────────────

def test_e_check_in_between_unschedule_and_restore(store, today, monkeypatch):
    """I2: the preflight passed (decision hard), then a 'sore' check-in lands
    while the easy session is being taken off. The hard session must not go
    back; the outcome must be told truthfully."""
    seed_current_evidence(store, today)
    fake = FakeGarmin()
    hard = plan.propose(store, "threshold", duration_min=45, day=today, today=today)
    out = owner_apply(store, fake, hard["id"], today=today)
    hard_wid, hard_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    easy = plan.propose(store, "easy", duration_min=30, day=today, today=today, replaces=[hard_sid])
    owner_apply(store, fake, easy["id"], today=today)
    real = garmin.unschedule

    def unschedule_then_sore(client, sid):
        real(client, sid)
        tools.check_in(store, "sore")

    monkeypatch.setattr(garmin, "unschedule", unschedule_then_sore)
    undo = owner_undo(store, fake, easy["id"], today=today)
    after = plan.read(easy["id"], store)
    diag = {"undo": {k: undo.get(k) for k in ("status", "undone", "restored", "warnings",
                                               "uncertain_days", "error")},
            "replaces": after["replaces"], "calendar": _on_day(fake, today),
            "events": _events(store, easy["id"])}
    assert hard_wid not in _on_day(fake, today), _show(diag)          # safety held
    assert undo["status"] != "undone", _show(diag)
    assert after["replaces"][0].get("restored") != "unknown", _show(diag)  # not called unclear
    assert not [e for e in _events(store, easy["id"])
                if e["action"] == "undo" and e["operation"] == "schedule"], _show(diag)
    # REQUIRED: the advice is one the owner can follow. A new undo approval
    # is refused once the evidence changed (by design, cf. test_n), so the
    # text must not promise a retry by undo and must name the manual way.
    text = " ".join(undo["warnings"])
    assert owner_token(store, easy["id"], "undo", today=today) is None
    assert "again to retry" not in text and "Garmin Connect" in text, _show(diag)


# ── F. two undos at once ────────────────────────────────────────────────────

def test_f_two_concurrent_undos(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = FakeGarmin()
    old_wid, pid, new_wid = _swap(store, today, fake, day)
    tokens = [owner_token(store, pid, "undo", today=today) for _ in range(2)]
    assert all(tokens)
    results, start = [], threading.Barrier(2)

    def run(tok):
        start.wait()
        results.append(plan.undo(store, fake, pid, authorization=tok, today=today))

    threads = [threading.Thread(target=run, args=(t,)) for t in tokens]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    statuses = sorted(r.get("status") for r in results)
    assert _on_day(fake, day) == [old_wid], (statuses, fake.data["schedule"])
    assert statuses == ["blocked", "undone"], [r.get("error") for r in results]
    assert plan.read(pid, store)["status"] == "undone"


# ── G. a moved hard session, a check-in, the put-back to the ORIGINAL day ───

def test_g_move_then_check_in_restore_to_original_future_day_is_refused(store, today):
    seed_current_evidence(store, today)
    fake = FakeGarmin()
    orig = today + timedelta(days=1)
    hard = plan.propose(store, "threshold", duration_min=45, day=orig, today=today)
    out = owner_apply(store, fake, hard["id"], today=today)
    hard_wid, hard_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    tools.check_in(store, "sore")
    first = logic.check_in_hard_from(snapshot.check_in_state(store, today), today)
    assert first is not None and orig < first, first
    target = max(first, today + timedelta(days=2))
    mv = plan.propose_change(store, [{"schedule_id": hard_sid, "action": "move",
                                      "day": target.isoformat()}], today=today)
    out = owner_apply(store, fake, mv["id"], today=today)
    assert out["status"] == "applied", out
    moved = out["items"][0]["workout_id"]
    assert _on_day(fake, orig) == [] and _on_day(fake, target) == [moved]
    undo = owner_undo(store, fake, mv["id"], today=today)
    assert "undo refused, nothing was changed" in str(undo.get("error")), undo
    assert _on_day(fake, orig) == [] and _on_day(fake, target) == [moved]


def test_g2_move_without_veto_restores_the_same_workout_on_the_original_day(store, today):
    seed_current_evidence(store, today)
    fake = FakeGarmin()
    orig, target = today + timedelta(days=2), today + timedelta(days=4)
    hard = plan.propose(store, "threshold", duration_min=45, day=orig, today=today)
    out = owner_apply(store, fake, hard["id"], today=today)
    hard_wid, hard_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    mv = plan.propose_change(store, [{"schedule_id": hard_sid, "action": "move",
                                      "day": target.isoformat()}], today=today)
    owner_apply(store, fake, mv["id"], today=today)
    undo = owner_undo(store, fake, mv["id"], today=today)
    assert undo["status"] == "undone", undo
    assert _on_day(fake, orig) == [hard_wid] and _on_day(fake, target) == []
    # The original proposal holds its workout again, not two proposals.
    assert plan.read(hard["id"], store)["items"][0].get("taken_off_by") is None


# ── H. a three-session change, one cancellation refused, then retried ───────

def test_h_three_changes_one_refused_cancellation_then_second_undo(store, today):
    seed_current_evidence(store, today)
    fake = _Flaky()
    days = [today + timedelta(days=n) for n in (1, 3, 5)]
    olds = []
    for d in days:
        o = plan.propose(store, "easy", duration_min=40, day=d, today=today)
        out = owner_apply(store, fake, o["id"], today=today)
        olds.append((out["items"][0]["workout_id"], out["items"][0]["schedule_id"]))
    p = plan.propose_change(store, [{"schedule_id": sid, "action": "change", "kind": "easy",
                                     "minutes": 30} for _, sid in olds], today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    news = {it["day"]: (it["workout_id"], it["schedule_id"]) for it in out["items"]}
    fake.data["refuse_cancel"] = {news[days[1].isoformat()][1]}
    first = owner_undo(store, fake, p["id"], today=today)
    assert not first.get("restored") and first["status"] == "applied", first
    assert _on_day(fake, days[1]) == [news[days[1].isoformat()][0]]
    assert _on_day(fake, days[0]) == [] and _on_day(fake, days[2]) == []
    fake.data["refuse_cancel"] = set()
    second = owner_undo(store, fake, p["id"], today=today)
    for (wid, _), d in zip(olds, days):
        assert _on_day(fake, d) == [wid], (d, second)
    for it in plan.read(p["id"], store)["items"]:
        assert not _on_day(fake, __import__("datetime").date.fromisoformat(it["day"])).count(
            it["workout_id"]), "every replacement is off"
    # REQUIRED (I1): closed only when nothing may remain - here the calendar
    # is fully back, so a close is allowed, but then nothing may be uncertain.
    if second.get("status") == "undone":
        assert not second.get("uncertain_days") and not [
            e for e in _events(store, p["id"]) if e["outcome"] == "unknown"
            and e["operation"] != "unschedule"], _show(second)


# ── I. an undo writes nothing but cancellations and put-backs ───────────────

def test_i_undo_writes_only_unschedule_and_restore(store, today):
    seed_current_evidence(store, today)
    fake = FakeGarmin()
    _old, pid, _new = _swap(store, today, fake, today + timedelta(days=2))
    owner_undo(store, fake, pid, today=today)
    ops = {e["operation"] for e in _events(store, pid) if e["action"] == "undo"}
    assert ops == {"unschedule", "schedule"}, ops


# ── J. what the athlete sees after an uncertain undo ────────────────────────

def _uncertain_package(store, today, n=4):
    seed_current_evidence(store, today)
    days = [today + timedelta(days=k) for k in range(1, n + 1)]
    # Distinct sizes, so each session's warning is its own line (equal lines merge).
    p = plan.propose_change(store, [{"action": "add", "day": d.isoformat(), "kind": "easy",
                                     "minutes": 30 + 5 * k} for k, d in enumerate(days)],
                            today=today)
    fake = _Flaky(push_fails=True)       # the watch is off: one warning per session
    real = fake.schedule_workout
    calls = {"n": 0}

    def lose_second(wid, d):
        calls["n"] += 1
        res = real(wid, d)
        if calls["n"] == 2:
            raise TimeoutError("read timed out")
        return res

    fake.schedule_workout = lose_second
    owner_apply(store, fake, p["id"], today=today)
    undo = owner_undo(store, fake, p["id"], today=today)
    assert undo["status"] != "undone" and undo.get("uncertain_days"), undo
    return p["id"], days, undo


def test_j_card_view_after_uncertain_undo_hides_the_uncertain_day(store, today):
    """I1 (UI): the view shows the FIRST five warnings; the undo's 'not
    complete' lines are appended last, so a package with a few apply warnings
    (here: the watch was off) never shows them. The view has no field for it."""
    pid, days, undo = _uncertain_package(store, today)
    view = server._proposal_view(plan.read(pid, store))
    shown = json.dumps(view)
    assert "not complete" in shown.lower() or "uncertain" in shown, _show(view)


def test_j2_card_render_after_uncertain_undo(store, today):
    """I1 (UI): the card must not offer to put sessions on the watch without
    saying the undo is incomplete.

    The offline gate has no Node, and a skip there fails the inventory check,
    so this probe checks the exact view the card renders from. The rendering
    of that shape (pending 3, one uncertain day, five warnings) is asserted in
    web-tests/cards.test.mjs, "an incomplete undo says which day may still
    hold a session (review J)": "Not complete: <day> ..." before the warnings,
    beside "Put the remaining 3 on watch". R1-01A R4-T2: that web test keeps
    its fixture shape; the server no longer produces pending 3 here (the
    undo is refused whole), it produces pending 0 with the day named."""
    pid, days, undo = _uncertain_package(store, today, n=4)
    view = server._proposal_view(plan.read(pid, store))
    assert view["status"] != "undone", view
    # R1-01A R4-T2 (AJ-06; whole-operation preflight): the undo is refused
    # whole before any write, so the three others stay on the calendar and
    # the card offers nothing to put back (was: pending 3 after a partial
    # undo). Unchanged: never undone, the uncertain day is named.
    assert "nothing was changed" in undo["error"], undo
    assert view["pending"] == 0, view                       # what the card offers
    assert view["uncertain_days"] == [days[1].isoformat()], view
    assert json.loads(json.dumps(view)) == view             # what the page receives


def test_j3_week_strip_drops_a_change_whose_undo_is_incomplete(store, today):
    """I1 (UI): changes_on_calendar (the strip's list with the undo) drops the
    change once nothing is confirmed placed - the uncertain day is shown nowhere."""
    pid, days, undo = _uncertain_package(store, today, n=2)
    assert pid in [p["id"] for p in plan.changes_on_calendar(store)], \
        "the change whose undo is not complete vanished from the week strip"


# ── K. a lost cancellation answer during the undo itself ────────────────────

def test_k_lost_cancellation_answer_blocks_restore_and_names_day(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    old_wid, pid, new_wid = _swap(store, today, fake, day)
    fake.data["lose_cancel"] = True
    first = owner_undo(store, fake, pid, today=today)
    fake.data["lose_cancel"] = False
    assert _on_day(fake, day) == [], "the new one really came off"
    assert not first.get("restored") and first["status"] != "undone", first
    assert day.isoformat() in first.get("uncertain_days", []), first
    second = owner_undo(store, fake, pid, today=today)
    # Fail-closed: never restored on a guess, never closed.
    assert _on_day(fake, day) == [] and second.get("status") != "undone", second


def test_k2_second_undo_after_lost_cancellation_does_not_claim_the_replacement_stays(
        store, today):
    """P3 text: on the second undo the guard READ the remote calendar and found
    the replacement gone, yet the answer says 'the session that took its place
    stays on the calendar' and there is no way left to put the old one back."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    _old, pid, _new = _swap(store, today, fake, day)
    fake.data["lose_cancel"] = True
    owner_undo(store, fake, pid, today=today)
    fake.data["lose_cancel"] = False
    second = owner_undo(store, fake, pid, today=today)
    assert _on_day(fake, day) == []
    assert "stays on the calendar" not in plan.describe_undo(second), plan.describe_undo(second)


# ── L. a restore claim of an uncertain upload crash ─────────────────────────

def test_l_crash_mid_upload_then_undo_names_the_day(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)

    class DiesOnUpload(FakeGarmin):
        def upload_workout(self, workout_json):
            super().upload_workout(workout_json)
            raise _Crash()

    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    with pytest.raises(_Crash):
        owner_apply(store, DiesOnUpload(), p["id"], today=today)
    assert _claims(store, p["id"]).get(0) == "sending"
    undo = owner_undo(store, FakeGarmin(), p["id"], today=today)
    assert day.isoformat() in str(undo.get("error")), undo
    assert plan.read(p["id"], store).get("status") != "undone"


# ── M. P2-04: before, during and after, for both adapter shapes ─────────────

def test_m_real_adapter_never_offers_undo_and_refuses_it(store, today, monkeypatch):
    seed_current_evidence(store, today)
    fake = FakeGarmin()
    p = plan.propose(store, "easy", duration_min=30, day=today + timedelta(days=2), today=today)
    owner_apply(store, fake, p["id"], today=today)
    import garminconnect
    monkeypatch.setattr(garmin, "adapter_class", lambda: garminconnect.Garmin)
    assert server._proposal_view(plan.read(p["id"], store))["can_undo"] is False

    class RealShape(FakeGarmin):
        conditional_unschedule_workout = None

    real_shape = RealShape(**fake.data)
    before = dict(fake.data["schedule"])
    out = owner_undo(store, real_shape, p["id"], today=today)
    assert "no safe way" in str(out.get("error")) and fake.data["schedule"] == before, out
    assert not [e for e in _events(store, p["id"]) if e["operation"] == "unschedule"]


# ── N. undo on the next day (context for 'past-day' probes) ─────────────────

def test_n_undo_is_impossible_the_day_after(store, today):
    """Informational: the sealed revision covers the day, so the owner's undo
    approval is refused from the next day on (pre-existing, not a fix
    regression). Past-day undo paths are therefore unreachable in practice."""
    seed_current_evidence(store, today)
    fake = FakeGarmin()
    p = plan.propose(store, "easy", duration_min=30, day=today + timedelta(days=3), today=today)
    owner_apply(store, fake, p["id"], today=today)
    tomorrow = today + timedelta(days=1)
    seed_current_evidence(store, tomorrow)
    assert owner_token(store, p["id"], "undo", today=tomorrow) is None


# ── round 2 probes ───────────────────────────────────────────────────────────

def test_o_crash_mid_restore_then_apply_puts_the_replacement_beside_it(store, today):
    """I1/I3, round 2: the put-back of O was filed and the process died before
    the proposal file was saved, so the file still says restored=None (not
    'unknown'). `_held_by_unclear_restore` reads only the file flag; the
    writer_event 'unknown' and the restore claim are not consulted. The card
    offers 'Put the remaining 1 on watch' and apply puts N back beside O."""
    fake, day, old_wid, pid = _crash_during_restore(store, today)
    after = plan.read(pid, store)
    view = server._proposal_view(after)
    out = owner_apply(store, fake, pid, today=today)
    diag = {"uncertain_days": after.get("uncertain_days"), "pending": view["pending"],
            "apply": {k: out.get(k) for k in ("status", "error", "warnings")},
            "calendar_day": _on_day(fake, day), "claims": _claims(store, pid)}
    # REQUIRED: no second session on the day while the put-back is unresolved.
    assert len(_on_day(fake, day)) == 1, _show(diag)


def test_p_cross_day_swap_unclear_restore_then_reapply(store, today):
    """I1/I3, round 2: a plain propose(day=D2, replaces=[entry on D1]) - the
    replaced entry and its replacement are on different days and a plain
    propose sets no `for_item`. The undo's put-back of O on D1 is unclear (it
    IS back); `_held_by_unclear_restore` (same day or for_item) misses the
    relation, so apply puts N on D2 again: the week holds O and N, the swap
    the athlete agreed to exactly once, twice."""
    seed_current_evidence(store, today)
    d1, d2 = today + timedelta(days=2), today + timedelta(days=3)
    fake = _Flaky()
    old = plan.propose(store, "easy", duration_min=40, day=d1, today=today)
    out = owner_apply(store, fake, old["id"], today=today)
    old_wid, old_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    swap = plan.propose(store, "easy", duration_min=30, day=d2, today=today, replaces=[old_sid])
    assert "for_item" not in swap["replaces"][0], swap["replaces"]
    out = owner_apply(store, fake, swap["id"], today=today)
    new_wid = out["items"][0]["workout_id"]
    assert _on_day(fake, d1) == [] and _on_day(fake, d2) == [new_wid]
    fake.data["lose_schedule"] = True
    undo = owner_undo(store, fake, swap["id"], today=today)
    fake.data["lose_schedule"] = False
    assert _on_day(fake, d1) == [old_wid] and _on_day(fake, d2) == []
    after = plan.read(swap["id"], store)
    assert after["replaces"][0]["restored"] == "unknown"
    pending = plan.pending_of(after, today)
    again = owner_apply(store, fake, swap["id"], today=today)
    diag = {"undo_uncertain": undo.get("uncertain_days"), "pending_of": pending,
            "apply": {k: again.get(k) for k in ("status", "error", "warnings")},
            "d1": _on_day(fake, d1), "d2": _on_day(fake, d2)}
    # REQUIRED: the replacement is not placed again while the session it
    # replaced may be back (wherever its day is).
    assert not (_on_day(fake, d1) == [old_wid] and _on_day(fake, d2) == [new_wid]), _show(diag)


def test_q_refused_then_confirmed_cancellation_closes_and_is_true(store, today):
    """Supersede rule (write_guard.uncertain_effects): a refused cancellation
    (event 'unknown') followed by a CONFIRMED conditional cancellation of the
    same schedule id. The conditional call only succeeds while that id still
    holds that workout, so after it nothing with that id remains; closing is
    allowed. Ground truth checked on the calendar."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    old_wid, pid, new_wid = _swap(store, today, fake, day)
    new_sid = plan.read(pid, store)["items"][0]["schedule_id"]
    fake.data["refuse_cancel"] = {new_sid}
    owner_undo(store, fake, pid, today=today)
    fake.data["refuse_cancel"] = set()
    second = owner_undo(store, fake, pid, today=today)
    assert _on_day(fake, day) == [old_wid]
    assert new_sid not in fake.data["schedule"]
    assert second["status"] == "undone", _show(second)


def test_r_lost_cancellation_answer_is_never_superseded_by_nothing(store, today):
    """Supersede rule, negative: an 'unknown' cancellation with no later
    confirmed one for the same id keeps the undo open - also after a third
    undo and a re-read through the view."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    _old, pid, _new = _swap(store, today, fake, day)
    fake.data["lose_cancel"] = True
    owner_undo(store, fake, pid, today=today)
    fake.data["lose_cancel"] = False
    owner_undo(store, fake, pid, today=today)
    third = owner_undo(store, fake, pid, today=today)
    view = server._proposal_view(plan.read(pid, store))
    assert third.get("status") != "undone" and view["status"] != "undone", third
    assert day.isoformat() in view["uncertain_days"], view


def test_s_uncertain_days_never_enter_the_sealed_intent(store, today):
    """_reconcile now attaches uncertain_days on every read and _finish saves
    it to the file: the sealed digest must not move, so the owner can still
    approve the next undo; and the file value is not trusted on read."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    _old, pid, _new = _swap(store, today, fake, day)
    fake.data["lose_cancel"] = True
    owner_undo(store, fake, pid, today=today)
    p = plan.read(pid, store)
    assert p.get("uncertain_days") and \
        write_guard._hash(write_guard.intent(p)) == p["authority"]["digest"]
    assert owner_token(store, pid, "undo", today=today) is not None
    # A file that says uncertain while the store says nothing is re-derived.
    raw = json.loads(plan._path(pid).read_text())
    assert raw.get("uncertain_days"), "persisted by _finish"


def test_t_reconcile_without_writer_tables(tmp_path):
    """_reconcile on a plain, uninitialised Store (no writer_events rows/table
    use) must not crash a read."""
    from runspector.store import Store
    s = Store(tmp_path / "plain.db")
    p = {"id": "p-20260610-120000-abcd", "items": [{"day": "2026-06-12", "spec": {}}],
         "replaces": []}
    assert plan._reconcile(s, p).get("uncertain_days") is None


def test_u_web_undo_reports_complete_only_when_closed(store, today, monkeypatch):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    _old, pid, _new = _swap(store, today, fake, day)
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: fake)
    fake.data["lose_cancel"] = True
    out, code = owner_click(_app(store), "undo", {"proposal_id": pid})
    assert code == 200 and out["complete"] is False, out
    assert day.isoformat() in out["proposal"]["uncertain_days"], out
