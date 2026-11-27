"""R3-01 / R3-02: the conditional cancellation's declared boolean contract.

`conditional_unschedule_workout` answers a bool. Exactly `True` is the only
answer that confirms a removal; exactly `False` is a decisive refusal; anything
else is ambiguous (`write_guard.AmbiguousOutcome`): the writer event stays
'unknown', nothing is marked removed, nothing is put back, the cancellation is
never sent again and the session that replaces the entry is not placed while
the entry may still be there (R3-02, also after a refusal).

Every test asserts the response, the double's calendar, the proposal file,
the claims, the writer ledger and what a following apply/undo does. Garmin is
always a double; nothing touches a network.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from conftest import FakeGarmin, owner_apply, owner_click, owner_undo, seed_current_evidence
from runspector import garmin, plan, write_guard
from runspector.store import Store


class _Crash(BaseException):
    """A process dying in the middle of the call (not an `Exception`)."""


_OBJ = object()
TRUTHY = [{"status": "unknown"}, {"success": True}, "true", "OK", 1, [1], _OBJ]
FALSY = [None, 0, "", [], {}]
# A stable id for the bare object(): its repr carries a memory address that
# changes every run, and the test inventory needs the same id each time.
AMBIGUOUS = [pytest.param(a, id="object-sentinel" if a is _OBJ else f"{type(a).__name__}-{a!r}"[:40])
             for a in TRUTHY + FALSY]


class _Cancel(FakeGarmin):
    """`mode` None: the double's exact-bool conditional cancellation.
    'keep' answers `answer` and removes nothing; 'remove' removes the entry
    (when it still holds the workout) and answers `answer`; 'crash' /
    'crash_remove' die in the call; 'refuse_conn' raises ConnectionRefusedError
    (nothing sent); 'timeout' removes nothing and loses the answer.
    `answers` ({schedule id: answer}) overrides per entry. Calls are counted."""

    def _n(self, k):
        c = self.data.setdefault("calls", {})
        c[k] = c.get(k, 0) + 1

    def conditional_unschedule_workout(self, scheduled_workout_id, workout_id):
        self._n("cancel")
        per = self.data.get("answers") or {}
        if int(scheduled_workout_id) in per:
            ans = per[int(scheduled_workout_id)]
            if ans is True:
                return super().conditional_unschedule_workout(scheduled_workout_id, workout_id)
            return ans
        mode = self.data.get("mode")
        if mode is None:
            return super().conditional_unschedule_workout(scheduled_workout_id, workout_id)
        if mode in ("remove", "crash_remove"):
            FakeGarmin.conditional_unschedule_workout(self, scheduled_workout_id, workout_id)
        if mode.startswith("crash"):
            raise _Crash()
        if mode == "refuse_conn":
            raise ConnectionRefusedError("refused")
        if mode == "timeout":
            raise TimeoutError("read timed out")
        return self.data["answer"]

    def get_scheduled_workouts(self, year, month):
        if self.data.pop("calendar_timeout_once", False):
            raise TimeoutError("read timed out")
        return super().get_scheduled_workouts(year, month)

    def upload_workout(self, workout_json):
        self._n("upload")
        return super().upload_workout(workout_json)

    def schedule_workout(self, workout_id, date_str):
        self._n("schedule")
        return super().schedule_workout(workout_id, date_str)

    def conditional_schedule_workout(self, workout_id, date_str, expected_digest):
        self._n("restore")
        return super().conditional_schedule_workout(workout_id, date_str, expected_digest)


def _calls(f, k):
    return f.data.get("calls", {}).get(k, 0)


def _on_day(f, day):
    return sorted(int(s["workoutId"]) for s in f.data.get("schedule", {}).values()
                  if s["date"] == day.isoformat())


def _events(store, pid, op="unschedule"):
    with store._conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT seq, action, operation, outcome, evidence FROM writer_events "
            "WHERE proposal=? AND operation=? ORDER BY seq", (pid, op))]
    for r in rows:
        r["evidence"] = json.loads(r["evidence"])
    return rows


def _claims(store, pid):
    with store._conn() as c:
        return {r["item_index"]: r["state"] for r in c.execute(
            "SELECT item_index, state FROM proposal_items WHERE proposal_id=?", (pid,))}


def _recon(store, wid, sid):
    """A placement queued for reconciliation; returns a reader of its state."""
    with store._conn() as c:
        c.execute("INSERT OR REPLACE INTO writer_reconciliation(workout_id,schedule_id,reason) "
                  "VALUES (?,?,'test')", (int(wid), int(sid)))

    def state():
        with store._conn() as c:
            return c.execute("SELECT state FROM writer_reconciliation WHERE workout_id=?",
                             (int(wid),)).fetchone()["state"]
    return state


def _place(store, today, fake, offset=2, minutes=40):
    """A valid easy session put on the calendar through the app."""
    if store.get_day(today) is None:
        seed_current_evidence(store, today)
    day = today + timedelta(days=offset)
    p = plan.propose(store, "easy", duration_min=minutes, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied", out
    return day, out["items"][0]["workout_id"], out["items"][0]["schedule_id"]


def _replacing(store, today, fake, *, change, offset=2):
    day, w1, sid1 = _place(store, today, fake, offset)
    if change:
        p = plan.propose_change(store, [{"schedule_id": sid1, "action": "change",
                                         "kind": "easy", "minutes": 30}], today=today)
    else:
        p = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    return day, w1, sid1, p["id"]


def _applied_change(store, today, fake):
    """W1 replaced by a 30-min session, with the exact-True cancellation."""
    day, w1, sid1, pid = _replacing(store, today, fake, change=True)
    out = owner_apply(store, fake, pid, today=today)
    assert out["status"] == "applied" and not out.get("error"), out
    it = out["items"][0]
    assert _on_day(fake, day) == [it["workout_id"]]
    fake.data["calls"] = {}      # counted from here: the undo's own calls
    return day, w1, pid, it["workout_id"], it["schedule_id"]


# ── the contract at its two boundaries ──────────────────────────────────────

def test_ambiguity_is_its_own_exception_and_never_a_no_op():
    assert not issubclass(write_guard.AmbiguousOutcome, write_guard.Denied)
    amb = write_guard.AmbiguousOutcome("x")
    assert plan._created_nothing(amb) is False
    # Nested either way: a refusal wrapping it, or it wrapping a refusal.
    for outer, inner in ((write_guard.Denied("refused"), amb),
                         (write_guard.AmbiguousOutcome("y"), write_guard.Denied("refused")),
                         (ConnectionRefusedError("refused"), amb)):
        outer.__cause__ = inner
        assert plan._created_nothing(outer) is False, (outer, inner)
    deep = write_guard.Denied("top")
    deep.__context__ = ValueError("mid")
    deep.__context__.__cause__ = write_guard.AmbiguousOutcome("bottom")
    assert plan._created_nothing(deep) is False
    assert plan._created_nothing(write_guard.Denied("refused")) is True, "a refusal stays decisive"


def test_the_effect_confirms_a_cancellation_only_with_an_explicit_acknowledgement(
        store, today, monkeypatch):
    """A wrapper that leaves the effect without recording `acknowledged`
    never gets a confirmed cancellation: the boundary itself refuses."""
    fake = _Cancel()
    day, w1, pid, new, sid = _applied_change(store, today, fake)
    state = _recon(store, new, sid)

    def lax(client, schedule_id):
        wid, remote = write_guard.owner_target(client, int(schedule_id))
        with write_guard.effect('unschedule', {'schedule_id': int(schedule_id),
                                               'workout_id': wid, 'remote': remote}):
            client.conditional_unschedule_workout(int(schedule_id), wid)   # answer ignored

    monkeypatch.setattr(garmin, "unschedule", lax)
    out = owner_undo(store, fake, pid, today=today)
    ev = [e for e in _events(store, pid) if e["action"] == "undo"]
    assert [e["outcome"] for e in ev] == ["unknown"], ev
    assert ev[0]["evidence"]["failure"] == {"class": "AmbiguousOutcome", "nothing_sent": False}
    assert out.get("status") != "undone" and day.isoformat() in out["uncertain_days"], out
    assert out["undone"] == 0 and out["restored"] == [] and _calls(fake, "restore") == 0
    assert state() == "operator_required", "no reconciliation claim without a confirmation"


# ── UNDO ────────────────────────────────────────────────────────────────────

def test_undo_exact_true_is_confirmed_complete_and_terminal(store, today):
    fake = _Cancel()
    day, w1, pid, new, sid = _applied_change(store, today, fake)
    state = _recon(store, new, sid)
    out = owner_undo(store, fake, pid, today=today)
    assert out["status"] == "undone" and out["undone"] == 1 and not out.get("uncertain_days"), out
    assert _on_day(fake, day) == [w1], "the old session is back, the new one gone"
    ev = [e for e in _events(store, pid) if e["action"] == "undo"]
    assert [e["outcome"] for e in ev] == ["confirmed"] and ev[0]["evidence"]["acknowledged"] is True
    assert state() == "Connect cancelled; device receipt unknown"
    p = plan.read(pid, store)
    assert p["status"] == "undone" and p["items"][0]["schedule_id"] is None
    assert p["replaces"][0]["restored"] is True
    assert (plan.SCHEDULE_CLAIM_BASE - 0) not in _claims(store, pid), "schedule claim released"
    n = _calls(fake, "cancel")
    again = owner_undo(store, fake, pid, today=today)
    assert "undone" in str(again.get("error")) and _calls(fake, "cancel") == n, again


def test_undo_exact_false_is_a_refusal_and_may_be_tried_again(store, today):
    fake = _Cancel()
    day, w1, pid, new, sid = _applied_change(store, today, fake)
    state = _recon(store, new, sid)
    fake.data.update(mode="keep", answer=False)
    out = owner_undo(store, fake, pid, today=today)
    assert out["undone"] == 0 and out["restored"] == [] and out.get("status") != "undone", out
    assert _on_day(fake, day) == [new], "nothing came off, nothing was put back"
    assert _calls(fake, "restore") == 0
    ev = [e for e in _events(store, pid) if e["action"] == "undo"]
    # Historical policy kept: a declined conditional cancellation stays 'unknown'.
    assert [e["outcome"] for e in ev] == ["unknown"]
    assert ev[0]["evidence"]["failure"] == {"class": "Denied", "nothing_sent": True}
    assert not write_guard.cancellation_unresolved(store, sid), "a proven no-op is settled"
    p = plan.read(pid, store)
    assert p["status"] == "applied" and p["items"][0]["schedule_id"] == sid
    assert _claims(store, pid).get(plan.SCHEDULE_CLAIM_BASE - 0) == "done", "claim kept"
    assert state() == "operator_required"
    # A refusal proves nothing changed: a new undo may send it again, and with
    # a yes it completes (the later confirmed cancellation supersedes it).
    fake.data["mode"] = None
    out = owner_undo(store, fake, pid, today=today)
    assert _calls(fake, "cancel") == 2 and out["status"] == "undone", out
    assert _on_day(fake, day) == [w1] and not out.get("uncertain_days")


@pytest.mark.parametrize("removes", [False, True], ids=["kept", "removed-anyway"])
@pytest.mark.parametrize("answer", AMBIGUOUS)
def test_undo_ambiguous_answer_is_unknown_never_complete_never_resent(store, today, answer,
                                                                       removes):
    fake = _Cancel()
    day, w1, pid, new, sid = _applied_change(store, today, fake)
    state = _recon(store, new, sid)
    fake.data.update(mode="remove" if removes else "keep", answer=answer)
    out = owner_undo(store, fake, pid, today=today)
    # The response: nothing confirmed off, nothing put back, day named.
    assert out["undone"] == 0 and out["restored"] == [], out
    assert out.get("status") != "undone" and out["uncertain_days"] == [day.isoformat()], out
    assert "NOT complete" in plan.describe_undo(out)
    # The calendar: the old session is NOT put back beside (or instead of) it.
    assert _on_day(fake, day) == ([] if removes else [new]), fake.data["schedule"]
    assert _calls(fake, "restore") == 0
    # The ledger: one unknown event, sanitised evidence, nothing confirmed.
    ev = [e for e in _events(store, pid) if e["action"] == "undo"]
    assert [e["outcome"] for e in ev] == ["unknown"], ev
    assert ev[0]["evidence"]["answer_type"] == type(answer).__name__
    assert ev[0]["evidence"]["failure"] == {"class": "AmbiguousOutcome", "nothing_sent": False}
    assert "acknowledged" not in ev[0]["evidence"]
    raw = json.dumps(ev[0]["evidence"])
    assert "status" not in raw and "success" not in raw and "OK" not in raw, raw
    assert write_guard.cancellation_unresolved(store, sid)
    assert state() == "operator_required"
    # The file and the claims: still placed as far as the app knows.
    p = plan.read(pid, store)
    assert p["status"] == "applied" and p["items"][0]["schedule_id"] == sid
    assert p["replaces"][0]["removed"] is True and not p["replaces"][0].get("restored")
    assert _claims(store, pid).get(plan.SCHEDULE_CLAIM_BASE - 0) == "done"
    # A second undo, even with an honest provider now: not sent again, still
    # not complete, still nothing put back.
    fake.data.update(mode=None)
    again = owner_undo(store, fake, pid, today=today)
    assert _calls(fake, "cancel") == 1 and _calls(fake, "restore") == 0, again
    assert again.get("status") != "undone" and again["uncertain_days"] == [day.isoformat()]
    assert len(_events(store, pid)) == len(ev) + 1, "no new cancellation event"
    assert plan.read(pid, store)["status"] == "applied"


def test_undo_route_reports_an_ambiguous_cancellation_truthfully(store, today, monkeypatch):
    from runspector.web import server

    fake = _Cancel()
    day, w1, pid, new, sid = _applied_change(store, today, fake)
    fake.data.update(mode="keep", answer={"status": "unknown"})
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: fake)
    monkeypatch.setattr(plan.paths, "today", lambda: today)
    app = server.App.__new__(server.App)
    app.store, app.demo, app.token = store, False, "test-owner-session"
    out, code = owner_click(app, "undo", {"proposal_id": pid})
    assert code == 200 and out["complete"] is False and out["undone"] == 0, out
    assert out["proposal"]["uncertain_days"] == [day.isoformat()], out
    assert "NOT complete" in out["result"]
    assert _on_day(fake, day) == [new]


def test_undo_crash_in_the_call_survives_a_restart_and_is_not_resent(store, today):
    fake = _Cancel()
    day, w1, pid, new, sid = _applied_change(store, today, fake)
    fake.data.update(mode="crash_remove")
    with pytest.raises(_Crash):
        owner_undo(store, fake, pid, today=today)
    fresh = Store(store.path)
    ev = [e for e in _events(fresh, pid) if e["action"] == "undo"]
    assert [e["outcome"] for e in ev] == ["unknown"]
    assert ev[0]["evidence"]["failure"] == {"class": "_Crash", "nothing_sent": False}
    fake.data.update(mode=None)
    out = owner_undo(fresh, fake, pid, today=today)
    assert _calls(fake, "cancel") == 1 and _calls(fake, "restore") == 0, out
    assert out.get("status") != "undone" and out["uncertain_days"] == [day.isoformat()]


def test_a_process_that_died_mid_call_leaves_an_unresolved_cancellation(store, today):
    """No failure recorded at all (the process died before the effect could
    write one): still unresolved, never re-sent."""
    fake = _Cancel()
    day, w1, pid, new, sid = _applied_change(store, today, fake)
    fake.data.update(mode="crash")
    with pytest.raises(_Crash):
        owner_undo(store, fake, pid, today=today)
    with store._conn() as c:
        row = c.execute("SELECT seq, evidence FROM writer_events WHERE proposal=? AND "
                        "operation='unschedule' AND action='undo'", (pid,)).fetchone()
        ev = json.loads(row["evidence"])
        ev.pop("failure")
        c.execute("UPDATE writer_events SET evidence=? WHERE seq=?", (json.dumps(ev), row["seq"]))
    fresh = Store(store.path)
    assert write_guard.cancellation_unresolved(fresh, sid)
    fake.data.update(mode=None)
    owner_undo(fresh, fake, pid, today=today)
    assert _calls(fake, "cancel") == 1 and _on_day(fake, day) == [new]


# ── APPLY ───────────────────────────────────────────────────────────────────

def test_apply_exact_true_removes_and_places(store, today):
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=False)
    state = _recon(store, w1, sid1)
    out = owner_apply(store, fake, pid, today=today)
    assert out["status"] == "applied" and not out.get("error"), out
    assert _on_day(fake, day) == [out["items"][0]["workout_id"]]
    ev = _events(store, pid)
    assert [e["outcome"] for e in ev] == ["confirmed"] and ev[0]["evidence"]["acknowledged"] is True
    assert state() == "Connect cancelled; device receipt unknown"
    r = plan.read(pid, store)["replaces"][0]
    assert r["removed"] is True and not r.get("unclear") and not r.get("cancel_unresolved")


@pytest.mark.parametrize("change", [True, False], ids=["change", "swap"])
def test_apply_exact_false_holds_the_replacement_and_retries(store, today, change):
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=change)
    up, sc = _calls(fake, "upload"), _calls(fake, "schedule")
    state = _recon(store, w1, sid1)
    fake.data.update(mode="keep", answer=False)
    out = owner_apply(store, fake, pid, today=today)
    assert _on_day(fake, day) == [w1], "the old entry stays - alone"
    assert (_calls(fake, "upload"), _calls(fake, "schedule")) == (up, sc), "replacement waits"
    assert not any("both are on the calendar" in w for w in out["warnings"]), out["warnings"]
    assert any("waits" in w for w in out["warnings"]) and \
        any("is not put on Garmin" in w for w in out["warnings"]), out["warnings"]
    p = plan.read(pid, store)
    r = p["replaces"][0]
    assert r["removed"] is None and not r.get("unclear") and not r.get("cancel_unresolved"), r
    assert p["status"] == "open" and not p["items"][0].get("workout_id")
    assert plan.retry_of(p) == 1 and plan.pending_of(p, today) == 1
    assert plan.REPLACES_CLAIM_INDEX not in _claims(store, pid), "claim back for the retry"
    ev = _events(store, pid)
    assert [e["outcome"] for e in ev] == ["unknown"]
    assert ev[0]["evidence"]["failure"]["nothing_sent"] is True
    assert state() == "operator_required"
    # Retried with a yes: the entry comes off, THEN the replacement goes up.
    fake.data["mode"] = None
    out = owner_apply(store, fake, pid, today=today)
    assert _calls(fake, "cancel") == 2 and out["status"] == "applied", out
    assert _on_day(fake, day) == [out["items"][0]["workout_id"]]
    assert plan.read(pid, store)["replaces"][0]["removed"] is True


@pytest.mark.parametrize("change", [True, False], ids=["change", "swap"])
@pytest.mark.parametrize("answer", AMBIGUOUS)
def test_apply_ambiguous_answer_is_not_a_removal_and_holds_the_replacement(store, today,
                                                                           answer, change):
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=change)
    up, sc = _calls(fake, "upload"), _calls(fake, "schedule")
    state = _recon(store, w1, sid1)
    fake.data.update(mode="keep", answer=answer)
    out = owner_apply(store, fake, pid, today=today)
    assert out.get("error") and "not complete" in out["error"], out
    assert out["uncertain_days"] == [day.isoformat()], out
    assert _on_day(fake, day) == [w1]
    assert (_calls(fake, "upload"), _calls(fake, "schedule")) == (up, sc)
    p = plan.read(pid, store)
    r = p["replaces"][0]
    assert r["removed"] is None and r["unclear"] is True and r["cancel_unresolved"] is True, r
    assert not p["items"][0].get("workout_id") and plan.retry_of(p) == 0
    assert plan.REPLACES_CLAIM_INDEX not in _claims(store, pid)
    ev = _events(store, pid)
    assert [e["outcome"] for e in ev] == ["unknown"]
    assert ev[0]["evidence"]["answer_type"] == type(answer).__name__
    assert state() == "operator_required"
    # Applied again with an honest provider: nothing re-sent, nothing placed.
    fake.data.update(mode=None)
    again = owner_apply(store, fake, pid, today=today)
    assert _calls(fake, "cancel") == 1, again
    assert (_calls(fake, "upload"), _calls(fake, "schedule")) == (up, sc)
    assert _on_day(fake, day) == [w1] and len(_events(store, pid)) == 1
    assert plan.read(pid, store)["replaces"][0]["removed"] is None


@pytest.mark.parametrize("answer", [{"status": "unknown"}, 1, None])
def test_apply_ambiguous_answer_after_a_real_removal_is_not_inferred_off(store, today, answer):
    """Garmin did take the entry off but answered ambiguously. A complete
    fresh calendar read on the next apply shows the day empty - not proof of
    WHO took it off: no removal recorded, nothing placed, nothing re-sent."""
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=True)
    up = _calls(fake, "upload")
    fake.data.update(mode="remove", answer=answer)
    owner_apply(store, fake, pid, today=today)
    assert _on_day(fake, day) == []
    out = owner_apply(store, fake, pid, today=today)
    assert _on_day(fake, day) == [] and _calls(fake, "upload") == up, out
    assert _calls(fake, "cancel") == 1
    r = plan.read(pid, store)["replaces"][0]
    assert r["removed"] is None and r["cancel_unresolved"] is True
    assert [e["outcome"] for e in _events(store, pid)] == ["unknown"]
    assert out["uncertain_days"] == [day.isoformat()]
    # ...and undo puts nothing back on the strength of it.
    undo = owner_undo(store, fake, pid, today=today)
    assert _calls(fake, "restore") == 0 and _on_day(fake, day) == [], undo


@pytest.mark.parametrize("mode,unresolved", [("timeout", True), ("refuse_conn", False)])
def test_apply_failed_cancellation_holds_the_replacement(store, today, mode, unresolved):
    """A lost answer (timeout) is unresolved: held, not re-sent. A connection
    never made proves nothing was sent: held, and retried by the next apply."""
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=False)
    up = _calls(fake, "upload")
    fake.data.update(mode=mode)
    owner_apply(store, fake, pid, today=today)
    assert _on_day(fake, day) == [w1] and _calls(fake, "upload") == up
    r = plan.read(pid, store)["replaces"][0]
    assert r["removed"] is None and bool(r.get("cancel_unresolved")) is unresolved
    fake.data.update(mode=None)
    owner_apply(store, fake, pid, today=today)
    if unresolved:
        assert _calls(fake, "cancel") == 1 and _on_day(fake, day) == [w1]
        assert _calls(fake, "upload") == up
    else:
        assert _calls(fake, "cancel") == 2 and _calls(fake, "upload") == up + 1
        assert len(_on_day(fake, day)) == 1 and w1 not in _on_day(fake, day)


def test_multi_day_change_places_only_the_confirmed_days_replacement(store, today):
    fake = _Cancel()
    day_a, wa, sa = _place(store, today, fake, 2)
    day_b, wb, sb = _place(store, today, fake, 4)
    p = plan.propose_change(store, [
        {"schedule_id": sa, "action": "change", "kind": "easy", "minutes": 30},
        {"schedule_id": sb, "action": "change", "kind": "easy", "minutes": 25}], today=today)
    fake.data["answers"] = {sa: True, sb: {"status": "unknown"}}
    out = owner_apply(store, fake, p["id"], today=today)
    by_day = {it["day"]: it for it in plan.read(p["id"], store)["items"]}
    assert by_day[day_a.isoformat()].get("schedule_id"), "confirmed day: replacement placed"
    assert not by_day[day_b.isoformat()].get("workout_id"), "ambiguous day: held"
    assert _on_day(fake, day_a) == [by_day[day_a.isoformat()]["workout_id"]]
    assert _on_day(fake, day_b) == [wb]
    rs = {r["schedule_id"]: r for r in plan.read(p["id"], store)["replaces"]}
    assert rs[sa]["removed"] is True and rs[sb]["removed"] is None
    assert out["uncertain_days"] == [day_b.isoformat()]
    assert sorted(e["outcome"] for e in _events(store, p["id"])) == ["confirmed", "unknown"]


def test_same_day_addition_waits_for_the_removal_it_replaces(store, today):
    """A removal and an addition on the same day are a replacement too."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [
        {"schedule_id": sid1, "action": "remove"},
        {"action": "add", "day": day.isoformat(), "kind": "easy", "minutes": 30}], today=today)
    up = _calls(fake, "upload")
    fake.data.update(mode="keep", answer="OK")
    owner_apply(store, fake, p["id"], today=today)
    assert _calls(fake, "upload") == up and _on_day(fake, day) == [w1]


