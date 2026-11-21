"""Provider receipts and restored content (audit round 2, R2-01 and R2-02).

Permanent regression tests. Nothing here talks to a network: Garmin is
`FakeGarmin` (or a subclass that changes one answer).

R2-01  a schedule or upload is confirmed only with the provider's valid
       identifier of what it created (`write_guard.effect`). An answer
       without one - missing, None, 'abc', True, -5, 0, {}, a non-dict -
       leaves the writer event 'unknown' and raises `IncompleteReceipt`,
       which never proves that nothing happened: the claim stays unknown,
       the day is named, the proposal never closes 'undone'.
R2-02  an undo puts a replaced workout back only if it is still exactly the
       approved session (read back, same workout id, `garmin.verify` clean),
       checked BEFORE anything is taken off, and only through the adapter's
       atomic conditional scheduling bound to the verified content digest
       (`garmin.restore_schedule`). Without that capability the undo is
       refused up front. A refusal never takes the replacement off.

Each test asserts the whole observable state: the response, the proposal
status, the fake calendar, the writer events and the claims.
"""
from __future__ import annotations

import copy
import json
from datetime import timedelta

import pytest

from conftest import FakeGarmin, owner_apply, owner_token, owner_undo, seed_current_evidence
from runspector import garmin, plan, planning, snapshot, tools, write_guard
from runspector.store import Store

# ── helpers ──────────────────────────────────────────────────────────────────

class _Crash(BaseException):
    """The process dies here (kill -9 stand-in)."""


class _Fake(FakeGarmin):
    """FakeGarmin with switchable answers and call counters.

    `bad_answer` (a 1-tuple): the schedule answer is replaced by it, for the
    workout ids in `bad_for` (all when unset); `create` says whether the entry
    is still filed. `crash_schedule`: the entry is filed, then the process
    dies. `upload_answer` (1-tuple): the upload answer is replaced (the workout
    is still stored). `readback_fails`: ids whose read-back raises.
    `on_conditional`: called with the fake right before the conditional
    scheduling checks the content (a remote edit in the TOCTOU window)."""

    def _count(self, name):
        self.data.setdefault("calls", {}).setdefault(name, 0)
        self.data["calls"][name] += 1

    def schedule_workout(self, workout_id, date_str):
        self._count("schedule_workout")
        bad, only = self.data.get("bad_answer"), self.data.get("bad_for")
        if bad is None or (only is not None and int(workout_id) not in only):
            res = super().schedule_workout(workout_id, date_str)
            if self.data.get("crash_schedule"):
                raise _Crash()
            return res
        if self.data.get("create", True):
            super().schedule_workout(workout_id, date_str)
        return copy.deepcopy(bad[0])

    def conditional_schedule_workout(self, workout_id, date_str, expected_digest):
        self._count("conditional_schedule_workout")
        hook = self.data.get("on_conditional")
        if hook:
            hook(self)
        return super().conditional_schedule_workout(workout_id, date_str, expected_digest)

    def conditional_unschedule_workout(self, scheduled_workout_id, workout_id):
        self._count("conditional_unschedule_workout")
        return super().conditional_unschedule_workout(scheduled_workout_id, workout_id)

    def upload_running_workout(self, workout):
        res = super().upload_running_workout(workout)
        if "upload_answer" in self.data:
            return copy.deepcopy(self.data["upload_answer"][0])
        return res

    def get_workout_by_id(self, workout_id):
        self._count("get_workout_by_id")
        if int(workout_id) in self.data.get("readback_fails", ()):
            raise RuntimeError(f"read back of {workout_id} failed")
        return super().get_workout_by_id(workout_id)


def _calls(fake, name) -> int:
    return fake.data.get("calls", {}).get(name, 0)


def _on_day(fake, day) -> list[int]:
    return sorted(int(s["workoutId"]) for s in fake.data.get("schedule", {}).values()
                  if s["date"] == day.isoformat())


def _events(store, pid) -> list[dict]:
    with store._conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT seq, action, operation, outcome, evidence FROM writer_events "
            "WHERE proposal=? ORDER BY seq", (pid,))]
    for r in rows:
        r["evidence"] = json.loads(r["evidence"])
    return rows


def _undo_schedules(store, pid) -> list[dict]:
    return [e for e in _events(store, pid) if e["action"] == "undo" and e["operation"] == "schedule"]


def _claims(store, pid) -> dict[int, str]:
    with store._conn() as c:
        return {r["item_index"]: r["state"] for r in c.execute(
            "SELECT item_index, state FROM proposal_items WHERE proposal_id=?", (pid,))}


def _show(**diag) -> str:
    return json.dumps(diag, default=str, indent=1)


