"""Independent adversarial review probes for the guarded undo lifecycle
(R2-01 receipts, R2-02 restored content). Each probe asserts the SAFE
behaviour; a failing probe is a finding and stays failing until fixed.

Garmin is always a double (FakeGarmin or a subclass); nothing touches a
network.
"""
from __future__ import annotations

import copy
import json
import threading
from datetime import timedelta

import pytest

from conftest import (
    ACCOUNT_LIBRARY,
    FakeGarmin,
    owner_apply,
    owner_click,
    owner_token,
    owner_undo,
    place_through_the_app,
    seed_current_evidence,
)
from runspector import garmin, plan, tools, write_guard
from runspector.store import Store
from runspector.web import server


class _Crash(BaseException):
    pass


class _Probe(FakeGarmin):
    """Switchable answers. `sched_answer` (1-tuple) replaces the plain
    schedule answer (entry still filed); `cond_answer` (1-tuple) replaces the
    conditional scheduling answer (entry filed unless `cond_files` is False);
    `upload_answer` (1-tuple) replaces the upload answer (workout stored)."""

    def _n(self, k):
        c = self.data.setdefault("calls", {})
        c[k] = c.get(k, 0) + 1

    def schedule_workout(self, workout_id, date_str):
        self._n("schedule_workout")
        res = super().schedule_workout(workout_id, date_str)
        if "sched_answer" in self.data:
            return copy.deepcopy(self.data["sched_answer"][0])
        return res

    def conditional_schedule_workout(self, workout_id, date_str, expected_digest):
        self._n("conditional_schedule_workout")
        if self.data.get("cond_crash"):
            FakeGarmin.schedule_workout(self, workout_id, date_str)
            raise _Crash()
        if "cond_answer" in self.data:
            if self.data.get("cond_files", True):
                FakeGarmin.schedule_workout(self, workout_id, date_str)
            return copy.deepcopy(self.data["cond_answer"][0])
        return super().conditional_schedule_workout(workout_id, date_str, expected_digest)

    def conditional_unschedule_workout(self, scheduled_workout_id, workout_id):
        self._n("conditional_unschedule_workout")
        if int(workout_id) in self.data.get("cancel_fails", ()):
            raise ConnectionRefusedError("refused")
        return super().conditional_unschedule_workout(scheduled_workout_id, workout_id)

    def upload_running_workout(self, workout):
        res = super().upload_running_workout(workout)
        if "upload_answer" in self.data:
            return copy.deepcopy(self.data["upload_answer"][0])
        return res


def _calls(f, k):
    return f.data.get("calls", {}).get(k, 0)


def _on_day(f, day):
    return sorted(int(s["workoutId"]) for s in f.data.get("schedule", {}).values()
                  if s["date"] == day.isoformat())


def _events(store, pid=None):
    with store._conn() as c:
        q = "SELECT seq, proposal, action, operation, outcome, evidence FROM writer_events"
        rows = [dict(r) for r in (c.execute(q + " WHERE proposal=? ORDER BY seq", (pid,))
                                  if pid else c.execute(q + " ORDER BY seq"))]
    for r in rows:
        r["evidence"] = json.loads(r["evidence"])
    return rows


def _claims(store, pid):
    with store._conn() as c:
        return {r["item_index"]: r["state"] for r in c.execute(
            "SELECT item_index, state FROM proposal_items WHERE proposal_id=?", (pid,))}


def _swap(store, today, fake, day, *, old_kind="easy", old_min=40):
    seed_current_evidence(store, today)
    old = plan.propose(store, old_kind, duration_min=old_min, day=day, today=today)
    out = owner_apply(store, fake, old["id"], today=today)
    assert out["status"] == "applied", out
    w1, sid1 = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    out = owner_apply(store, fake, swap["id"], today=today)
    assert out["status"] == "applied", out
    return w1, swap["id"], out["items"][0]["workout_id"]


def _app(store):
    a = server.App.__new__(server.App)
    a.store, a.demo, a.token = store, False, "test-owner-session"
    return a


def _consistent(store, pid):
    """Every CONFIRMED schedule event of `pid` names a calendar id the app
    recorded somewhere (an item, a replaces entry or its workout record) -
    otherwise a session exists on Garmin that no surface can find."""
    p = plan.read(pid, store)
    known = {it.get("schedule_id") for it in p.get("items") or []}
    known |= {r.get("schedule_id") for r in p.get("replaces") or []}
    known |= {w.get("schedule_id") for w in store.own_workouts()}
    bad = [e for e in _events(store, pid) if e["operation"] == "schedule"
           and e["outcome"] == "confirmed"
           and e["evidence"].get("provider_schedule_id") not in known]
    return p, bad


