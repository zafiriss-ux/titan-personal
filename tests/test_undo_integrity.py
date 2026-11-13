"""Undo integrity (R1-01A audit of 335888c, P1-01..P1-03, P2-04).

Started as the role-A reproductions (tests/test_audit_repro_335888c.py); each
failed on 335888c. Kept as permanent regression tests. Nothing here talks to a
network: Garmin is `FakeGarmin`.

P1-01  an undo that cannot account for an entry that may be on the calendar
       (lost upload or scheduling answer) is not terminal and says which day
       to check in Garmin Connect.
P1-02  an undo never puts a session back that today's native decision or
       check-in would refuse: refused whole, up front; the schedule effect
       checks the workout actually put back.
P1-03  for every proposal (not only a "change"), nothing is put back while
       the session that replaced it may still be on the calendar.
P2-04  the card promises an undo only where the configured adapter can
       cancel safely - before the approval, after it, after a failure.

The card rendering for P2-04 is tested in web-tests/cards.test.mjs.
"""
from __future__ import annotations

import json
from datetime import timedelta

from conftest import FakeGarmin, owner_apply, owner_undo, seed_current_evidence
from runspector import plan, snapshot, tools, write_guard
from runspector.web import server


def _on_day(fake: FakeGarmin, day) -> list[int]:
    """Workout ids the fake Garmin calendar holds on `day`."""
    return sorted(int(s["workoutId"]) for s in fake.data.get("schedule", {}).values()
                  if s["date"] == day.isoformat())


def _writer_events(store, pid: str) -> list[dict]:
    with store._conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT seq, action, operation, outcome, evidence FROM writer_events "
            "WHERE proposal=? ORDER BY seq", (pid,))]


def _show(diag: dict) -> str:
    """The whole diagnosis in the failure message (a dict repr is cut)."""
    return json.dumps(diag, default=str, indent=1)


def _claims(store, pid: str) -> list[dict]:
    with store._conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM proposal_items WHERE proposal_id=?", (pid,))]


# ── P1-01 ────────────────────────────────────────────────────────────────────

class _LosesSecondScheduleAnswer(FakeGarmin):
    """Garmin files the 2nd calendar entry and the answer is lost on the way
    back: a read timeout, which does NOT prove nothing was created."""

    def schedule_workout(self, workout_id, date_str):
        res = super().schedule_workout(workout_id, date_str)
        self.data["schedule_calls"] = self.data.get("schedule_calls", 0) + 1
        if self.data["schedule_calls"] == 2:
            raise TimeoutError("read timed out")
        return res


def test_p1_01_undo_after_uncertain_schedule_is_not_terminal(store, today):
    seed_current_evidence(store, today)
    days = [today + timedelta(days=n) for n in (1, 2, 3)]
    p = plan.propose_change(store, [{"action": "add", "day": d.isoformat(), "kind": "easy",
                                     "minutes": 30} for d in days], today=today)
    assert len(p["items"]) == 3
    fake = _LosesSecondScheduleAnswer()
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied", out
    second = out["items"][1]
    assert second.get("schedule_unknown") is True and not second.get("schedule_id"), second
    lost_wid = int(second["workout_id"])
    assert _on_day(fake, days[1]) == [lost_wid], "precondition: the entry really is on Garmin"
    unknown_before = [e for e in _writer_events(store, p["id"])
                      if e["operation"] == "schedule" and e["outcome"] == "unknown"]
    assert len(unknown_before) == 1, _writer_events(store, p["id"])

    undo = owner_undo(store, fake, p["id"], today=today)
    after = plan.read(p["id"], store)
    text = plan.describe_undo(undo)

    # Ground truth: Garmin still holds the 2nd session (undo never touched it).
    still_there = _on_day(fake, days[1])
    diag = {"undo_status": undo.get("status"), "undone_at": undo.get("undone_at"),
            "file_status": after.get("status"), "calendar_day2": still_there,
            "events": _writer_events(store, p["id"]), "claims": _claims(store, p["id"]),
            "text": text, "item2_after": after["items"][1],
            "pending_of": plan.pending_of(after, today)}
    assert still_there == [lost_wid], _show(diag)
    # REQUIRED: an undo that cannot account for an entry that may be on the
    # calendar is not complete, so it is not terminal.
    assert undo.get("status") != "undone" and not undo.get("undone_at"), _show(diag)
    assert after.get("status") != "undone" and not after.get("undone_at"), _show(diag)
    assert "undone and closed" not in text, _show(diag)
    # ...and the possibly-placed session is still represented on the proposal.
    item = after["items"][1]
    assert item.get("schedule_unknown") or item.get("schedule_id"), _show(diag)