def test_an_independent_addition_still_goes_up(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    other = today + timedelta(days=5)
    p = plan.propose_change(store, [
        {"schedule_id": sid1, "action": "change", "kind": "easy", "minutes": 30},
        {"action": "add", "day": other.isoformat(), "kind": "easy", "minutes": 30}], today=today)
    fake.data.update(mode="keep", answer={"status": "unknown"})
    out = owner_apply(store, fake, p["id"], today=today)
    items = {it["day"]: it for it in plan.read(p["id"], store)["items"]}
    assert items[other.isoformat()].get("schedule_id"), "unrelated day placed"
    assert not items[day.isoformat()].get("workout_id"), "the replacement waits"
    assert _on_day(fake, day) == [w1] and len(_on_day(fake, other)) == 1, out


def test_apply_crash_in_the_call_survives_a_restart_and_is_not_resent(store, today):
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=False)
    up = _calls(fake, "upload")
    fake.data.update(mode="crash_remove")
    with pytest.raises(_Crash):
        owner_apply(store, fake, pid, today=today)
    fresh = Store(store.path)
    ev = _events(fresh, pid)
    assert [e["outcome"] for e in ev] == ["unknown"] and ev[0]["evidence"]["failure"]["class"] == "_Crash"
    fake.data.update(mode=None)
    out = owner_apply(fresh, fake, pid, today=today)          # claim still held: not touched
    assert _calls(fake, "cancel") == 1 and _calls(fake, "upload") == up, out
    fresh.reap_stale_claims(minutes=-1)                       # even once the claim is reaped
    assert plan.REPLACES_CLAIM_INDEX not in _claims(fresh, pid)
    out = owner_apply(fresh, fake, pid, today=today)
    assert _calls(fake, "cancel") == 1 and _calls(fake, "upload") == up, out
    assert plan.read(pid, fresh)["replaces"][0]["cancel_unresolved"] is True
    assert out["uncertain_days"] == [day.isoformat()]