# ── R2-01: receipt shapes ────────────────────────────────────────────────────

@pytest.mark.parametrize("value", ["١٢", "１２", " 12", "12 ", "12\n", "+12", "1_2", "1e3",
                                   5.0, 12.5, b"12", bytearray(b"12"), [12], {"id": 12},
                                   float("nan"), float("inf"), complex(12)])
def test_probe_receipt_id_rejects_non_canonical(value):
    assert write_guard.receipt_id(value) is None


@pytest.mark.parametrize("value", [2 ** 63, 10 ** 30, "9" * 30, str(2 ** 63)])
def test_probe_receipt_id_rejects_ids_the_store_cannot_hold(value):
    """A receipt the database cannot store (SQLite INTEGER is int64) is not a
    usable receipt: confirming it and then failing to record it leaves a
    confirmed event nobody can act on."""
    assert write_guard.receipt_id(value) is None


@pytest.mark.parametrize("answer", [{"workoutScheduleId": 2 ** 63},
                                    {"workoutScheduleId": "9" * 30}],
                         ids=["int-2**63", "str-30-digits"])
def test_probe_apply_with_unstorable_schedule_id_stays_findable(store, today, answer):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Probe(sched_answer=(answer,))
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    try:
        owner_apply(store, fake, p["id"], today=today)
    except OverflowError as exc:  # noqa: F841
        pass
    assert _on_day(fake, day), "the entry exists on Garmin"
    after, bad = _consistent(store, p["id"])
    claims = _claims(store, p["id"])
    diag = json.dumps({"bad": bad, "claims": claims, "file": after}, default=str)[:3000]
    assert not bad, "confirmed schedule receipt that the app never recorded: " + diag
    # Either the day is named as uncertain, or the session is known placed.
    assert day.isoformat() in (after.get("uncertain_days") or []) or \
        any(it.get("schedule_id") for it in after["items"]), diag


