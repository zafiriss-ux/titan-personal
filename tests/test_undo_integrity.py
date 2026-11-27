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

import pytest

from conftest import FakeGarmin, owner_apply, owner_click, owner_undo, seed_current_evidence
from runspector import garmin, plan, snapshot, tools, write_guard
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
    # R1-01A R4-T2 (AJ-06; Owner directive: whole-operation preflight, zero
    # preventable cancellations): the uncertain session is known before the
    # first write, so the undo is refused WHOLE - it no longer takes the two
    # confirmed placements off (was: undone 2, "NOT complete"). Unchanged:
    # the uncertain one is not touched, its day is named, Garmin Connect is
    # pointed to, and nothing is terminal.
    assert not undo.get("undone") and undo["status"] == "applied", undo
    assert _on_day(fake, days[0]) != [] and _on_day(fake, days[2]) != []
    assert _on_day(fake, days[1]) == [lost_wid]
    assert undo["uncertain_days"] == [days[1].isoformat()], undo
    text = plan.describe_undo(undo)
    assert "nothing was changed" in text and days[1].isoformat() in text and "Garmin Connect" in text
    # Nothing resolved or released: the scheduling claim stays unknown, the
    # writer event stays unknown, and no apply is offered for that day.
    assert _claim_states(store, p["id"])[plan.SCHEDULE_CLAIM_BASE - 1] == "unknown"
    assert [e["outcome"] for e in _writer_events(store, p["id"])
            if e["operation"] == "schedule"].count("unknown") == 1
    after = plan.read(p["id"], store)
    assert after["status"] == "applied" and not after.get("undone_at")
    # R1-01A R4-T2: nothing was taken off, so nothing is pending (was 2).
    assert plan.pending_of(after, today) == 0, "nothing taken off; the third is not offered"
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
    # R1-01A R4-T2 (AJ-06; whole-operation preflight): the unknown upload is
    # known before the first write, so the undo is refused whole - the
    # confirmed session is no longer taken off (was: undone 1).
    assert not undo.get("undone") and _on_day(fake, days[0]) != [], undo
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
                          "expected_digest": garmin.content_digest(fake.get_workout_by_id(hard_wid)),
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
    but the LATER confirmed cancellation of the same calendar id supersedes
    it (R1-01A review D), so the second undo is complete and closed."""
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
    first_unknown = [e for e in _writer_events(store, swap["id"])
                     if e["operation"] == "unschedule" and e["outcome"] == "unknown"]
    later_ok = [e for e in _writer_events(store, swap["id"])
                if e["operation"] == "unschedule" and e["outcome"] == "confirmed"
                and e["seq"] > first_unknown[0]["seq"]]
    assert len(first_unknown) == 1 and len(later_ok) == 1, _writer_events(store, swap["id"])
    assert json.loads(first_unknown[0]["evidence"])["schedule_id"] == \
        json.loads(later_ok[0]["evidence"])["schedule_id"]
    assert second["undone"] == 1 and second["status"] == "undone", second
    assert not second.get("uncertain_days"), second
    assert plan.read(swap["id"], store)["status"] == "undone"


# ── P2-04, more ──────────────────────────────────────────────────────────────

class _RefusesUpload(FakeGarmin):
    def upload_workout(self, workout_json):
        raise ConnectionRefusedError("garmin refused")


def test_p2_04_can_undo_is_the_adapter_capability_in_every_state(store, today, monkeypatch):
    import garminconnect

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


# ── Review round 2 (adversarial review of 0a32d72 / b80daf2) ────────────────

class _Flaky(FakeGarmin):
    """`lose_schedule`: filed, the answer lost. `crash_schedule`: filed, then
    the process dies. `refuse_cancel`: refused. `lose_cancel`: removed, the
    answer lost. `push_fails`: the watch push refused."""

    def schedule_workout(self, workout_id, date_str):
        res = super().schedule_workout(workout_id, date_str)
        if self.data.get("crash_schedule"):
            raise _Crash()
        if self.data.get("lose_schedule"):
            raise TimeoutError("read timed out")
        return res

    def unschedule_workout(self, scheduled_workout_id):
        if self.data.get("refuse_cancel"):
            raise ConnectionRefusedError("garmin refused")
        super().unschedule_workout(scheduled_workout_id)
        if self.data.get("lose_cancel"):
            raise TimeoutError("read timed out")

    def push_workout_to_device(self, workout_id=None, device_id=None):
        if self.data.get("push_fails"):
            raise ConnectionRefusedError("watch is off")
        return super().push_workout_to_device(workout_id, device_id)


class _Crash(BaseException):
    """The process dies here (kill -9 stand-in)."""


def _applied_swap(store, today, fake, day):
    old_wid, swap = _plain_swap(store, today, fake, day)
    out = owner_apply(store, fake, swap["id"], today=today)
    assert out["status"] == "applied", out
    new_wid = out["items"][0]["workout_id"]
    assert _on_day(fake, day) == [new_wid]
    return old_wid, swap["id"], new_wid


def _web_app(store):
    a = server.App.__new__(server.App)
    a.store, a.demo, a.token = store, False, "test-owner-session"
    return a


def test_review_a_no_reapply_beside_an_uncertain_put_back(store, today):
    """The undo's put-back of the old session lost its answer (it IS back).
    Neither the card's count nor apply places the replacement again."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    old_wid, pid, new_wid = _applied_swap(store, today, fake, day)
    fake.data["lose_schedule"] = True
    undo = owner_undo(store, fake, pid, today=today)
    fake.data["lose_schedule"] = False
    assert undo["status"] == "applied" and _on_day(fake, day) == [old_wid], undo
    after = plan.read(pid, store)
    assert after["replaces"][0]["restored"] == "unknown"
    assert plan.pending_of(after, today) == 0
    assert server._proposal_view(after)["pending"] == 0
    events = _writer_events(store, pid)
    out = owner_apply(store, fake, pid, today=today)
    assert "nothing was written" in out.get("error", "") and day.isoformat() in out["error"], out
    assert "Garmin Connect" in out["error"]
    assert _on_day(fake, day) == [old_wid], "the replacement was not placed again"
    assert _writer_events(store, pid) == events, "no effect attempted"