def test_an_entry_gone_without_any_cancellation_sent_is_not_this_apps_removal(store, today):
    """Unclear, but no cancellation ever went out (the guard's own calendar
    read timed out first), then the athlete deleted the entry in Connect. A
    fresh read shows the day empty: the replacement may go up (nothing to
    double), but the entry is not recorded as removed by this app, so undo
    never puts back a session the athlete deleted."""
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=True)
    up = _calls(fake, "upload")
    fake.data["calendar_timeout_once"] = True
    owner_apply(store, fake, pid, today=today)
    assert _calls(fake, "cancel") == 0 and _events(store, pid) == []
    r = plan.read(pid, store)["replaces"][0]
    assert r["removed"] is None and r["unclear"] is True and not r.get("cancel_unresolved")
    assert _calls(fake, "upload") == up and _on_day(fake, day) == [w1]
    fake.data["schedule"].pop(int(sid1))                      # the athlete, in Connect
    out = owner_apply(store, fake, pid, today=today)
    r = plan.read(pid, store)["replaces"][0]
    assert r["removed"] is False and not r.get("unclear"), (r, out.get("warnings"))
    # R1-01A R4-01 (Owner directive, positive evidence): gone WITHOUT this app's
    # confirmed cancellation is not the approved replacement - the session is
    # refused, a new change is needed (was: uploaded and placed on the day).
    assert _calls(fake, "cancel") == 0 and _calls(fake, "upload") == up
    assert _on_day(fake, day) == [] and out["error"].startswith("not complete"), out
    assert plan.read(pid, store)["items"][0]["held_by"][0]["state"] == plan.NOT_REMOVED
    undo = owner_undo(store, fake, pid, today=today)
    assert _calls(fake, "restore") == 0 and _on_day(fake, day) == [], undo
    assert "nothing of this proposal is on the calendar" in undo["error"], undo