def _swap(store, today, fake, day):
    """W1: an approved, applied 40-min easy run on `day`; a plain swap to a
    30-min easy run, applied. Returns (w1, swap id, replacement wid)."""
    seed_current_evidence(store, today)
    old = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    out = owner_apply(store, fake, old["id"], today=today)
    assert out["status"] == "applied", out
    w1, w1_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[w1_sid])
    out = owner_apply(store, fake, swap["id"], today=today)
    assert out["status"] == "applied", out
    new = out["items"][0]["workout_id"]
    assert _on_day(fake, day) == [new], fake.data["schedule"]
    return w1, swap["id"], new


def _assert_unresolved_restore(store, fake, pid, undo, day, w1, *, created):
    """The state every receipt-less put-back must leave: unknown, named, open."""
    after = plan.read(pid, store)
    events = _undo_schedules(store, pid)
    diag = _show(undo={k: undo.get(k) for k in ("status", "error", "restored", "warnings",
                                                  "uncertain_days", "undone")},
                 file=after, events=events, claims=_claims(store, pid),
                 calendar=fake.data.get("schedule"))
    assert _on_day(fake, day) == ([w1] if created else []), diag
    assert undo["status"] == "applied" and not undo.get("undone_at"), diag
    assert undo["undone"] == 1 and undo["restored"] == [], diag
    assert after["status"] == "applied" and not after.get("undone_at"), diag
    assert after["replaces"][0]["restored"] == "unknown", diag
    assert after["replaces"][0]["removed"] is True, diag
    assert [e["outcome"] for e in events] == ["unknown"], diag
    assert events[0]["evidence"]["workout_id"] == w1 and events[0]["evidence"]["expected_digest"]
    assert _claims(store, pid).get(plan.RESTORE_CLAIM_INDEX) == "unknown", diag
    assert day.isoformat() in (undo.get("uncertain_days") or []), diag
    assert after.get("put_back_unresolved") is True, diag
    text = plan.describe_undo(undo)
    assert "NOT complete" in text and "undone and closed" not in text, text
    # Unschedule of the replacement was confirmed (it really came off).
    assert [e["outcome"] for e in _events(store, pid)
            if e["action"] == "undo" and e["operation"] == "unschedule"] == ["confirmed"]


# ── unit: the receipt and the digest ─────────────────────────────────────────

@pytest.mark.parametrize("value,want", [
    (7, 7), ("612345", 612345), ("007", None),
    (2**63 - 1, 2**63 - 1), (str(2**63 - 1), 2**63 - 1), (2**63, None), (str(2**63), None),
    (10**30, None), ("9" * 30, None),
    (None, None), ("abc", None), (True, None), (False, None), (-5, None), (0, None),
    ("0", None), ("-5", None), ("", None), (" 5", None), ("5.0", None), (5.0, None),
    ({}, None), ([], None), ("٣", None)])
def test_receipt_id_accepts_only_a_positive_identifier(value, want):
    assert write_guard.receipt_id(value) == want


def test_content_digest_is_stable_and_covers_the_segments():
    dto = {"workoutId": 1, "workoutName": "a", "workoutSegments": [
        {"segmentOrder": 1, "workoutSteps": [{"stepOrder": 1, "endConditionValue": 2400.0}]}]}
    shuffled = json.loads(json.dumps(dto, sort_keys=False))
    shuffled["workoutSegments"][0] = dict(reversed(list(shuffled["workoutSegments"][0].items())))
    assert garmin.content_digest(dto) == garmin.content_digest(shuffled)
    renamed = {**dto, "workoutName": "b", "estimatedDurationInSecs": 1}
    assert garmin.content_digest(renamed) == garmin.content_digest(dto), "display fields left out"
    longer = copy.deepcopy(dto)
    longer["workoutSegments"][0]["workoutSteps"][0]["endConditionValue"] = 14400.0
    assert garmin.content_digest(longer) != garmin.content_digest(dto)
    for bad in (None, [], {}, {"workoutSegments": "x"}):
        with pytest.raises(ValueError):
            garmin.content_digest(bad)


def test_the_capability_contract_names_conditional_scheduling(real_adapter):
    assert "conditional_schedule_workout" in garmin.OPTIONAL_CLIENT_CAPABILITIES
    assert garmin.can_restore_safely() is False, "the pinned garminconnect cannot restore safely"
    assert garmin.can_restore_safely(FakeGarmin) is True


# ── R2-01: a put-back without a valid receipt ────────────────────────────────

_NO_RECEIPT = [
    pytest.param({}, True, id="missing-entry-created"),
    pytest.param({}, False, id="missing-nothing-created"),
    pytest.param({"workoutScheduleId": None}, True, id="none"),
    pytest.param({"workoutScheduleId": "abc"}, True, id="str-abc"),
    pytest.param({"workoutScheduleId": True}, True, id="bool-true"),
    pytest.param({"workoutScheduleId": -5}, True, id="negative"),
    pytest.param({"workoutScheduleId": 0}, True, id="zero"),
    pytest.param({"workoutScheduleId": {}}, True, id="dict-id"),
    pytest.param(None, True, id="answer-none"),
    pytest.param([], True, id="answer-empty-list"),
    pytest.param("", True, id="answer-empty-str"),
    pytest.param("OK", True, id="answer-truthy-str"),
    pytest.param([{"workoutScheduleId": 5}], True, id="answer-list"),
]