# ── P1-02 ────────────────────────────────────────────────────────────────────

def test_p1_02_undo_does_not_restore_hard_session_under_easy_only_decision(store, today):
    seed_current_evidence(store, today)
    assert snapshot.assemble(store, today=today)["decision_today"]["decision"] == "hard"
    fake = FakeGarmin()
    # (1) a threshold session approved and placed for TODAY through the app
    hard = plan.propose(store, "threshold", duration_min=45, day=today, today=today)
    out = owner_apply(store, fake, hard["id"], today=today)
    assert out["status"] == "applied", out
    hard_wid, hard_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    assert _on_day(fake, today) == [hard_wid]

    # (2) the athlete says sore: today's native decision becomes EASY
    said = tools.check_in(store, "sore")
    assert "sore" in said.lower(), said
    assert snapshot.assemble(store, today=today)["decision_today"]["decision"] == "easy"

    # (3) a valid replacement with an easy session, approved and applied
    easy = plan.propose(store, "easy", duration_min=30, day=today, today=today,
                        replaces=[hard_sid])
    out = owner_apply(store, fake, easy["id"], today=today)
    assert out["status"] == "applied", out
    easy_wid = out["items"][0]["workout_id"]
    assert _on_day(fake, today) == [easy_wid], fake.data["schedule"]
    assert snapshot.assemble(store, today=today)["decision_today"]["decision"] == "easy"

    # (4) undo while the easy-only restriction still holds
    undo = owner_undo(store, fake, easy["id"], today=today)
    diag = {"undo_status": undo.get("status"), "error": undo.get("error"),
            "undone": undo.get("undone"), "restored": undo.get("restored"),
            "calendar_today": _on_day(fake, today), "warnings": undo.get("warnings"),
            "events": [(e["operation"], e["outcome"]) for e in _writer_events(store, easy["id"])]}
    # REQUIRED: the hard workout does not go back on today's calendar.
    assert hard_wid not in _on_day(fake, today), _show(diag)


# ── P1-03 ────────────────────────────────────────────────────────────────────

class _CancelCanFail(FakeGarmin):
    def unschedule_workout(self, scheduled_workout_id):
        if self.data.get("refuse_cancel"):
            raise ConnectionRefusedError("garmin refused")
        super().unschedule_workout(scheduled_workout_id)


def test_p1_03_failed_cancellation_does_not_restore_old_beside_new(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _CancelCanFail()
    old = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    out = owner_apply(store, fake, old["id"], today=today)
    assert out["status"] == "applied", out
    old_wid, old_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]

    # A plain (non-"change") swap: propose(..., replaces=[schedule_id]).
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[old_sid])
    assert not swap.get("change") and [r["schedule_id"] for r in swap["replaces"]] == [old_sid]
    out = owner_apply(store, fake, swap["id"], today=today)
    assert out["status"] == "applied", out
    new_wid = out["items"][0]["workout_id"]
    assert _on_day(fake, day) == [new_wid], fake.data["schedule"]

    fake.data["refuse_cancel"] = True      # the NEW session will not come off
    undo = owner_undo(store, fake, swap["id"], today=today)
    diag = {"undo_status": undo.get("status"), "undone": undo.get("undone"),
            "restored": [r.get("workout_id") for r in undo.get("restored") or []],
            "calendar_day": _on_day(fake, day), "warnings": undo.get("warnings")}
    assert new_wid in _on_day(fake, day), diag      # the failed cancellation left it there
    # REQUIRED: the old session is not put back beside it.
    assert old_wid not in _on_day(fake, day), _show(diag)