# ── R3 review F1: a CONFIRMED cancellation survives a crash before the save ─

def test_apply_crash_after_a_confirmed_cancellation_is_replayed_from_the_ledger(
        store, today, monkeypatch):
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=False)
    real = plan._after_removal

    def die(*a, **k):
        raise _Crash()
    monkeypatch.setattr(plan, "_after_removal", die)
    with pytest.raises(_Crash):
        owner_apply(store, fake, pid, today=today)
    monkeypatch.setattr(plan, "_after_removal", real)
    assert _on_day(fake, day) == [] and [e["outcome"] for e in _events(store, pid)] == ["confirmed"]
    fresh = Store(store.path)
    r = plan.read(pid, fresh)["replaces"][0]
    assert r["removed"] is True and not r.get("cancel_unresolved"), r
    assert {w["workout_id"]: w["schedule_id"] for w in fresh.own_workouts()}[w1] is None
    assert plan.read(pid, fresh)["replaces"][0] == r, "idempotent"
    fresh.reap_stale_claims(minutes=-1)
    out = owner_apply(fresh, fake, pid, today=today)
    assert _calls(fake, "cancel") == 1, "never sent again"
    assert not any("still on the calendar" in w for w in out["warnings"]), out["warnings"]
    new = out["items"][0]["workout_id"]
    assert out["status"] == "applied" and _on_day(fake, day) == [new], out
    undo = owner_undo(fresh, fake, pid, today=today)
    assert undo["status"] == "undone" and _on_day(fake, day) == [w1], undo
    # A later state is never overridden: the entry is back under a new id.
    r = plan.read(pid, fresh)["replaces"][0]
    assert r["restored"] is True and r["removed"] is None and r["schedule_id"] != sid1, r