def test_probe_apply_with_unstorable_schedule_id_does_not_crash(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Probe(sched_answer=({"workoutScheduleId": 2 ** 63},))
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    owner_apply(store, fake, p["id"], today=today)   # must not raise


def test_probe_upload_with_unstorable_workout_id_does_not_crash(store, today):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Probe(upload_answer=({"workoutId": 2 ** 63},))
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    owner_apply(store, fake, p["id"], today=today)   # must not raise
    ev = [e for e in _events(store, p["id"]) if e["operation"] == "upload"]
    assert [e["outcome"] for e in ev] != ["confirmed"] or \
        plan.read(p["id"], store)["items"][0].get("workout_id") == 2 ** 63, ev


def test_probe_restore_with_unstorable_schedule_id_is_not_terminal(store, today):
    day = today + timedelta(days=2)
    fake = _Probe()
    w1, pid, new = _swap(store, today, fake, day)
    fake.data["cond_answer"] = ({"workoutScheduleId": 2 ** 63},)
    try:
        owner_undo(store, fake, pid, today=today)
    except OverflowError:
        pass
    after = plan.read(pid, Store(store.path))
    assert after["status"] != "undone"
    assert not [e for e in _events(store, pid) if e["action"] == "undo"
                and e["operation"] == "schedule" and e["outcome"] == "confirmed"], \
        "a confirmed put-back the app could not record"


@pytest.mark.parametrize("answer", [None, 0, True, {}, [], "", "OK", 1, {"ok": True},
                                    {"workoutScheduleId": 5.0},
                                    {"workoutScheduleId": "١٢"},
                                    {"workoutScheduleId": " 12"}])
def test_probe_conditional_non_false_without_receipt_is_unknown(store, today, answer):
    """Only exactly False is a decline. Everything else without a valid id
    is an incomplete receipt: unknown, claim held, day named, never undone."""
    day = today + timedelta(days=2)
    fake = _Probe()
    w1, pid, new = _swap(store, today, fake, day)
    fake.data["cond_answer"] = (answer,)
    undo = owner_undo(store, fake, pid, today=today)
    ev = [e for e in _events(store, pid) if e["action"] == "undo" and e["operation"] == "schedule"]
    assert [e["outcome"] for e in ev] == ["unknown"], ev
    assert undo["status"] != "undone" and day.isoformat() in undo["uncertain_days"], undo
    assert _claims(store, pid).get(plan.RESTORE_CLAIM_INDEX) == "unknown"
    assert plan.read(pid, store)["replaces"][0]["restored"] == "unknown"
    # No blind retry.
    n = _calls(fake, "conditional_schedule_workout")
    fake.data.pop("cond_answer")
    again = owner_undo(store, fake, pid, today=today)
    assert _calls(fake, "conditional_schedule_workout") == n and again.get("status") != "undone"


def test_probe_conditional_decline_never_terminal_and_held(store, today):
    day = today + timedelta(days=2)
    fake = _Probe()
    w1, pid, new = _swap(store, today, fake, day)
    fake.data.update(cond_answer=(False,), cond_files=False)
    undo = owner_undo(store, fake, pid, today=today)
    assert _on_day(fake, day) == [] and undo["status"] != "undone", undo
    assert plan.read(pid, Store(store.path))["status"] == "applied"


def test_probe_upload_receipt_string_variants(store, today):
    """Unicode digits from an upload answer never become an owned workout."""
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    fake = _Probe(upload_answer=({"workoutId": "١٢"},))
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert not out["items"][0].get("workout_id") and not store.own_workouts(), out
    assert [e["outcome"] for e in _events(store, p["id"])] == ["unknown"]
    assert day.isoformat() in plan.read(p["id"], store)["uncertain_days"]


def test_probe_apply_bad_schedule_receipt_weekly(store, today):
    """A weekly proposal: one item's receipt is incomplete - that day stays
    uncertain, the undo takes the others off and is never terminal."""
    seed_current_evidence(store, today)

    class _SecondBad(_Probe):
        def schedule_workout(self, workout_id, date_str):
            self._n("sw")
            res = FakeGarmin.schedule_workout(self, workout_id, date_str)
            return {} if _calls(self, "sw") == 2 else res

    fake = _SecondBad()
    p = plan.propose_week(store, start=today + timedelta(days=1), days_per_week=3, today=today)
    assert len(p.get("items") or []) >= 2, p
    out = owner_apply(store, fake, p["id"], today=today)
    unknown_days = plan.read(p["id"], store)["uncertain_days"]
    assert len(unknown_days) == 1, out
    undo = owner_undo(store, fake, p["id"], today=today)
    assert undo["status"] != "undone" and unknown_days[0] in undo["uncertain_days"]


# ── R2-02: content ───────────────────────────────────────────────────────────

def test_probe_top_level_sport_change_refuses_restoration(store, today):
    """The workout's own sport (top-level `sportType`) is part of what the
    watch runs. An edit to it on Garmin must block a restoration of 'the
    approved session' - neither `verify` nor the digest looks at it."""
    day = today + timedelta(days=2)
    fake = _Probe()
    w1, pid, new = _swap(store, today, fake, day)
    fake.data["library"][w1]["sportType"] = {"sportTypeId": 2, "sportTypeKey": "cycling"}
    undo = owner_undo(store, fake, pid, today=today)
    assert w1 not in _on_day(fake, day), "a cycling workout was put back as the approved run"
    assert (undo.get("error") or "").startswith("undo refused, nothing was changed"), undo


def test_probe_edit_after_recheck_before_conditional_is_declined(store, today, monkeypatch):
    """An edit between the re-check and the conditional call (any field in
    the segments, incl. one verify ignores) is declined by the conditional."""
    day = today + timedelta(days=2)
    fake = _Probe()
    w1, pid, new = _swap(store, today, fake, day)
    real = garmin.restore_schedule

    def edit_then(client, wid, d, digest):
        client.data["library"][wid]["workoutSegments"][0]["workoutSteps"][0]["description"] = "x"
        return real(client, wid, d, digest)

    monkeypatch.setattr(garmin, "restore_schedule", edit_then)
    undo = owner_undo(store, fake, pid, today=today)
    assert _on_day(fake, day) == [] and undo["status"] != "undone", undo
    assert not [e for e in _events(store, pid) if e["action"] == "undo"
                and e["operation"] == "schedule" and e["outcome"] == "confirmed"]


def test_probe_identity_string_workout_id_variants_refused(store, today):
    """A read-back whose workoutId is not the canonical id of the workout
    (here an Arabic-Indic digit prefix) is not accepted as the same workout."""
    day = today + timedelta(days=2)
    fake = _Probe()
    w1, pid, new = _swap(store, today, fake, day)
    fake.data["library"][w1]["workoutId"] = "١" + str(w1)
    undo = owner_undo(store, fake, pid, today=today)
    assert (undo.get("error") or "").startswith("undo refused"), undo
    assert _on_day(fake, day) == [new]


def test_probe_check_in_lands_between_preflight_and_cancellation(store, today, monkeypatch):
    """Check-in 'sore' lands after the preflight, before anything comes off:
    the hard session is not put back; nothing terminal."""
    seed_current_evidence(store, today)
    fake = _Probe()
    hard = plan.propose(store, "threshold", duration_min=45, day=today, today=today)
    out = owner_apply(store, fake, hard["id"], today=today)
    hard_wid, hard_sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    easy = plan.propose(store, "easy", duration_min=30, day=today, today=today, replaces=[hard_sid])
    owner_apply(store, fake, easy["id"], today=today)
    real = plan._restore_content_refusal

    def then_sore(*a, **k):
        r = real(*a, **k)
        tools.check_in(store, "sore")
        return r

    monkeypatch.setattr(plan, "_restore_content_refusal", then_sore)
    undo = owner_undo(store, fake, easy["id"], today=today)
    assert hard_wid not in _on_day(fake, today), undo
    assert undo["status"] != "undone"
    assert not [e for e in _events(store, easy["id"]) if e["action"] == "undo"
                and e["operation"] == "schedule"], "no put-back request under a veto"


# ── multi-item / cross-day ───────────────────────────────────────────────────

def _two_day_change(store, today, fake):
    seed_current_evidence(store, today)
    days = [today + timedelta(days=n) for n in (2, 4)]
    olds = []
    for d in days:
        o = plan.propose(store, "easy", duration_min=40, day=d, today=today)
        out = owner_apply(store, fake, o["id"], today=today)
        olds.append((out["items"][0]["workout_id"], out["items"][0]["schedule_id"]))
    p = plan.propose_change(store, [{"schedule_id": sid, "action": "change", "kind": "easy",
                                     "minutes": 30} for _, sid in olds], today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied", out
    return days, olds, p["id"], [it["workout_id"] for it in out["items"]]


def test_probe_partial_cancellation_puts_nothing_back(store, today):
    fake = _Probe()
    days, olds, pid, news = _two_day_change(store, today, fake)
    fake.data["cancel_fails"] = {news[1]}
    undo = owner_undo(store, fake, pid, today=today)
    assert _on_day(fake, days[1]) == [news[1]], "second replacement stayed"
    assert olds[1][0] not in _on_day(fake, days[1]), "never beside its replacement"
    assert olds[0][0] not in _on_day(fake, days[0]), "nothing put back on a partial undo"
    assert _calls(fake, "conditional_schedule_workout") == 0
    assert undo["status"] != "undone" and plan.read(pid, store)["status"] == "applied"


def test_probe_cross_day_one_restore_content_changed_mid_undo(store, today, monkeypatch):
    """Both replacements come off; between them the second old workout is
    edited: first goes back, second is refused, proposal not terminal."""
    fake = _Probe()
    days, olds, pid, news = _two_day_change(store, today, fake)
    real = garmin.unschedule
    seen = {"n": 0}

    def unschedule(client, sid):
        real(client, sid)
        seen["n"] += 1
        if seen["n"] == 2:
            client.data["library"][olds[1][0]]["workoutSegments"][0]["workoutSteps"][0][
                "endConditionValue"] = 14400.0

    monkeypatch.setattr(garmin, "unschedule", unschedule)
    undo = owner_undo(store, fake, pid, today=today)
    assert _on_day(fake, days[0]) == [olds[0][0]]
    assert _on_day(fake, days[1]) == []
    assert undo["status"] != "undone" and plan.read(pid, Store(store.path))["status"] == "applied"
    confirmed = [e["evidence"]["workout_id"] for e in _events(store, pid)
                 if e["action"] == "undo" and e["operation"] == "schedule"
                 and e["outcome"] == "confirmed"]
    assert confirmed == [olds[0][0]]


# ── crash / restart / concurrency ────────────────────────────────────────────

def test_probe_crash_in_conditional_then_fresh_store_never_resends(store, today):
    day = today + timedelta(days=2)
    fake = _Probe()
    w1, pid, new = _swap(store, today, fake, day)
    fake.data["cond_crash"] = True
    with pytest.raises(_Crash):
        owner_undo(store, fake, pid, today=today)
    fake.data["cond_crash"] = False
    fresh = Store(store.path)
    n = _calls(fake, "conditional_schedule_workout")
    for _ in range(2):
        out = owner_undo(fresh, fake, pid, today=today)
        assert out.get("status") != "undone", out
    assert _calls(fake, "conditional_schedule_workout") == n
    assert _on_day(fake, day) == [w1]
    assert plan.read(pid, fresh)["status"] == "applied"
    assert plan.read(pid, fresh)["put_back_unresolved"] is True


def test_probe_concurrent_undos_put_back_once(store, today):
    day = today + timedelta(days=2)
    fake = _Probe()
    w1, pid, new = _swap(store, today, fake, day)
    tokens = [owner_token(store, pid, "undo", today=today) for _ in range(2)]
    results, errors = [], []

    def run(tok):
        try:
            results.append(plan.undo(Store(store.path), fake, pid, authorization=tok, today=today))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    ts = [threading.Thread(target=run, args=(t,)) for t in tokens]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    assert not errors, errors
    assert _calls(fake, "conditional_schedule_workout") == 1
    assert _on_day(fake, day) == [w1]
    assert plan.read(pid, store)["status"] == "undone"


def test_probe_complete_undo_is_terminal_and_rejects_reuse(store, today):
    day = today + timedelta(days=2)
    fake = _Probe()
    w1, pid, new = _swap(store, today, fake, day)
    first = owner_undo(store, fake, pid, today=today)
    assert first["status"] == "undone", first
    ev = _events(store, pid)
    assert owner_token(store, pid, "undo", today=today) is None, "no approval for a closed undo"
    again = owner_undo(store, fake, pid, today=today)
    assert again.get("status") in ("blocked", "undone"), again
    assert _events(store, pid) == ev and _on_day(fake, day) == [w1]
    assert plan.read(pid, Store(store.path))["status"] == "undone"


# ── API and card ─────────────────────────────────────────────────────────────

def test_probe_web_undo_with_incomplete_put_back_is_not_complete(store, today, monkeypatch):
    day = today + timedelta(days=2)
    fake = _Probe()
    w1, pid, new = _swap(store, today, fake, day)
    fake.data["cond_answer"] = ({"workoutScheduleId": None},)
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: fake)
    out, code = owner_click(_app(store), "undo", {"proposal_id": pid})
    assert code == 200 and out["complete"] is False, out
    assert day.isoformat() in out["proposal"]["uncertain_days"], out
    assert out["proposal"]["status"] != "undone"
    assert "NOT complete" in out["result"]


def test_probe_web_undo_refused_content_is_not_ok(store, today, monkeypatch):
    day = today + timedelta(days=2)
    fake = _Probe()
    w1, pid, new = _swap(store, today, fake, day)
    fake.data["library"][w1]["workoutSegments"][0]["workoutSteps"][0]["endConditionValue"] = 14400.0
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: fake)
    out, code = owner_click(_app(store), "undo", {"proposal_id": pid})
    assert out.get("ok") is False and out.get("complete") is False, out
    assert _on_day(fake, day) == [new]


