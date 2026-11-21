"""Risk-based failure-response matrix (Owner decision, process item 2).

The cross-cutting view of `docs/WRITER_CONTRACTS.md`, one effect at a time.
For each one, the response classes that carry risk:

- exact success;
- a malformed or truthy receipt;
- a falsy answer that is not `False`;
- an exception before anything was sent;
- an exception after the provider may have acted;
- a crash after the effect but before the save.

Every case asserts three things together:

- the durable state: writer event outcome, claims and proposal fields;
- the double's remote state: library or calendar;
- the follow-on actions that are prohibited: no dependent schedule, no
  restore, no push where one is prohibited, no blind re-send on the next
  apply or undo.

No quota: a class an effect cannot meaningfully receive is left out, and the
reason is said. Single-path behaviour already pinned elsewhere (for example
`test_cancellation_contract.py`) is not repeated case by case. Garmin is
always a double; nothing touches a network.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import owner_apply, owner_undo, seed_current_evidence
from runspector import plan
from runspector.store import Store
from test_cancellation_contract import _calls, _Cancel, _claims, _Crash, _events, _on_day, _place

SCHED = plan.SCHEDULE_CLAIM_BASE - 0
RESTORE = plan.RESTORE_CLAIM_INDEX


class _Matrix(_Cancel):
    """Per effect, `data["m_<effect>"]` picks the answer: None = the double's
    own; ("answer", v) = acts, then answers v; "raise_before" = refused
    connection, nothing done; "raise_after" = acts, then the answer is lost
    (read timeout); "decline" (restore only) = exactly False, nothing done;
    "deny_before" (upload only) = a `write_guard.Denied`, nothing done."""

    def _mode(self, effect):
        return self.data.get(f"m_{effect}")

    def upload_workout(self, workout_json):
        m = self._mode("upload")
        if m == "raise_before":
            self._n("upload")
            raise ConnectionRefusedError("refused")
        if m == "deny_before":
            from runspector import write_guard
            self._n("upload")
            raise write_guard.Denied("refused before the request")
        res = super().upload_workout(workout_json)
        if m == "raise_after":
            raise TimeoutError("read timed out")
        return m[1] if isinstance(m, tuple) else res

    def schedule_workout(self, workout_id, date_str):
        m = None if self.data.get("_restoring") else self._mode("schedule")
        if m == "raise_before":
            self._n("schedule")
            raise ConnectionRefusedError("refused")
        res = super().schedule_workout(workout_id, date_str)
        if m == "raise_after":
            raise TimeoutError("read timed out")
        return m[1] if isinstance(m, tuple) else res

    def conditional_schedule_workout(self, workout_id, date_str, expected_digest):
        m = self._mode("restore")
        self._n("restore")
        if m == "decline":
            return False
        if m == "raise_before":
            raise ConnectionRefusedError("refused")
        self.data["_restoring"] = True
        try:
            res = super(_Cancel, self).conditional_schedule_workout(workout_id, date_str,
                                                                    expected_digest)
        finally:
            self.data["_restoring"] = False
        if m == "raise_after":
            raise TimeoutError("read timed out")
        return m[1] if isinstance(m, tuple) else res

    def push_workout_to_device(self, workout_id=None, device_id=None):
        m = self._mode("push")
        self._n("push")
        if m == "raise_before":
            raise ConnectionRefusedError("refused")
        res = super().push_workout_to_device(workout_id, device_id)
        return m[1] if isinstance(m, tuple) else res


def _ops(store, pid, op):
    return [e["outcome"] for e in _events(store, pid, op)]


def _session(store, today, offset=2):
    seed_current_evidence(store, today)
    day = today + timedelta(days=offset)
    return day, plan.propose(store, "easy", duration_min=40, day=day, today=today)["id"]


def _library(fake):
    return len(fake.data.get("library", {}))


# ── upload ──────────────────────────────────────────────────────────────────

UPLOAD = [
    pytest.param(("answer", {"workoutId": "007"}), "unknown", id="malformed-id"),
    pytest.param(("answer", "OK"), "unknown", id="truthy-string"),
    pytest.param(("answer", {"workoutId": True}), "unknown", id="truthy-bool-id"),
    pytest.param(("answer", None), "unknown", id="falsy-None"),
    pytest.param(("answer", {}), "unknown", id="falsy-dict"),
    # R1-01A R4-T4 (Owner decision 2026-11-21, Option A): a refused
    # connection is a class-name hint, not proof that nothing was created -
    # the upload stays unknown and is never sent again (was "released").
    # The released class is kept, for the one proof there is: a `Denied`.
    pytest.param("raise_before", "unknown", id="exception-before-send"),
    pytest.param("deny_before", "released", id="denied-before-send"),
    pytest.param("raise_after", "unknown", id="exception-after-send"),
]


def test_upload_exact_success(store, today):
    fake = _Matrix()
    day, pid = _session(store, today)
    out = owner_apply(store, fake, pid, today=today)
    it = out["items"][0]
    assert _ops(store, pid, "upload") == ["confirmed"] and _claims(store, pid)[0] == "done"
    assert it["workout_id"] and _library(fake) == 1 and _on_day(fake, day) == [it["workout_id"]]
    assert _ops(store, pid, "device_push_request") == ["confirmed"]


@pytest.mark.parametrize("mode,claim", UPLOAD)
def test_upload_response_classes(store, today, mode, claim):
    fake = _Matrix()
    day, pid = _session(store, today)
    fake.data["m_upload"] = mode
    out = owner_apply(store, fake, pid, today=today)
    it = plan.read(pid, store)["items"][0]
    assert _ops(store, pid, "upload") == ["unknown"]
    # The double stored it unless the connection was refused before sending.
    nothing = mode in ("raise_before", "deny_before")
    assert _library(fake) == (0 if nothing else 1)
    # Prohibited: no schedule and no push after an upload without a receipt.
    assert _calls(fake, "schedule") == 0 and _calls(fake, "push") == 0, out
    if claim == "released":
        assert 0 not in _claims(store, pid) and not it.get("upload_unknown")
        fake.data["m_upload"] = None
        out = owner_apply(store, fake, pid, today=today)       # a proven no-op may retry
        assert _calls(fake, "upload") == 2 and _library(fake) == 1 and \
            _on_day(fake, day) == [out["items"][0]["workout_id"]]
    else:
        assert _claims(store, pid)[0] == "unknown" and it["upload_unknown"] is True
        assert not it.get("workout_id")
        fake.data["m_upload"] = None
        owner_apply(store, fake, pid, today=today)             # never uploaded again
        assert _calls(fake, "upload") == 1 and _library(fake) == (0 if nothing else 1) and \
            _on_day(fake, day) == []


def test_upload_crash_after_the_receipt_before_the_save(store, today, monkeypatch):
    fake = _Matrix()
    day, pid = _session(store, today)
    # R1-01A R4-AI-01: the claim and the record are one call now
    # (`record_claimed_workout`, one transaction); the crash is put in place
    # of it - the same point, after the receipt (was `record_proposal_item`).
    real = Store.record_claimed_workout

    def die(self, proposal_id, index, workout_id, **kw):
        if index == 0:
            raise _Crash()
        return real(self, proposal_id, index, workout_id, **kw)
    monkeypatch.setattr(Store, "record_claimed_workout", die)
    with pytest.raises(_Crash):
        owner_apply(store, fake, pid, today=today)
    monkeypatch.setattr(Store, "record_claimed_workout", real)
    assert _ops(store, pid, "upload") == ["confirmed"] and _library(fake) == 1
    fresh = Store(store.path)
    assert _claims(fresh, pid)[0] == "sending"
    fresh.reap_stale_claims(minutes=-1)
    assert _claims(fresh, pid)[0] == "unknown", "a request on the wire is never freed"
    out = owner_apply(fresh, fake, pid, today=today)
    assert _calls(fake, "upload") == 1 and _calls(fake, "schedule") == 0, out
    assert plan.read(pid, fresh)["items"][0]["upload_unknown"] is True


# ── schedule (ordinary) ─────────────────────────────────────────────────────
# A push after an UNKNOWN schedule is open reviewer question F-A01b and is not
# asserted here either way.

SCHEDULE = [
    pytest.param(("answer", {"workoutScheduleId": "007"}), "unknown", id="malformed-id"),
    pytest.param(("answer", "OK"), "unknown", id="truthy-string"),
    pytest.param(("answer", None), "unknown", id="falsy-None"),
    pytest.param(("answer", {}), "unknown", id="falsy-dict"),
    # R1-01A R4-AH-04: a refused connection is only a class-name hint, not
    # proof - the claim is KEPT (was "released", a retry); nothing is
    # scheduled again although, here, nothing was filed.
    pytest.param("raise_before", "kept", id="exception-before-send"),
    pytest.param("raise_after", "unknown", id="exception-after-send"),
]


@pytest.mark.parametrize("mode,claim", SCHEDULE)
def test_schedule_response_classes(store, today, mode, claim):
    fake = _Matrix()
    day, pid = _session(store, today)
    fake.data["m_schedule"] = mode
    owner_apply(store, fake, pid, today=today)
    it = plan.read(pid, store)["items"][0]
    assert _ops(store, pid, "upload") == ["confirmed"] and _ops(store, pid, "schedule") == ["unknown"]
    assert not it.get("schedule_id")
    on_day = _on_day(fake, day)
    if claim == "kept":                                          # R1-01A R4-AH-04
        assert on_day == [] and _claims(store, pid)[SCHED] == "unknown"
        assert it["schedule_unknown"] is True
        fake.data["m_schedule"] = None
        owner_apply(store, fake, pid, today=today)             # never scheduled again
        assert _calls(fake, "schedule") == 1 and _calls(fake, "upload") == 1
        assert _on_day(fake, day) == [] and _ops(store, pid, "schedule") == ["unknown"]
        assert day.isoformat() in plan.read(pid, store)["uncertain_days"]
    elif claim == "released":
        assert on_day == [] and SCHED not in _claims(store, pid)
        fake.data["m_schedule"] = None
        owner_apply(store, fake, pid, today=today)             # a proven no-op may retry
        assert _calls(fake, "schedule") == 2 and _calls(fake, "upload") == 1
        assert _on_day(fake, day) == [it["workout_id"]]
        assert _ops(store, pid, "schedule") == ["unknown", "confirmed"]
    else:
        assert on_day == [it["workout_id"]], "Garmin filed it: the answer proves nothing"
        assert _claims(store, pid)[SCHED] == "unknown" and it["schedule_unknown"] is True
        fake.data["m_schedule"] = None
        owner_apply(store, fake, pid, today=today)             # never scheduled again
        assert _calls(fake, "schedule") == 1 and _calls(fake, "upload") == 1
        assert _on_day(fake, day) == [it["workout_id"]]
        assert day.isoformat() in plan.read(pid, store)["uncertain_days"]


def test_schedule_crash_after_the_receipt_before_the_save(store, today, monkeypatch):
    fake = _Matrix()
    day, pid = _session(store, today)
    # R1-01A R4-AI-01: the claim and the record are one call now
    # (`record_claimed_workout`, one transaction); the crash is put in place
    # of it - the same point, after the receipt (was `record_proposal_item`).
    real = Store.record_claimed_workout

    def die(self, proposal_id, index, workout_id, **kw):
        if index == SCHED:
            raise _Crash()
        return real(self, proposal_id, index, workout_id, **kw)
    monkeypatch.setattr(Store, "record_claimed_workout", die)
    with pytest.raises(_Crash):
        owner_apply(store, fake, pid, today=today)
    monkeypatch.setattr(Store, "record_claimed_workout", real)
    assert _ops(store, pid, "schedule") == ["confirmed"] and len(_on_day(fake, day)) == 1
    assert _calls(fake, "push") == 0, "the crash came before the push"
    fresh = Store(store.path)
    fresh.reap_stale_claims(minutes=-1)
    assert _claims(fresh, pid)[SCHED] == "unknown"
    owner_apply(fresh, fake, pid, today=today)
    assert _calls(fake, "schedule") == 1 and len(_on_day(fake, day)) == 1


# ── schedule via conditional restoration (undo) ─────────────────────────────

def _applied_change(store, today, fake):
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "change", "kind": "easy",
                                     "minutes": 30}], today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    fake.data["calls"] = {}
    return day, w1, p["id"], out["items"][0]["workout_id"]


RESTORE_CASES = [
    pytest.param("decline", "proven", id="exact-False"),
    pytest.param(("answer", {"workoutScheduleId": None}), "unknown", id="malformed-id"),
    pytest.param(("answer", "OK"), "unknown", id="truthy-string"),
    pytest.param(("answer", None), "unknown", id="falsy-None"),
    pytest.param(("answer", {}), "unknown", id="falsy-dict"),
    # R1-01A R4-AI-05: a refused connection is only a class-name hint, not
    # proof - the put-back is UNCLEAR and its claim KEPT (was "proven":
    # "nothing was written", claim released); never sent again although,
    # here, nothing was filed. Only the exact False (`Denied`) proves it.
    pytest.param("raise_before", "kept", id="exception-before-send"),
    pytest.param("raise_after", "unknown", id="exception-after-send"),
]


def _undo_schedules(store, pid):
    return [e["outcome"] for e in _events(store, pid, "schedule") if e["action"] == "undo"]


def test_restore_exact_success(store, today):
    fake = _Matrix()
    day, w1, pid, new = _applied_change(store, today, fake)
    out = owner_undo(store, fake, pid, today=today)
    assert out["status"] == "undone" and _on_day(fake, day) == [w1]
    assert _undo_schedules(store, pid) == ["confirmed"] and RESTORE not in _claims(store, pid)
    assert plan.read(pid, store)["replaces"][0]["restored"] is True


@pytest.mark.parametrize("mode,kind", RESTORE_CASES)
def test_restore_response_classes(store, today, mode, kind):
    fake = _Matrix()
    day, w1, pid, new = _applied_change(store, today, fake)
    fake.data["m_restore"] = mode
    out = owner_undo(store, fake, pid, today=today)
    r = plan.read(pid, store)["replaces"][0]
    assert out.get("status") != "undone" and _calls(fake, "restore") == 1
    assert _undo_schedules(store, pid) == ["unknown"]
    assert [e["outcome"] for e in _events(store, pid) if e["action"] == "undo"
            and e["operation"] == "unschedule"] == ["confirmed"], "the replacement came off"
    if kind == "proven":
        assert _on_day(fake, day) == [] and r.get("restored") is not True
        assert r.get("restored") != "unknown" and RESTORE not in _claims(store, pid)
        assert any("nothing was written" in w for w in out["warnings"]), out["warnings"]
    elif kind == "kept":                                         # R1-01A R4-AI-05
        assert _on_day(fake, day) == []
        assert r["restored"] == "unknown" and _claims(store, pid)[RESTORE] == "unknown"
        text = " ".join(out["warnings"])
        assert "nothing was written" not in text and "yourself" not in text, out["warnings"]
        fake.data["m_restore"] = None
        owner_undo(store, fake, pid, today=today)              # never re-sent
        assert _calls(fake, "restore") == 1 and _on_day(fake, day) == []
    else:
        assert _on_day(fake, day) == [w1], "Garmin may have put it back"
        assert r["restored"] == "unknown" and _claims(store, pid)[RESTORE] == "unknown"
        fake.data["m_restore"] = None
        owner_undo(store, fake, pid, today=today)              # never re-sent
        assert _calls(fake, "restore") == 1 and _on_day(fake, day) == [w1]
        # Prohibited: the replacement is not placed again beside a session that may be back.
        placed = _calls(fake, "schedule")      # the put-back's own filing counts there
        owner_apply(store, fake, pid, today=today)
        assert _calls(fake, "schedule") == placed and _calls(fake, "upload") == 0
        assert _on_day(fake, day) == [w1]


def test_restore_crash_after_the_receipt_before_the_save(store, today, monkeypatch):
    fake = _Matrix()
    day, w1, pid, new = _applied_change(store, today, fake)
    real = Store.set_workout_schedule

    def die(self, workout_id, schedule_id, day_, **kw):
        if int(workout_id) == int(w1) and schedule_id is not None:
            raise _Crash()
        return real(self, workout_id, schedule_id, day_, **kw)
    monkeypatch.setattr(Store, "set_workout_schedule", die)
    with pytest.raises(_Crash):
        owner_undo(store, fake, pid, today=today)
    monkeypatch.setattr(Store, "set_workout_schedule", real)
    assert _undo_schedules(store, pid) == ["confirmed"] and _on_day(fake, day) == [w1]
    fresh = Store(store.path)
    assert _claims(fresh, pid)[RESTORE] == "sending"
    placed = _calls(fake, "schedule")          # the put-back's own filing
    owner_undo(fresh, fake, pid, today=today)
    owner_apply(fresh, fake, pid, today=today)
    assert _calls(fake, "restore") == 1 and _calls(fake, "schedule") == placed
    assert _calls(fake, "upload") == 0
    assert _on_day(fake, day) == [w1]


# ── unschedule: apply and undo side by side ─────────────────────────────────

UNSCHEDULE = [
    pytest.param("true", id="exact-True"),
    pytest.param("false", id="exact-False"),
    pytest.param("truthy", id="truthy-dict"),
    pytest.param("falsy", id="falsy-None"),
    pytest.param("raise_before", id="exception-before-send"),
    pytest.param("raise_after", id="exception-after-send"),
]
_UNSCHEDULE_MODE = {"true": {"mode": None}, "false": {"mode": "keep", "answer": False},
                    "truthy": {"mode": "remove", "answer": {"status": "unknown"}},
                    "falsy": {"mode": "keep", "answer": None},
                    "raise_before": {"mode": "refuse_conn"}, "raise_after": {"mode": "timeout"}}


@pytest.mark.parametrize("case", UNSCHEDULE)
def test_unschedule_in_apply(store, today, case):
    fake = _Matrix()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    fake.data["calls"] = {}
    fake.data.update(_UNSCHEDULE_MODE[case])
    owner_apply(store, fake, p["id"], today=today)
    r = plan.read(p["id"], store)["replaces"][0]
    outcome = _ops(store, p["id"], "unschedule")
    if case == "true":
        assert outcome == ["confirmed"] and r["removed"] is True
        assert _calls(fake, "upload") == 1 and w1 not in _on_day(fake, day)
        return
    assert outcome == ["unknown"] and r["removed"] is None
    # Prohibited: the dependent replacement is neither uploaded nor scheduled.
    assert _calls(fake, "upload") == 0 and _calls(fake, "schedule") == 0
    assert _on_day(fake, day) == ([] if case == "truthy" else [w1])
    fake.data.update(mode=None)
    owner_apply(store, fake, p["id"], today=today)
    resend = case in ("false", "raise_before")                # proven no-effect only
    assert _calls(fake, "cancel") == (2 if resend else 1)
    assert _calls(fake, "upload") == (1 if resend else 0)


@pytest.mark.parametrize("case", UNSCHEDULE)
def test_unschedule_in_undo(store, today, case):
    fake = _Matrix()
    day, w1, pid, new = _applied_change(store, today, fake)
    fake.data.update(_UNSCHEDULE_MODE[case])
    out = owner_undo(store, fake, pid, today=today)
    ev = [e["outcome"] for e in _events(store, pid) if e["action"] == "undo"
          and e["operation"] == "unschedule"]
    if case == "true":
        assert ev == ["confirmed"] and out["status"] == "undone" and _on_day(fake, day) == [w1]
        return
    assert ev == ["unknown"] and out.get("status") != "undone"
    # Prohibited: nothing is put back while the replacement is not confirmed off.
    assert _calls(fake, "restore") == 0
    assert plan.read(pid, store)["items"][0]["schedule_id"], "still placed as far as we know"
    assert out["uncertain_days"] == [day.isoformat()]
    fake.data.update(mode=None)
    owner_undo(store, fake, pid, today=today)
    resend = case in ("false", "raise_before")
    assert _calls(fake, "cancel") == (2 if resend else 1)
    assert _calls(fake, "restore") == (1 if resend else 0)


# ── device push request ─────────────────────────────────────────────────────
# A request, never proof of delivery: its answer is not interpreted. The
# "before/after send" split carries no risk here (no claim, nothing to place
# twice), so one exception class stands for both.

@pytest.mark.parametrize("mode", [None, ("answer", None), ("answer", "OK"), ("answer", {})],
                         ids=["double", "falsy-None", "truthy-string", "falsy-dict"])
def test_push_is_a_request_whatever_it_answers(store, today, mode):
    fake = _Matrix()
    day, pid = _session(store, today)
    fake.data["m_push"] = mode
    out = owner_apply(store, fake, pid, today=today)
    assert _ops(store, pid, "device_push_request") == ["confirmed"]
    assert out["items"][0]["pushed"] is True
    text = plan.describe_result(out)
    assert "device delivery requested; receipt unknown" in text, text
    assert "delivered" not in text.replace("delivery requested", "")


def test_push_exception_is_not_retried_and_changes_no_calendar(store, today):
    fake = _Matrix()
    day, pid = _session(store, today)
    fake.data["m_push"] = "raise_before"
    out = owner_apply(store, fake, pid, today=today)
    assert _ops(store, pid, "device_push_request") == ["unknown"]
    assert out["items"][0]["pushed"] is False and len(_on_day(fake, day)) == 1
    assert "Device receipt unknown" in plan.describe_result(out)
    assert not plan.read(pid, store).get("uncertain_days"), "a push changes no calendar entry"
    owner_apply(store, fake, pid, today=today)
    assert _calls(fake, "push") == 1 and _calls(fake, "schedule") == 1


def test_no_push_after_a_content_mismatch(store, today):
    class Altered(_Matrix):
        def get_workout_by_id(self, workout_id):
            dto = dict(super().get_workout_by_id(workout_id))
            dto["workoutSegments"] = []
            return dto
    fake = Altered()
    day, pid = _session(store, today)
    out = owner_apply(store, fake, pid, today=today)
    assert any(w.startswith("MISMATCH") for w in out["warnings"]), out["warnings"]
    assert _calls(fake, "schedule") == 0 and _calls(fake, "push") == 0 and _on_day(fake, day) == []
    assert _ops(store, pid, "device_push_request") == [] and _ops(store, pid, "schedule") == []