def test_undo_crash_after_a_confirmed_cancellation_is_replayed_from_the_ledger(
        store, today, monkeypatch):
    fake = _Cancel()
    day, w1, pid, new, sid = _applied_change(store, today, fake)
    real = Store.record_workout

    def die(self, wid, **kw):
        if kw.get("schedule_id", 1) is None and int(wid) == int(new):
            raise _Crash()
        return real(self, wid, **kw)
    monkeypatch.setattr(Store, "record_workout", die)
    with pytest.raises(_Crash):
        owner_undo(store, fake, pid, today=today)
    monkeypatch.setattr(Store, "record_workout", real)
    assert _on_day(fake, day) == []
    fresh = Store(store.path)
    p = plan.read(pid, fresh)
    assert p["items"][0]["schedule_id"] is None, p["items"][0]
    assert (plan.SCHEDULE_CLAIM_BASE - 0) not in _claims(fresh, pid), "claim released"
    out = owner_undo(fresh, fake, pid, today=today)
    assert _calls(fake, "cancel") == 1, "never sent again"
    assert not any("could not take it off" in w for w in out["warnings"]), out["warnings"]
    assert out["status"] == "undone" and _on_day(fake, day) == [w1], out


def test_an_unconfirmed_cancellation_is_never_replayed(store, today):
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=False)
    fake.data.update(mode="remove", answer={"status": "unknown"})
    owner_apply(store, fake, pid, today=today)
    r = plan.read(pid, Store(store.path))["replaces"][0]
    assert r["removed"] is None and r["cancel_unresolved"] is True