# ── P2-04 ────────────────────────────────────────────────────────────────────

def test_p2_04_view_promises_no_undo_the_real_adapter_cannot_do(store, today, real_adapter):
    seed_current_evidence(store, today)
    p = plan.propose(store, "easy", duration_min=30, day=today + timedelta(days=2), today=today)
    assert p["status"] == "open" and not p.get("replaces")
    view = server._proposal_view(plan.read(p["id"], store))
    # REQUIRED: on a connection that cannot cancel safely, no undo is promised
    # before the approval either (today: can_undo is True for an unapplied one).
    assert view["can_undo"] is False, view


# ── P1-01, more ──────────────────────────────────────────────────────────────

def _claim_states(store, pid: str) -> dict[int, str]:
    return {c["item_index"]: c["state"] for c in _claims(store, pid)}


def test_p1_01_lost_schedule_answer_is_named_and_its_claim_kept(store, today):
    seed_current_evidence(store, today)
    days = [today + timedelta(days=n) for n in (1, 2, 3)]
    p = plan.propose_change(store, [{"action": "add", "day": d.isoformat(), "kind": "easy",
                                     "minutes": 30} for d in days], today=today)
    fake = _LosesSecondScheduleAnswer()
    out = owner_apply(store, fake, p["id"], today=today)
    lost_wid = int(out["items"][1]["workout_id"])
    undo = owner_undo(store, fake, p["id"], today=today)
    # The two confirmed placements came off; the uncertain one was not touched.
    assert undo["undone"] == 2 and undo["status"] == "applied", undo
    assert _on_day(fake, days[0]) == [] and _on_day(fake, days[2]) == []
    assert _on_day(fake, days[1]) == [lost_wid]
    assert undo["uncertain_days"] == [days[1].isoformat()], undo
    text = plan.describe_undo(undo)
    assert "NOT complete" in text and days[1].isoformat() in text and "Garmin Connect" in text
    # Nothing resolved or released: the scheduling claim stays unknown, the
    # writer event stays unknown, and no apply is offered for that day.
    assert _claim_states(store, p["id"])[plan.SCHEDULE_CLAIM_BASE - 1] == "unknown"
    assert [e["outcome"] for e in _writer_events(store, p["id"])
            if e["operation"] == "schedule"].count("unknown") == 1
    after = plan.read(p["id"], store)
    assert after["status"] == "applied" and not after.get("undone_at")
    assert plan.pending_of(after, today) == 2, "the two taken off may be applied again; not the third"
    # A second undo neither touches the day nor calls it done.
    again = owner_undo(store, fake, p["id"], today=today)
    assert again.get("status") != "undone" and days[1].isoformat() in again.get("error", ""), again
    assert _on_day(fake, days[1]) == [lost_wid]
    assert plan.read(p["id"], store)["status"] == "applied"


class _LosesUploadAnswer(FakeGarmin):
    """Garmin stores the 2nd workout and the answer is lost on the way back."""

    def upload_workout(self, workout_json):
        res = super().upload_workout(workout_json)
        self.data["upload_calls"] = self.data.get("upload_calls", 0) + 1
        if self.data["upload_calls"] == 2:
            raise TimeoutError("read timed out")
        return res


def test_p1_01_undo_after_uncertain_upload_is_not_terminal(store, today):
    seed_current_evidence(store, today)
    days = [today + timedelta(days=n) for n in (1, 2)]
    p = plan.propose_change(store, [{"action": "add", "day": d.isoformat(), "kind": "easy",
                                     "minutes": 30} for d in days], today=today)
    fake = _LosesUploadAnswer()
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied", out
    second = out["items"][1]
    assert second.get("upload_unknown") is True and not second.get("workout_id"), second
    assert len(fake.data["library"]) == 2, "precondition: Garmin did store it"
    assert _on_day(fake, days[0]) == [int(out["items"][0]["workout_id"])]

    undo = owner_undo(store, fake, p["id"], today=today)
    after = plan.read(p["id"], store)
    assert undo["undone"] == 1 and _on_day(fake, days[0]) == [], undo
    assert undo["status"] != "undone" and not undo.get("undone_at"), undo
    assert after["status"] == "applied" and not after.get("undone_at"), after
    assert days[1].isoformat() in undo["uncertain_days"], undo
    text = plan.describe_undo(undo)
    assert "undone and closed" not in text and "NOT complete" in text, text
    assert _claim_states(store, p["id"])[1] == "unknown", "the upload claim is kept"
    assert any(e["operation"] == "upload" and e["outcome"] == "unknown"
               for e in _writer_events(store, p["id"]))
    assert after["items"][1].get("upload_unknown") is True