@pytest.mark.parametrize("answer,created", _NO_RECEIPT)
def test_r2_01_put_back_without_receipt_stays_unknown(store, today, answer, created):
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    fake.data.update(bad_answer=(answer,), create=created)
    undo = owner_undo(store, fake, pid, today=today)
    assert _calls(fake, "conditional_schedule_workout") == 1
    _assert_unresolved_restore(store, fake, pid, undo, day, w1, created=created)
    assert new not in _on_day(fake, day), "the replacement came off (confirmed)"
    # Restart: a fresh Store over the same database reads it the same way.
    fresh = Store(store.path)
    again = plan.read(pid, fresh)
    assert again["status"] == "applied" and not again.get("undone_at"), again
    assert day.isoformat() in again["uncertain_days"] and again["put_back_unresolved"] is True
    assert write_guard.uncertain_effects(fresh, pid)[0][:2] == ("undo", "schedule")


def test_r2_01_repeated_undo_after_unresolved_put_back_sends_nothing(store, today):
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    fake.data.update(bad_answer=({},), create=True)
    first = owner_undo(store, fake, pid, today=today)
    _assert_unresolved_restore(store, fake, pid, first, day, w1, created=True)
    events, calendar = _events(store, pid), copy.deepcopy(fake.data["schedule"])
    calls = dict(fake.data["calls"])
    fake.data.pop("bad_answer")
    second = owner_undo(store, fake, pid, today=today)
    diag = _show(second=second, calls=fake.data["calls"], before=calls)
    assert _calls(fake, "conditional_schedule_workout") == calls["conditional_schedule_workout"], diag
    assert _calls(fake, "schedule_workout") == calls["schedule_workout"], diag
    assert _events(store, pid) == events and fake.data["schedule"] == calendar, diag
    assert second.get("status") != "undone" and not plan.read(pid, store).get("undone_at"), diag
    assert day.isoformat() in (second.get("uncertain_days") or []), diag
    assert _claims(store, pid).get(plan.RESTORE_CLAIM_INDEX) == "unknown"


def test_r2_01_crash_inside_the_put_back_then_restart(store, today):
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    fake.data["crash_schedule"] = True
    with pytest.raises(_Crash):
        owner_undo(store, fake, pid, today=today)
    fake.data["crash_schedule"] = False
    assert _on_day(fake, day) == [w1], "filed before the crash"
    events = _undo_schedules(store, pid)
    assert [e["outcome"] for e in events] == ["unknown"], events
    assert _claims(store, pid).get(plan.RESTORE_CLAIM_INDEX) == "sending"
    fresh = Store(store.path)
    after = plan.read(pid, fresh)
    assert after["status"] == "applied" and not after.get("undone_at"), after
    assert after["put_back_unresolved"] is True and day.isoformat() in after["uncertain_days"]
    calls = _calls(fake, "conditional_schedule_workout")
    again = owner_undo(fresh, fake, pid, today=today)
    assert _calls(fake, "conditional_schedule_workout") == calls, "never sent a second time"
    assert _on_day(fake, day) == [w1], again
    assert again.get("status") != "undone" and day.isoformat() in again["uncertain_days"], again
    assert [e["outcome"] for e in _undo_schedules(fresh, pid)] == ["unknown"]


def test_r2_01_valid_receipt_control(store, today):
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    digest = garmin.content_digest(fake.get_workout_by_id(w1))
    undo = owner_undo(store, fake, pid, today=today)
    (sid, entry), = [(k, v) for k, v in fake.data["schedule"].items() if v["date"] == day.isoformat()]
    assert undo["status"] == "undone" and undo["undone"] == 1, undo
    assert [r["workout_id"] for r in undo["restored"]] == [w1] and entry["workoutId"] == w1
    assert undo["restored"][0]["schedule_id"] == sid and undo["restored"][0]["restored"] is True
    after = plan.read(pid, store)
    assert after["status"] == "undone" and after["undone_at"] and not after.get("uncertain_days")
    events = _undo_schedules(store, pid)
    assert [(e["outcome"], e["evidence"]) for e in events] == [("confirmed", {
        "workout_id": w1, "day": day.isoformat(), "expected_digest": digest,
        "provider_schedule_id": sid})], events
    assert not [e for e in _events(store, pid) if e["outcome"] == "unknown"]
    claims = _claims(store, pid)
    assert claims == {0: "done"}, "the upload claim stays; every claim of the undo went back"
    assert _calls(fake, "conditional_schedule_workout") == 1