def test_probe_card_can_undo_real_adapter_with_replaces(store, today, monkeypatch):
    import garminconnect
    day = today + timedelta(days=2)
    fake = _Probe()
    w1, pid, new = _swap(store, today, fake, day)
    monkeypatch.setattr(garmin, "adapter_class", lambda: garminconnect.Garmin)
    assert server._proposal_view(plan.read(pid, store))["can_undo"] is False


# ── the fixture ──────────────────────────────────────────────────────────────

def test_probe_fixture_deleted_workout_is_not_read_back(store, today):
    """FakeGarmin.delete_workout must make the workout unreadable, as on the
    real account. With the ACCOUNT_LIBRARY fallback, a workout that a test
    deletes through any double is still read back from the account copy."""
    place_through_the_app(store, today + timedelta(days=2), "easy", today=today, duration_min=40,
                          workout_id=4242, schedule_id=777)
    f = FakeGarmin()
    f.delete_workout(4242)
    with pytest.raises(RuntimeError):
        f.get_workout_by_id(4242)


def test_probe_fixture_deleted_workout_is_not_conditionally_scheduled(store, today):
    place_through_the_app(store, today + timedelta(days=2), "easy", today=today, duration_min=40,
                          workout_id=4243, schedule_id=778)
    f = FakeGarmin()
    dto = f.get_workout_by_id(4243)
    digest = garmin.content_digest(dto)
    f.delete_workout(4243)
    assert f.conditional_schedule_workout(4243, today.isoformat(), digest) is False


def test_probe_fixture_account_library_is_per_test():
    assert ACCOUNT_LIBRARY == {}