def test_review_b_a_put_back_cut_off_by_a_crash_is_never_sent_again(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    old_wid, pid, _new = _applied_swap(store, today, fake, day)
    fake.data["crash_schedule"] = True
    with pytest.raises(_Crash):
        owner_undo(store, fake, pid, today=today)
    fake.data["crash_schedule"] = False
    assert _on_day(fake, day) == [old_wid], "precondition: put back before the crash"
    assert _claim_states(store, pid).get(plan.RESTORE_CLAIM_INDEX) == "sending"
    # Long after: the reaper (every apply runs it) frees only 'in_flight'; a
    # stale 'sending' becomes 'unknown', never free.
    with store._conn() as c:
        c.execute("UPDATE proposal_items SET claimed_at='2000-01-01T00:00:00+00:00'")
    store.reap_stale_claims()
    assert _claim_states(store, pid).get(plan.RESTORE_CLAIM_INDEX) == "unknown"
    again = owner_undo(store, fake, pid, today=today)
    assert _on_day(fake, day).count(old_wid) == 1, again
    assert again.get("status") != "undone" and day.isoformat() in (again.get("uncertain_days")
                                                                   or []), again
    assert not [e for e in _writer_events(store, pid) if e["action"] == "undo"
                and e["operation"] == "schedule" and e["outcome"] == "confirmed"]


def test_review_b_a_put_back_with_a_lost_answer_keeps_its_claim_unknown(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    old_wid, pid, _new = _applied_swap(store, today, fake, day)
    fake.data["lose_schedule"] = True
    owner_undo(store, fake, pid, today=today)
    fake.data["lose_schedule"] = False
    assert _claim_states(store, pid).get(plan.RESTORE_CLAIM_INDEX) == "unknown"
    store.reap_stale_claims(minutes=0)
    assert _claim_states(store, pid).get(plan.RESTORE_CLAIM_INDEX) == "unknown"
    assert _on_day(fake, day) == [old_wid]


def test_review_b_a_clean_put_back_leaves_no_claim_behind(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = FakeGarmin()
    old_wid, pid, _new = _applied_swap(store, today, fake, day)
    undo = owner_undo(store, fake, pid, today=today)
    assert undo["status"] == "undone" and _on_day(fake, day) == [old_wid], undo
    assert plan.RESTORE_CLAIM_INDEX not in _claim_states(store, pid)


def _lost_second_of(store, today, n, *, push_fails=False):
    seed_current_evidence(store, today)
    days = [today + timedelta(days=k) for k in range(1, n + 1)]
    p = plan.propose_change(store, [{"action": "add", "day": d.isoformat(), "kind": "easy",
                                     "minutes": 30 + 5 * k} for k, d in enumerate(days)],
                            today=today)
    fake = _LosesSecondScheduleAnswer(push_fails=push_fails)
    if push_fails:
        fake.push_workout_to_device = lambda *a, **k: (_ for _ in ()).throw(
            ConnectionRefusedError("watch is off"))
    owner_apply(store, fake, p["id"], today=today)
    return p["id"], days, fake


def test_review_c_web_undo_names_the_uncertain_day_and_is_not_complete(store, today, monkeypatch):
    pid, days, fake = _lost_second_of(store, today, 3)
    lost = _on_day(fake, days[1])
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: fake)
    app = _web_app(store)
    first, code = owner_click(app, "undo", {"proposal_id": pid})
    assert code == 200 and first["complete"] is False, first
    assert first["proposal"]["uncertain_days"] == [days[1].isoformat()], first
    assert "NOT complete" in first["result"]
    second, code = owner_click(app, "undo", {"proposal_id": pid})
    text = json.dumps(second)
    assert days[1].isoformat() in text, second
    assert "nothing of this proposal is on the calendar\"" not in text, second
    # R1-01A R4-T2 (AJ-06): refused whole - days[0] is no longer taken off.
    assert _on_day(fake, days[1]) == lost and _on_day(fake, days[0]) != []
    assert plan.read(pid, store)["status"] == "applied"


def test_review_c_web_undo_complete_is_ok_and_complete(store, today, monkeypatch):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = FakeGarmin()
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    owner_apply(store, fake, p["id"], today=today)
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: fake)
    out, code = owner_click(_web_app(store), "undo", {"proposal_id": p["id"]})
    assert code == 200 and out["ok"] is True and out["complete"] is True, out
    assert out["proposal"]["uncertain_days"] == [] and _on_day(fake, day) == []


def test_review_d_a_failed_watch_push_is_no_uncertain_day(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky(push_fails=True)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["items"][0]["pushed"] is False
    assert [e["outcome"] for e in _writer_events(store, p["id"])
            if e["operation"] == "device_push_request"] == ["unknown"]
    undo = owner_undo(store, fake, p["id"], today=today)
    assert undo["status"] == "undone" and not undo.get("uncertain_days"), undo
    assert _on_day(fake, day) == []


def test_review_d_a_lost_cancellation_answer_stays_uncertain(store, today):
    """An unknown unschedule with no LATER confirmed one of the same id stays
    uncertain: never resolved by the app (only a confirmed cancellation
    supersedes it)."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    _old, pid, _new = _applied_swap(store, today, fake, day)
    fake.data["lose_cancel"] = True
    first = owner_undo(store, fake, pid, today=today)
    fake.data["lose_cancel"] = False
    assert _on_day(fake, day) == [] and day.isoformat() in first["uncertain_days"], first
    second = owner_undo(store, fake, pid, today=today)
    assert _on_day(fake, day) == [] and second.get("status") != "undone", second
    assert day.isoformat() in (second.get("uncertain_days") or []), second
    text = plan.describe_undo(second)
    assert "stays on the calendar" not in text and "as far as this app can confirm" in text, text


def test_review_e_a_refused_put_back_says_a_new_approval_is_needed(store, today, monkeypatch):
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
    assert hard_wid not in _on_day(fake, today) and undo["status"] != "undone", undo
    assert not any("again to retry" in w for w in undo["warnings"]), undo["warnings"]
    assert any("new approval" in w and "Garmin Connect" in w for w in undo["warnings"])
    assert _claim_states(store, easy["id"]).get(plan.RESTORE_CLAIM_INDEX) is None, \
        "refused before any request: nothing uncertain, the claim goes back"


def test_review_j_the_card_and_strip_keep_an_incomplete_undo_in_view(store, today):
    pid, days, fake = _lost_second_of(store, today, 2)
    undo = owner_undo(store, fake, pid, today=today)
    # R1-01A R4-T2 (AJ-06): refused whole - the first day is no longer taken
    # off (was: off, pending 1). The card and the strip keep it in view.
    assert undo["status"] == "applied" and _on_day(fake, days[0]) != [], undo
    assert "nothing was changed" in undo["error"], undo
    view = server._proposal_view(plan.read(pid, store))
    assert view["uncertain_days"] == [days[1].isoformat()], view
    assert view["pending"] == 0, "nothing was taken off; the uncertain one is not offered"
    assert pid in [p["id"] for p in plan.changes_on_calendar(store)]
    # ...and closed once complete: no uncertain day, nothing in the strip.
    p2 = plan.propose_change(store, [{"action": "add", "day": (today + timedelta(days=5)).isoformat(),
                                      "kind": "easy", "minutes": 30}], today=today)
    clean = FakeGarmin()
    owner_apply(store, clean, p2["id"], today=today)
    assert owner_undo(store, clean, p2["id"], today=today)["status"] == "undone"
    assert "uncertain_days" not in plan.read(p2["id"], store)
    assert p2["id"] not in [p["id"] for p in plan.changes_on_calendar(store)]


# ── Review round 3: any unresolved put-back holds the replacement back ──────

class _LosesNthSchedule(FakeGarmin):
    """From `arm` on, the n-th schedule request is filed and its answer lost."""

    def schedule_workout(self, workout_id, date_str):
        res = super().schedule_workout(workout_id, date_str)
        if self.data.get("arm") is not None:
            self.data["seen"] = self.data.get("seen", 0) + 1
            if self.data["seen"] == self.data["arm"]:
                raise TimeoutError("read timed out")
        return res


def test_review_o_crash_before_the_file_is_saved_still_holds_the_replacement(store, today):
    """The put-back was sent and the process died before the proposal file was
    saved: the file says nothing; the restore claim and the writer log do."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Flaky()
    old_wid, pid, new_wid = _applied_swap(store, today, fake, day)
    fake.data["crash_schedule"] = True
    with pytest.raises(_Crash):
        owner_undo(store, fake, pid, today=today)
    fake.data["crash_schedule"] = False
    after = plan.read(pid, store)
    assert after["replaces"][0].get("restored") is None, "the file never heard of it"
    assert after.get("put_back_unresolved") is True
    assert plan.pending_of(after, today) == 0
    assert server._proposal_view(after)["pending"] == 0
    events = _writer_events(store, pid)
    out = owner_apply(store, fake, pid, today=today)
    assert "nothing was written" in out.get("error", "") and "Garmin Connect" in out["error"], out
    assert _on_day(fake, day) == [old_wid], "the replacement is not placed beside it"
    assert _writer_events(store, pid) == events, "no effect attempted"


def test_review_p_cross_day_plain_swap_holds_the_replacement(store, today):
    seed_current_evidence(store, today)
    d1, d2 = today + timedelta(days=2), today + timedelta(days=3)
    fake = _Flaky()
    old = plan.propose(store, "easy", duration_min=40, day=d1, today=today)
    out = owner_apply(store, fake, old["id"], today=today)
    old_wid, old_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    swap = plan.propose(store, "easy", duration_min=30, day=d2, today=today, replaces=[old_sid])
    assert swap["replaces"][0].get("for_item") is None
    out = owner_apply(store, fake, swap["id"], today=today)
    assert _on_day(fake, d1) == [] and _on_day(fake, d2) == [out["items"][0]["workout_id"]]
    fake.data["lose_schedule"] = True
    undo = owner_undo(store, fake, swap["id"], today=today)
    fake.data["lose_schedule"] = False
    assert undo["status"] == "applied" and _on_day(fake, d1) == [old_wid], undo
    after = plan.read(swap["id"], store)
    assert plan.pending_of(after, today) == 0
    again = owner_apply(store, fake, swap["id"], today=today)
    assert "nothing was written" in again.get("error", "") and d1.isoformat() in again["error"]
    assert _on_day(fake, d1) == [old_wid] and _on_day(fake, d2) == [], again


def test_review_an_unknown_put_back_claim_is_not_released_by_a_re_removal(store, today):
    """A change takes X and Y off; Garmin refuses Y (nothing happened, retry
    allowed). The undo puts X back and loses the answer (restore claim
    'unknown'). Applying again takes Y off - which used to release the
    restore claim whatever its state. It stays 'unknown', and the next undo
    sends no put-back while one is unresolved."""
    seed_current_evidence(store, today)
    d1, d2 = today + timedelta(days=2), today + timedelta(days=3)
    fake = _LosesNthSchedule()
    placed = {}
    for d in (d1, d2):
        o = plan.propose(store, "easy", duration_min=40, day=d, today=today)
        out = owner_apply(store, fake, o["id"], today=today)
        placed[d] = (out["items"][0]["workout_id"], out["items"][0]["schedule_id"])
    p = plan.propose_change(store, [{"schedule_id": placed[d1][1], "action": "remove"},
                                    {"schedule_id": placed[d2][1], "action": "remove"}],
                            today=today)
    refuse = _RefusesOneCancel(**fake.data)
    refuse.data["refuse"] = {placed[d2][1]}
    out = owner_apply(store, refuse, p["id"], today=today)
    assert _on_day(refuse, d1) == [] and _on_day(refuse, d2) == [placed[d2][0]], out
    lossy = _LosesNthSchedule(**refuse.data)
    lossy.data.update(arm=1, seen=0)
    undo = owner_undo(store, lossy, p["id"], today=today)
    lossy.data["arm"] = None
    assert _on_day(lossy, d1) == [placed[d1][0]], undo                # it IS back
    assert _claim_states(store, p["id"]).get(plan.RESTORE_CLAIM_INDEX) == "unknown"

    again = owner_apply(store, lossy, p["id"], today=today)
    assert _on_day(lossy, d2) == [], again                            # Y came off now
    assert _claim_states(store, p["id"]).get(plan.RESTORE_CLAIM_INDEX) == "unknown", \
        "the unresolved put-back claim is not released by the re-removal"

    before = [e for e in _writer_events(store, p["id"]) if e["action"] == "undo"
              and e["operation"] == "schedule"]
    last = owner_undo(store, lossy, p["id"], today=today)
    after = [e for e in _writer_events(store, p["id"]) if e["action"] == "undo"
             and e["operation"] == "schedule"]
    assert after == before, ("no put-back is sent while one is unresolved", last)
    assert _on_day(lossy, d1) == [placed[d1][0]] and _on_day(lossy, d2) == []
    assert last.get("status") != "undone"