# ── P1-02, more ──────────────────────────────────────────────────────────────

def _hard_today_replaced_by_easy(store, today, *, check_in: str | None):
    """A threshold run placed for today; then (optionally a check-in, then) an
    easy replacement for it, applied. Returns (fake, hard_wid, easy proposal, easy_wid)."""
    seed_current_evidence(store, today)
    fake = FakeGarmin()
    hard = plan.propose(store, "threshold", duration_min=45, day=today, today=today)
    out = owner_apply(store, fake, hard["id"], today=today)
    assert out["status"] == "applied", out
    hard_wid, hard_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    if check_in:
        tools.check_in(store, check_in)
    easy = plan.propose(store, "easy", duration_min=30, day=today, today=today, replaces=[hard_sid])
    out = owner_apply(store, fake, easy["id"], today=today)
    assert out["status"] == "applied", out
    easy_wid = out["items"][0]["workout_id"]
    assert _on_day(fake, today) == [easy_wid]
    return fake, hard_wid, easy, easy_wid


def test_p1_02_refused_up_front_leaves_the_easy_session_on_the_calendar(store, today):
    fake, hard_wid, easy, easy_wid = _hard_today_replaced_by_easy(store, today, check_in="sore")
    assert snapshot.assemble(store, today=today)["decision_today"]["decision"] == "easy"
    calendar = dict(fake.data["schedule"])
    events = _writer_events(store, easy["id"])
    undo = owner_undo(store, fake, easy["id"], today=today)
    assert "undo refused, nothing was changed" in undo.get("error", ""), undo
    assert "easy only" in undo["error"] or "check-in" in undo["error"], undo
    assert fake.data["schedule"] == calendar and _on_day(fake, today) == [easy_wid]
    assert _writer_events(store, easy["id"]) == events, "no effect was attempted"
    after = plan.read(easy["id"], store)
    assert after["status"] == "applied" and not after.get("undone_at")
    assert after["items"][0]["schedule_id"], "the easy session is still recorded as placed"
    assert plan.describe_undo(undo) == undo["error"]


def test_p1_02_the_schedule_effect_checks_the_restored_workout(store, today, monkeypatch):
    """Even with the up-front check missed, the effect refuses to put the hard
    workout back: it checks the workout being restored, not the easy items."""
    fake, hard_wid, easy, easy_wid = _hard_today_replaced_by_easy(store, today, check_in="sore")
    monkeypatch.setattr(write_guard, "restore_refusal", lambda *a, **k: None)
    undo = owner_undo(store, fake, easy["id"], today=today)
    assert hard_wid not in _on_day(fake, today), undo
    assert not undo.get("restored") and undo["status"] != "undone", undo
    assert not [e for e in _writer_events(store, easy["id"])
                if e["action"] == "undo" and e["operation"] == "schedule"], \
        "refused before any schedule request"


def test_p1_02_restore_under_a_hard_decision_puts_the_same_workout_back(store, today):
    fake, hard_wid, easy, easy_wid = _hard_today_replaced_by_easy(store, today, check_in=None)
    assert snapshot.assemble(store, today=today)["decision_today"]["decision"] == "hard"
    undo = owner_undo(store, fake, easy["id"], today=today)
    assert undo["status"] == "undone" and undo["undone"] == 1, undo
    assert [r["workout_id"] for r in undo["restored"]] == [hard_wid], undo
    assert _on_day(fake, today) == [hard_wid]
    (sid, entry), = [(k, v) for k, v in fake.data["schedule"].items() if v["date"] == today.isoformat()]
    assert entry["workoutId"] == hard_wid and undo["restored"][0]["schedule_id"] == sid
    confirmed = [json.loads(e["evidence"]) for e in _writer_events(store, easy["id"])
                 if e["action"] == "undo" and e["operation"] == "schedule"
                 and e["outcome"] == "confirmed"]
    assert confirmed == [{"workout_id": hard_wid, "day": today.isoformat(),
                          "provider_schedule_id": sid}], confirmed
    assert not [e for e in _writer_events(store, easy["id"]) if e["outcome"] == "unknown"]