def test_r2_01_string_receipt_is_normalised(store, today):
    """A decimal-digit string id is a valid receipt, stored as an int."""
    class _StrIds(_Fake):
        def schedule_workout(self, workout_id, date_str):
            res = super().schedule_workout(workout_id, date_str)
            return {"workoutScheduleId": str(res["workoutScheduleId"])}

    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _StrIds()
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    sid = out["items"][0]["schedule_id"]
    assert isinstance(sid, int) and sid in fake.data["schedule"], out
    ev = [e for e in _events(store, p["id"]) if e["operation"] == "schedule"]
    assert [(e["outcome"], e["evidence"]["provider_schedule_id"]) for e in ev] == [("confirmed", sid)]


def test_r2_01_multi_session_partial_restoration(store, today):
    seed_current_evidence(store, today)
    fake = _Fake()
    days = [today + timedelta(days=n) for n in (2, 4)]
    olds = []
    for d in days:
        o = plan.propose(store, "easy", duration_min=40, day=d, today=today)
        out = owner_apply(store, fake, o["id"], today=today)
        olds.append((out["items"][0]["workout_id"], out["items"][0]["schedule_id"]))
    p = plan.propose_change(store, [{"schedule_id": sid, "action": "change", "kind": "easy",
                                     "minutes": 30} for _, sid in olds], today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied" and all(it["schedule_id"] for it in out["items"]), out
    fake.data.update(bad_answer=({"workoutScheduleId": None},), create=True, bad_for={olds[1][0]})
    undo = owner_undo(store, fake, p["id"], today=today)
    after = plan.read(p["id"], store)
    diag = _show(undo=undo, file=after, events=_events(store, p["id"]))
    assert _on_day(fake, days[0]) == [olds[0][0]] and _on_day(fake, days[1]) == [olds[1][0]], diag
    assert [r["workout_id"] for r in undo["restored"]] == [olds[0][0]], diag
    by_wid = {r["workout_id"]: r for r in after["replaces"]}
    assert by_wid[olds[0][0]]["restored"] is True, diag
    assert by_wid[olds[1][0]]["restored"] == "unknown", diag
    assert after["status"] == "applied" and not after.get("undone_at"), diag
    assert sorted(e["outcome"] for e in _undo_schedules(store, p["id"])) == ["confirmed", "unknown"]
    assert _claims(store, p["id"]).get(plan.RESTORE_CLAIM_INDEX) == "unknown", diag
    assert days[1].isoformat() in undo["uncertain_days"], diag
    fresh = plan.read(p["id"], Store(store.path))
    assert fresh["status"] == "applied" and days[1].isoformat() in fresh["uncertain_days"]


# ── R2-01: the apply path ────────────────────────────────────────────────────

@pytest.mark.parametrize("answer", [
    pytest.param({}, id="missing"), pytest.param({"workoutId": None}, id="none"),
    pytest.param({"workoutId": True}, id="bool-true"), pytest.param({"workoutId": -5}, id="negative"),
    pytest.param({"workoutId": "abc"}, id="str-abc"), pytest.param(None, id="answer-none"),
    pytest.param("OK", id="answer-str")])
def test_r2_01_upload_without_workout_id_stays_unknown(store, today, answer):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Fake(upload_answer=(answer,))
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    events = _events(store, p["id"])
    diag = _show(out=out, events=events, claims=_claims(store, p["id"]))
    assert len(fake.data["library"]) == 1, "Garmin did store it"
    assert [(e["operation"], e["outcome"]) for e in events] == [("upload", "unknown")], diag
    item = out["items"][0]
    assert item.get("upload_unknown") is True and not item.get("workout_id"), diag
    assert not item.get("schedule_id") and fake.data.get("schedule", {}) == {}, diag
    assert _claims(store, p["id"]) == {0: "unknown"}, diag
    assert (out.get("error") or "").startswith("upload failed: IncompleteReceipt"), diag
    assert plan.pending_of(plan.read(p["id"], store), today) == 0, "never offered again"
    assert day.isoformat() in plan.read(p["id"], store)["uncertain_days"], diag
    assert not [w for w in store.own_workouts() if w["workout_id"] == True]  # noqa: E712
    again = owner_apply(store, fake, p["id"], today=today)
    assert len(fake.data["library"]) == 1 and _events(store, p["id"]) == events, again


@pytest.mark.parametrize("answer", [
    pytest.param({}, id="missing"), pytest.param({"workoutScheduleId": None}, id="none"),
    pytest.param({"workoutScheduleId": True}, id="bool-true"),
    pytest.param({"workoutScheduleId": -5}, id="negative"),
    pytest.param({"workoutScheduleId": 0}, id="zero"),
    pytest.param({"workoutScheduleId": "abc"}, id="str-abc"),
    pytest.param(None, id="answer-none"), pytest.param([], id="answer-list")])
def test_r2_01_apply_schedule_without_receipt_stays_unknown(store, today, answer):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Fake(bad_answer=(answer,), create=True)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    item = out["items"][0]
    events = [e for e in _events(store, p["id"]) if e["operation"] == "schedule"]
    diag = _show(out=out, events=events, claims=_claims(store, p["id"]),
                 calendar=fake.data.get("schedule"))
    assert _on_day(fake, day) == [item["workout_id"]], "the entry really exists"
    assert [e["outcome"] for e in events] == ["unknown"], diag
    assert item.get("schedule_id") is None and item.get("schedule_unknown") is True, diag
    assert _claims(store, p["id"]).get(plan.SCHEDULE_CLAIM_BASE) == "unknown", diag
    assert _claims(store, p["id"]).get(0) == "done", diag
    own = {w["workout_id"]: w["schedule_id"] for w in store.own_workouts()}
    assert own[item["workout_id"]] is None, "no bogus calendar id recorded"
    assert day.isoformat() in plan.read(p["id"], store)["uncertain_days"], diag
    assert plan.pending_of(plan.read(p["id"], store), today) == 0
    n = _calls(fake, "schedule_workout")
    owner_apply(store, fake, p["id"], today=today)
    assert _calls(fake, "schedule_workout") == n, "never scheduled a second time"
    undo = owner_undo(store, fake, p["id"], today=today)
    assert undo.get("status") != "undone" and day.isoformat() in undo.get("uncertain_days", []), undo


# ── R2-02: the content of what is put back ───────────────────────────────────

def _four_hours(dto):
    dto["workoutSegments"][0]["workoutSteps"][0]["endConditionValue"] = 14400.0
    dto["estimatedDurationInSecs"] = 14400


def _harder(dto):
    step = dto["workoutSegments"][0]["workoutSteps"][0]
    step["targetType"] = {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"}
    step["zoneNumber"] = 5


def _more_steps(dto):
    steps = dto["workoutSegments"][0]["workoutSteps"]
    steps.append({**copy.deepcopy(steps[0]), "stepOrder": 2, "endConditionValue": 1800.0})


def _repeats(dto):
    step = dto["workoutSegments"][0]["workoutSteps"][0]
    child = {**copy.deepcopy(step), "stepOrder": 2, "endConditionValue": 240.0}
    dto["workoutSegments"][0]["workoutSteps"] = [{
        "type": "RepeatGroupDTO", "stepOrder": 1,
        "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat"},
        "numberOfIterations": 10, "workoutSteps": [child]}]


def _distance_end(dto):
    step = dto["workoutSegments"][0]["workoutSteps"][0]
    step["endCondition"] = {"conditionTypeId": 3, "conditionTypeKey": "distance"}
    step["endConditionValue"] = 42195.0


def _wrong_identity(dto):
    dto["workoutId"] = 123456789


def _no_identity(dto):
    dto.pop("workoutId")


def _malformed(dto):
    dto.clear()
    dto.update({"workoutId": None, "workoutSegments": "garbage"})


_MODS = [pytest.param(_four_hours, "termination value differs", id="four-hours"),
         pytest.param(_harder, "target is heart.rate.zone", id="higher-intensity"),
         pytest.param(_more_steps, "step membership differs", id="extra-step"),
         pytest.param(_repeats, "step membership differs", id="repeats"),
         pytest.param(_distance_end, "end condition differs", id="end-condition"),
         pytest.param(_wrong_identity, "another workout", id="wrong-identity"),
         pytest.param(_no_identity, "another workout", id="no-identity"),
         pytest.param(_malformed, "another workout", id="malformed"),
         pytest.param("missing", "could not read", id="missing-dto"),
         pytest.param("raises", "could not read", id="read-back-raises")]


@pytest.mark.parametrize("mutate,why", _MODS)
def test_r2_02_changed_workout_refuses_the_whole_undo_up_front(store, today, mutate, why):
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    if mutate == "raises":
        fake.data["readback_fails"] = {w1}
    elif mutate == "missing":
        fake.data["library"].pop(w1)
    else:
        mutate(fake.data["library"][w1])
    events, calendar = _events(store, pid), copy.deepcopy(fake.data["schedule"])
    cancels = _calls(fake, "conditional_unschedule_workout")
    undo = owner_undo(store, fake, pid, today=today)
    diag = _show(undo=undo, calls=fake.data.get("calls"))
    assert undo["error"].startswith("undo refused, nothing was changed"), diag
    assert why in undo["error"] and "stays on your calendar" in undo["error"], diag
    assert plan.describe_undo(undo) == undo["error"]
    assert fake.data["schedule"] == calendar and _on_day(fake, day) == [new], diag
    assert _events(store, pid) == events, "no effect attempted"
    assert _calls(fake, "conditional_unschedule_workout") == cancels, "nothing taken off"
    assert _calls(fake, "conditional_schedule_workout") == 0, diag
    after = plan.read(pid, store)
    assert after["status"] == "applied" and not after.get("undone_at"), after
    assert after["items"][0]["schedule_id"] and after["replaces"][0]["removed"] is True
    assert plan.RESTORE_CLAIM_INDEX not in _claims(store, pid)
    assert not after.get("uncertain_days")


def test_r2_02_missing_approved_spec_refuses(store, today, monkeypatch):
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    real = Store.workout_specs
    calls = {"n": 0}

    def specs(self):
        # The P1-02 kind check reads the kind first; the content check then
        # finds no approved session for W1.
        calls["n"] += 1
        out = real(self)
        if calls["n"] > 1:
            out.pop(w1, None)
        return out

    monkeypatch.setattr(Store, "workout_specs", specs)
    events, cancels = _events(store, pid), _calls(fake, "conditional_unschedule_workout")
    undo = owner_undo(store, fake, pid, today=today)
    assert undo["error"].startswith("undo refused, nothing was changed"), undo
    assert "not on record" in undo["error"], undo
    assert _on_day(fake, day) == [new] and _calls(fake, "conditional_unschedule_workout") == cancels
    assert _events(store, pid) == events and plan.read(pid, store)["status"] == "applied"


def test_r2_02_valid_unchanged_restore_succeeds(store, today):
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    undo = owner_undo(store, fake, pid, today=today)
    assert undo["status"] == "undone" and _on_day(fake, day) == [w1], undo
    assert _calls(fake, "get_workout_by_id") >= 2, "read back in the preflight and before the write"
    (e,) = _undo_schedules(store, pid)
    assert e["outcome"] == "confirmed" and e["evidence"]["provider_schedule_id"] in fake.data["schedule"]
    assert plan.read(pid, store)["status"] == "undone"


def test_r2_02_easy_only_decision_still_refuses_a_hard_restore(store, today):
    seed_current_evidence(store, today)
    fake = _Fake()
    hard = plan.propose(store, "threshold", duration_min=45, day=today, today=today)
    out = owner_apply(store, fake, hard["id"], today=today)
    hard_wid, hard_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    tools.check_in(store, "sore")
    assert snapshot.assemble(store, today=today)["decision_today"]["decision"] == "easy"
    easy = plan.propose(store, "easy", duration_min=30, day=today, today=today, replaces=[hard_sid])
    out = owner_apply(store, fake, easy["id"], today=today)
    easy_wid = out["items"][0]["workout_id"]
    events = _events(store, easy["id"])
    undo = owner_undo(store, fake, easy["id"], today=today)
    assert undo["error"].startswith("undo refused, nothing was changed"), undo
    assert "easy only" in undo["error"] or "check-in" in undo["error"], undo
    assert _on_day(fake, today) == [easy_wid] and _events(store, easy["id"]) == events
    assert hard_wid not in _on_day(fake, today)
    assert _calls(fake, "conditional_schedule_workout") == 0
    assert plan.read(easy["id"], store)["status"] == "applied"


def test_r2_02_edit_between_preflight_and_write_is_caught_by_the_recheck(store, today, monkeypatch):
    """The workout is edited on Garmin after the preflight, before the put-back:
    the re-check right before the write refuses it, nothing is scheduled."""
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    real = garmin.read_back
    seen = {"n": 0}

    def read_back(client, wid):
        seen["n"] += 1
        if seen["n"] == 2:
            _four_hours(client.data["library"][int(wid)])
        return real(client, wid)

    monkeypatch.setattr(garmin, "read_back", read_back)
    undo = owner_undo(store, fake, pid, today=today)
    diag = _show(undo=undo, events=_events(store, pid), claims=_claims(store, pid))
    assert _on_day(fake, day) == [], diag
    assert undo["status"] == "applied" and undo["restored"] == [] and undo["undone"] == 1, diag
    assert any("is not put back" in w and "changed on Garmin" in w and "nothing was written" in w
               for w in undo["warnings"]), diag
    assert _undo_schedules(store, pid) == [], "no put-back request"
    assert _calls(fake, "conditional_schedule_workout") == 0
    after = plan.read(pid, store)
    assert after["status"] == "applied" and not after.get("undone_at")
    assert after["replaces"][0]["removed"] is True and after["replaces"][0].get("restored") is None
    assert plan.RESTORE_CLAIM_INDEX not in _claims(store, pid)


def test_r2_02_edit_inside_the_window_is_declined_by_the_conditional(store, today):
    """The workout is edited on Garmin after the last read-back, right before
    the conditional scheduling: the provider declines, nothing is scheduled,
    the undo is not complete and says so."""
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    fake.data["on_conditional"] = lambda f: _harder(f.data["library"][w1])
    undo = owner_undo(store, fake, pid, today=today)
    diag = _show(undo=undo, events=_events(store, pid), claims=_claims(store, pid))
    assert _calls(fake, "conditional_schedule_workout") == 1
    assert _calls(fake, "schedule_workout") == 2, "only the two applies scheduled"
    assert _on_day(fake, day) == [], diag
    assert undo["status"] != "undone" and undo["restored"] == [], diag
    assert any("could not put" in w and "conditional restore declined" in w
               and "nothing was written" in w for w in undo["warnings"]), diag
    after = plan.read(pid, store)
    assert after["status"] == "applied" and not after.get("undone_at"), diag
    assert after["replaces"][0].get("restored") is None, diag
    # The request went out inside an effect; its event is never confirmed
    # (only an operator resolves it).
    assert [e["outcome"] for e in _undo_schedules(store, pid)] == ["unknown"], diag
    # R1-01A R4-AJ-04: the provider's exact False PROVES nothing was put back
    # (`_scheduled_nothing`): the day is no longer named "may be back" (was:
    # `day in undo["uncertain_days"]`). The removal stays not established
    # (RV4-05) - no new undo puts it back, and the proposal stays applied.
    assert day.isoformat() not in (undo.get("uncertain_days") or []), diag
    assert not plan.read(pid, store).get("put_back_unresolved"), diag
    assert not plan._removal_established(store, pid, after["replaces"][0]), diag
    assert plan.RESTORE_CLAIM_INDEX not in _claims(store, pid), "a decline proves nothing was written"


def test_r2_02_adapter_without_conditional_scheduling_refuses_up_front(store, today):
    class _NoConditionalRestore(_Fake):
        conditional_schedule_workout = None

    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    plain = _NoConditionalRestore(**fake.data)
    events, calendar = _events(store, pid), copy.deepcopy(plain.data["schedule"])
    cancels, reads = _calls(plain, "conditional_unschedule_workout"), _calls(plain, "get_workout_by_id")
    undo = owner_undo(store, plain, pid, today=today)
    assert undo["error"].startswith("undo refused, nothing was changed"), undo
    assert garmin.CANNOT_RESTORE in undo["error"], undo
    assert plain.data["schedule"] == calendar and _on_day(plain, day) == [new]
    assert _calls(plain, "conditional_unschedule_workout") == cancels, "nothing taken off"
    assert _calls(plain, "get_workout_by_id") == reads, "refused before any read"
    assert _events(store, pid) == events
    assert plan.read(pid, store)["status"] == "applied"


def test_r2_02_plain_schedule_can_never_restore(store, today, monkeypatch):
    """The effect itself refuses an undo's schedule that carries no verified
    content digest: a put-back cannot go through the unconditional call."""
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    monkeypatch.setattr(garmin, "restore_schedule",
                        lambda client, wid, d, digest: garmin.schedule(client, wid, d))
    undo = owner_undo(store, fake, pid, today=today)
    assert _on_day(fake, day) == [] and _undo_schedules(store, pid) == [], undo
    assert any("verified content digest" in w for w in undo["warnings"]), undo["warnings"]
    assert undo["status"] != "undone" and plan.read(pid, store)["status"] == "applied"
    assert plan.RESTORE_CLAIM_INDEX not in _claims(store, pid)


def test_r2_02_the_owner_approval_is_still_one_use(store, today):
    """A refused undo used its approval: a second press needs a new one."""
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    _four_hours(fake.data["library"][w1])
    token = owner_token(store, pid, "undo", today=today)
    first = plan.undo(store, fake, pid, authorization=token, today=today)
    assert first["error"].startswith("undo refused")
    second = plan.undo(store, fake, pid, authorization=token, today=today)
    assert second["status"] == "blocked" and _on_day(fake, day) == [new]


def test_r2_02_card_promises_no_undo_the_adapter_cannot_put_back(store, today, monkeypatch):
    """P2-04 for restoration: a card whose undo would put a session back
    offers it only where the adapter has conditional scheduling."""
    from runspector.web import server

    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    assert server._proposal_view(plan.read(pid, store))["can_undo"] is True

    class _CancelOnly(FakeGarmin):
        conditional_schedule_workout = None

    monkeypatch.setattr(garmin, "adapter_class", lambda: _CancelOnly)
    assert server._proposal_view(plan.read(pid, store))["can_undo"] is False
    additive = plan.propose(store, "easy", duration_min=30, day=day + timedelta(days=1), today=today)
    assert server._proposal_view(plan.read(additive["id"], store))["can_undo"] is True, \
        "nothing to put back: cancellation alone decides"


def test_r2_02_any_content_change_after_the_preflight_is_refused_before_the_write(
        store, today, monkeypatch):
    """An edit that `verify` does not look at (a step note) still changes the
    content digest: the re-check right before the write compares digests and
    refuses it there, without even asking the conditional scheduling."""
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    real = garmin.read_back
    seen = {"n": 0}

    def read_back(client, wid):
        seen["n"] += 1
        if seen["n"] == 2:
            client.data["library"][int(wid)]["workoutSegments"][0]["workoutSteps"][0][
                "description"] = "edited on Garmin"
        return real(client, wid)

    monkeypatch.setattr(garmin, "read_back", read_back)
    undo = owner_undo(store, fake, pid, today=today)
    assert _calls(fake, "conditional_schedule_workout") == 0, undo
    assert _undo_schedules(store, pid) == [] and _on_day(fake, day) == []
    assert any("changed on Garmin since the undo checked it" in w for w in undo["warnings"]), undo
    assert undo["status"] == "applied" and plan.read(pid, store)["status"] == "applied"


def test_r2_01_incomplete_receipt_never_proves_nothing_was_created():
    """Decisive whatever its cause chain says: a lost id is not a refusal."""
    for cause in (ConnectionRefusedError("refused"), write_guard.Denied("no"), None):
        exc = write_guard.IncompleteReceipt("schedule: no valid provider_schedule_id")
        exc.__cause__ = cause
        assert plan._created_nothing(exc) is False, cause


# ── final review: unstorable ids (F1) and the workout's own sport (F2) ──────

@pytest.mark.parametrize("answer", [pytest.param({"workoutScheduleId": 2**63}, id="int-2**63"),
                                    pytest.param({"workoutScheduleId": "9" * 30}, id="str-30")])
def test_r2_01_unstorable_schedule_id_stays_unknown(store, today, answer):
    """An id the store cannot hold is no receipt: unknown, claim held, day named."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Fake(bad_answer=(answer,), create=True)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    item = out["items"][0]
    assert [e["outcome"] for e in _events(store, p["id"]) if e["operation"] == "schedule"] \
        == ["unknown"], out
    assert item.get("schedule_id") is None and item.get("schedule_unknown") is True
    assert _claims(store, p["id"]).get(plan.SCHEDULE_CLAIM_BASE) == "unknown"
    assert day.isoformat() in plan.read(p["id"], store)["uncertain_days"]
    assert _on_day(fake, day) == [item["workout_id"]]


def test_r2_02_top_level_sport_change_refuses_the_undo(store, today):
    day = today + timedelta(days=2)
    fake = _Fake()
    w1, pid, new = _swap(store, today, fake, day)
    assert fake.data["library"][w1]["sportType"]["sportTypeKey"] == "running", "uploaded as running"
    fake.data["library"][w1]["sportType"] = {"sportTypeId": 2, "sportTypeKey": "cycling"}
    events = _events(store, pid)
    undo = owner_undo(store, fake, pid, today=today)
    assert undo["error"].startswith("undo refused, nothing was changed"), undo
    assert _on_day(fake, day) == [new] and _events(store, pid) == events


def test_r2_02_top_level_sport_is_verified_and_digested():
    spec = planning.build_session("easy", duration_min=40)
    dto = {**garmin.to_running_workout(spec).to_dict(), "workoutId": 1}
    assert garmin.verify(spec, dto) == []
    absent = {k: v for k, v in dto.items() if k != "sportType"}
    assert garmin.verify(spec, absent) == [], "absent: the segment's sport decides"
    for other in ({"sportTypeId": 2, "sportTypeKey": "cycling"}, {"sportTypeId": 2},
                  {"sportTypeKey": "cycling"}, "running"):
        assert garmin.verify(spec, {**dto, "sportType": other}), other
    assert garmin.content_digest(absent) != garmin.content_digest(dto)
    cycling = {**dto, "sportType": {"sportTypeId": 2, "sportTypeKey": "cycling"}}
    assert garmin.content_digest(cycling) != garmin.content_digest(dto)


@pytest.mark.parametrize("where,value", [
    ("sport", {"sportTypeId": 2, "sportTypeKey": "running"}),
    ("sport", {"sportTypeId": True, "sportTypeKey": ""}),
    ("sport", {"sportTypeId": "1", "sportTypeKey": "running"}),
    ("step", {"stepTypeId": 9, "stepTypeKey": "interval"}),
    ("target", {"workoutTargetTypeId": 2, "workoutTargetTypeKey": "no.target"}),
    ("target", {"workoutTargetTypeId": True, "workoutTargetTypeKey": "no.target"}),
    ("end", {"conditionTypeId": 1, "conditionTypeKey": "time"}),
])
def test_r2_02_verify_refuses_an_unknown_enum_id_beside_a_known_key(where, value):
    """G1: an id that is present must be a known plain int, whatever the key says."""
    spec = planning.build_session("easy", duration_min=40)
    dto = {**garmin.to_running_workout(spec).to_dict(), "workoutId": 1}
    assert garmin.verify(spec, dto) == []
    seg, step = dto["workoutSegments"][0], dto["workoutSegments"][0]["workoutSteps"][0]
    if where == "sport":
        seg["sportType"] = value
    elif where == "step":
        step["stepType"] = value
    elif where == "target":
        step["targetType"] = value
    else:
        step["endCondition"] = value
    assert garmin.verify(spec, dto), (where, value)


def test_r2_02_verify_keeps_id_only_and_key_only_enums():
    spec = planning.build_session("easy", duration_min=40)
    dto = {**garmin.to_running_workout(spec).to_dict(), "workoutId": 1}
    seg, step = dto["workoutSegments"][0], dto["workoutSegments"][0]["workoutSteps"][0]
    seg["sportType"], step["endCondition"] = {"sportTypeId": 1}, {"conditionTypeKey": "time"}
    step["targetType"] = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": None}
    assert garmin.verify(spec, dto) == []