# ── R3 review F2/F3/Q9: what the athlete is told ────────────────────────────

@pytest.mark.parametrize("answer", [None, 1, {"status": "unknown"}], ids=repr)
def test_removal_only_unsettled_is_never_said_as_nothing(store, today, monkeypatch, answer):
    from runspector.web import server

    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    fake.data.update(mode="remove", answer=answer)
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: fake)
    monkeypatch.setattr(plan.paths, "today", lambda: today)
    app = server.App.__new__(server.App)
    app.store, app.demo, app.token = store, False, "test-owner-session"
    out, code = owner_click(app, "apply", {"proposal_id": p["id"]})
    assert code == 200 and out["ok"] is False, (code, out)
    assert "nothing" not in out["error"] and "unclear whether it came off" in out["error"], out
    assert out["proposal"]["uncertain_days"] == [day.isoformat()]


def test_undo_never_tells_the_athlete_to_remove_the_session_it_keeps(store, today):
    fake = _Cancel()
    day, w1, sid1, pid = _replacing(store, today, fake, change=True)
    fake.data.update(mode="keep", answer=None)
    owner_apply(store, fake, pid, today=today)
    out = owner_undo(store, fake, pid, today=today)
    assert out.get("status") != "undone" and out["uncertain_days"] == [day.isoformat()]
    assert out["uncertain_cancel_days"] == [day.isoformat()] and out["uncertain_place_days"] == []
    text = out["error"] + plan.describe_undo(out)
    assert "take it off" not in text and "do not remove it" in text, text
    assert _on_day(fake, day) == [w1]


def test_undo_of_a_placed_session_still_says_take_it_off_and_not_answer_lost(store, today):
    """A placement whose cancellation is unsettled still asks the athlete to
    take it off; a declined one is never called a lost answer (Q9)."""
    fake = _Cancel()
    day, w1, pid, new, sid = _applied_change(store, today, fake)
    fake.data.update(mode="keep", answer=False)
    out = owner_undo(store, fake, pid, today=today)
    assert not any("answer was lost" in w for w in out["warnings"]), out["warnings"]
    assert out["uncertain_place_days"] == [day.isoformat()] and out["uncertain_cancel_days"] == []
    assert "take it off there" in plan.describe_undo(out)
    assert _on_day(fake, day) == [new]