def test_p1_02_restore_of_a_workout_of_unknown_kind_is_refused(store, today, monkeypatch):
    fake, hard_wid, easy, easy_wid = _hard_today_replaced_by_easy(store, today, check_in=None)
    monkeypatch.setattr(type(store), "workout_specs", lambda self: {})
    undo = owner_undo(store, fake, easy["id"], today=today)
    assert "undo refused" in undo.get("error", "") and "kind unknown" in undo["error"], undo
    assert _on_day(fake, today) == [easy_wid]
    assert plan.read(easy["id"], store)["status"] == "applied"


# ── P1-03, more ──────────────────────────────────────────────────────────────

def _plain_swap(store, today, fake, day):
    old = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    out = owner_apply(store, fake, old["id"], today=today)
    assert out["status"] == "applied", out
    old_wid, old_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[old_sid])
    assert not swap.get("change")
    return old_wid, swap


class _LosesScheduleAnswerOnRequest(FakeGarmin):
    def schedule_workout(self, workout_id, date_str):
        res = super().schedule_workout(workout_id, date_str)
        if self.data.get("lose_answer"):
            raise TimeoutError("read timed out")
        return res


def test_p1_03_new_session_of_unclear_outcome_blocks_the_restore(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _LosesScheduleAnswerOnRequest()
    old_wid, swap = _plain_swap(store, today, fake, day)
    fake.data["lose_answer"] = True
    out = owner_apply(store, fake, swap["id"], today=today)
    fake.data["lose_answer"] = False
    new = out["items"][0]
    assert new.get("schedule_unknown") and not new.get("schedule_id"), out
    new_wid = int(new["workout_id"])
    assert _on_day(fake, day) == [new_wid], "the old came off, the new is there unseen"

    undo = owner_undo(store, fake, swap["id"], today=today)
    assert _on_day(fake, day) == [new_wid], undo
    assert old_wid not in _on_day(fake, day)
    assert not undo.get("restored") and undo["status"] == "applied", undo
    assert any("is not put back" in w for w in undo["warnings"]), undo["warnings"]
    assert day.isoformat() in undo["uncertain_days"]
    after = plan.read(swap["id"], store)
    assert after["status"] == "applied" and after["replaces"][0]["removed"] is True
    assert not after["replaces"][0].get("restored")


class _RefusesOneCancel(FakeGarmin):
    def unschedule_workout(self, scheduled_workout_id):
        if int(scheduled_workout_id) in self.data.get("refuse", ()):
            raise ConnectionRefusedError("garmin refused")
        super().unschedule_workout(scheduled_workout_id)


def test_p1_03_partial_multi_item_undo_puts_nothing_back(store, today):
    seed_current_evidence(store, today)
    day, other = today + timedelta(days=2), today + timedelta(days=4)
    fake = _RefusesOneCancel()
    old = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    out = owner_apply(store, fake, old["id"], today=today)
    old_wid, old_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    p = plan.propose_change(store, [
        {"schedule_id": old_sid, "action": "change", "kind": "easy", "minutes": 30},
        {"action": "add", "day": other.isoformat(), "kind": "easy", "minutes": 30}], today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied", out
    changed = next(it for it in out["items"] if it["day"] == day.isoformat())
    added = next(it for it in out["items"] if it["day"] == other.isoformat())
    assert _on_day(fake, day) == [changed["workout_id"]]
    fake.data["refuse"] = {added["schedule_id"]}

    undo = owner_undo(store, fake, p["id"], today=today)
    assert undo["undone"] == 1 and not undo.get("restored"), undo
    assert _on_day(fake, day) == [], "the change came off, the old is not put back"
    assert _on_day(fake, other) == [added["workout_id"]], "the refused one stays"
    assert old_wid not in [s["workoutId"] for s in fake.data["schedule"].values()]
    assert undo["status"] == "applied" and plan.read(p["id"], store)["status"] == "applied"


def test_p1_03_confirmed_cancellation_then_restore_works(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = FakeGarmin()
    old_wid, swap = _plain_swap(store, today, fake, day)
    out = owner_apply(store, fake, swap["id"], today=today)
    new_wid = out["items"][0]["workout_id"]
    assert _on_day(fake, day) == [new_wid]
    undo = owner_undo(store, fake, swap["id"], today=today)
    assert undo["status"] == "undone" and undo["undone"] == 1, undo
    assert [r["workout_id"] for r in undo["restored"]] == [old_wid]
    assert _on_day(fake, day) == [old_wid]
    assert not [e for e in _writer_events(store, swap["id"]) if e["outcome"] == "unknown"]
    assert plan.read(swap["id"], store)["status"] == "undone"


def test_p1_03_restore_after_a_failed_then_confirmed_cancellation(store, today):
    """The first undo cannot take the new session off: nothing is put back.
    The second can: the old session goes back and the new one is gone. The
    first attempt's cancellation has no confirmed outcome in the writer log,
    so the undo still says so and is not closed (P1-01)."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _CancelCanFail()
    old_wid, swap = _plain_swap(store, today, fake, day)
    out = owner_apply(store, fake, swap["id"], today=today)
    new_wid = out["items"][0]["workout_id"]
    fake.data["refuse_cancel"] = True
    first = owner_undo(store, fake, swap["id"], today=today)
    assert _on_day(fake, day) == [new_wid] and not first.get("restored"), first
    fake.data["refuse_cancel"] = False
    second = owner_undo(store, fake, swap["id"], today=today)
    assert _on_day(fake, day) == [old_wid], second
    assert [r["workout_id"] for r in second["restored"]] == [old_wid]
    assert second["undone"] == 1 and second["status"] == "applied", second
    assert second["uncertain_days"] == [day.isoformat()]


# ── P2-04, more ──────────────────────────────────────────────────────────────

class _RefusesUpload(FakeGarmin):
    def upload_workout(self, workout_json):
        raise ConnectionRefusedError("garmin refused")


def test_p2_04_can_undo_is_the_adapter_capability_in_every_state(store, today, monkeypatch):
    import garminconnect

    from runspector import garmin
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)

    def views(pid):
        p = plan.read(pid, store)
        capable = server._proposal_view(p)["can_undo"]
        monkeypatch.setattr(garmin, "adapter_class", lambda: garminconnect.Garmin)
        try:
            real = server._proposal_view(p)["can_undo"]
        finally:
            monkeypatch.setattr(garmin, "adapter_class", lambda: FakeGarmin)
        return capable, real

    # A failed apply: Garmin refused the upload, nothing is on the calendar.
    f = plan.propose(store, "easy", duration_min=30, day=today + timedelta(days=3), today=today)
    down = _RefusesUpload()
    failed = owner_apply(store, down, f["id"], today=today)
    assert not down.data.get("schedule") and not down.data.get("library"), failed
    assert plan.read(f["id"], store)["status"] == "open"
    assert views(f["id"]) == (True, False), "after a failed apply"

    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    assert plan.read(p["id"], store)["status"] == "open"
    assert views(p["id"]) == (True, False), "before the approval"
    fake = FakeGarmin()
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied" and _on_day(fake, day) == [out["items"][0]["workout_id"]]
    assert views(p["id"]) == (True, False), "after the apply, and after a reload"

    undo = owner_undo(store, fake, p["id"], today=today)
    assert undo["status"] == "undone" and _on_day(fake, day) == [], undo
    assert views(p["id"]) == (True, False), "undone"
    assert server._proposal_view(plan.read(p["id"], store))["status"] == "undone"
