"""R1-01A, final independent audit of 3a55300 (2026-11-21): AJ-01 .. AJ-08.
The auditor's probes are kept as tests that require the SAFE / HONEST
behaviour. The real-SIGKILL tests (AJ-01, AJ-02) are `test_r4_aj_sigkill.py`.

- AJ-06: an undo of a change decides BEFORE any write which sessions it
  takes off, which it puts back and whether one is uncertain; when taking
  the others off would leave a day emptier than approved, it refuses whole.
- AJ-01 (T3): UNRESOLVED (Owner decision, Option A). The one file save
  carries `undone_at`; a complete undo killed AT that save is not terminal
  (pinned as it is); unreachable with the pinned adapter
  (`test_r4_aj01_unresolved`); the window bounded in `test_r4_aj_sigkill`.
- T5: per-effect facts (`item_effects`), pure. Policy upgrade on a history
  with an unresolved effect: refused.
- T2: every per-session decision of the undo is made before its first write.
- AJ-02: an approval is consumed in its validating transaction.
- AJ-03: `doctor` never tells the athlete to schedule by hand a session
  Garmin confirmed or may have filed.
- AJ-04 / AJ-05 / AJ-07: truthful, consistent texts.
- AJ-08: a test that reaches `_moved_on_by`'s record-empty branch.

Every crash is an injected `BaseException`; Garmin is a FakeGarmin-derived
double; no network.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from conftest import FakeGarmin, init_writer, owner_apply, owner_token, owner_undo, seed_current_evidence
from reproduce_dependencies import _sync_mirror
from runspector import paths, plan, write_guard
from runspector.store import Store
from test_cancellation_contract import _calls, _Cancel, _Crash, _on_day, _place


class _Die(BaseException):
    """The process dies here."""


# ── AJ-06: decided before any write, refused whole ───────────────────────────

class _SecondScheduleTimeout(_Cancel):
    """The `arm`-th scheduling: Garmin files it (or not) and the answer is
    lost as a `TimeoutError` (AH-04: `schedule_unknown`)."""

    def schedule_workout(self, workout_id, date_str):
        n = self.data.setdefault("sched_n", 0) + 1
        self.data["sched_n"] = n
        out = super().schedule_workout(workout_id, date_str)
        if self.data.get("arm") and n == self.data["arm"]:
            if self.data.get("files", True) is False:
                for k, s in list(self.data.get("schedule", {}).items()):
                    if int(s["workoutId"]) == int(workout_id) and s["date"] == date_str[:10]:
                        del self.data["schedule"][k]
            raise TimeoutError("read timed out")
        return out


def _two_session_change(store, today, fake):
    d1, w1, s1 = _place(store, today, fake, 2)
    d2, w2, s2 = _place(store, today, fake, 4)
    p = plan.propose_change(store, [
        {"schedule_id": s1, "action": "change", "kind": "easy", "minutes": 30},
        {"schedule_id": s2, "action": "change", "kind": "easy", "minutes": 25}], today=today)
    return d1, d2, w1, w2, p


@pytest.mark.parametrize("files", [True, False], ids=["filed", "not-filed"])
def test_aj06_p08_an_uncertain_session_refuses_the_whole_undo_before_any_write(store, today,
                                                                              files):
    """The auditor's p08: a two-session change whose SECOND scheduling lost
    its answer (filed or not). The undo would take the first day's
    replacement off and then put nothing back (only whole): D1 empty, with
    no undo that could ever fill it. Now refused whole, nothing written."""
    fake = _SecondScheduleTimeout()
    d1, d2, w1, w2, p = _two_session_change(store, today, fake)
    fake.data["arm"] = fake.data["sched_n"] + 2
    fake.data["files"] = files
    owner_apply(store, fake, p["id"], today=today)
    x1 = plan.read(p["id"], store)["items"][0]["workout_id"]
    assert _on_day(fake, d1) == [x1]
    fake.data["arm"] = None
    fake.data["calls"] = {}
    u = owner_undo(store, fake, p["id"], today=today)
    end = {"d1": _on_day(fake, d1), "cancels": _calls(fake, "cancel"),
           "restores": _calls(fake, "restore"), "status": plan.read(p["id"], store)["status"]}
    assert end == {"d1": [x1], "cancels": 0, "restores": 0, "status": "applied"}, (end, u)
    err = u.get("error") or ""
    assert err.startswith("undo refused, nothing was changed"), u
    assert "emptier than you approved" in err and d2.isoformat() in err, u
    assert "may be on your calendar - look there first" not in plan.describe_undo(u)
    # the second undo answers the same, and D1 still holds the replacement
    again = owner_undo(store, fake, p["id"], today=today)
    assert again.get("error", "").startswith("undo refused") and _on_day(fake, d1) == [x1]


def test_aj06_a_lost_record_in_a_two_session_change_refuses_whole(store, today, monkeypatch):
    """The AI-01 state (`placed_unrecorded`) in the second session of a
    two-session change: the same whole refusal, worded as confirmed."""
    fake = _Cancel()
    d1, d2, w1, w2, p = _two_session_change(store, today, fake)
    real = Store.record_claimed_workout
    n = {"sched": 0}

    def rcw(self, proposal_id, index, workout_id, **kw):
        if kw.get("schedule_id") is not None:
            n["sched"] += 1
            if n["sched"] == 2:
                self.record_proposal_item(proposal_id, index, workout_id)
                raise _Die()
        return real(self, proposal_id, index, workout_id, **kw)
    with monkeypatch.context() as m:
        m.setattr(Store, "record_claimed_workout", rcw)
        with pytest.raises(_Die):
            owner_apply(store, fake, p["id"], today=today)
    s2 = Store(store.path)
    r = plan.read(p["id"], s2)
    assert r["items"][1].get("placed_unrecorded") is True, r["items"]
    x1 = r["items"][0]["workout_id"]
    fake.data["calls"] = {}
    u = owner_undo(s2, fake, p["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _calls(fake, "restore") == 0, u
    assert _on_day(fake, d1) == [x1] and len(_on_day(fake, d2)) == 1
    err = u.get("error") or ""
    assert err.startswith("undo refused, nothing was changed"), u
    assert "Garmin confirmed a session of this change on that day" in err, u
    assert "whose outcome Garmin did not confirm" not in err, u
    assert plan.read(p["id"], s2)["status"] == "applied"


def test_aj06_a_session_moved_in_connect_refuses_the_whole_undo(store, today):
    """Predicted before any write too: one replacement of the change was
    moved to another day in Garmin Connect (mirror synced, left alone). Taking
    the other off and putting both old sessions back would place one twice and
    the moved one stays; taking only the other off would leave its day empty
    with nothing put back - refused whole. (A day that has passed cannot be
    reached: the undo approval is day-bound, BC-2.)"""
    fake = _Cancel()
    d1, d2, w1, w2, p = _two_session_change(store, today, fake)
    owner_apply(store, fake, p["id"], today=today)
    r = plan.read(p["id"], store)
    x1, x2 = (it["workout_id"] for it in r["items"])
    s1 = int(r["items"][0]["schedule_id"])
    moved_to = d2 + timedelta(days=1)
    fake.data["schedule"][s1]["date"] = moved_to.isoformat()
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    u = owner_undo(store, fake, p["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _calls(fake, "restore") == 0, u
    assert _on_day(fake, d2) == [x2] and _on_day(fake, moved_to) == [x1]
    err = u.get("error") or ""
    assert err.startswith("undo refused, nothing was changed"), u
    assert f"moved to {moved_to.isoformat()}" in err, u
    assert plan.read(p["id"], store)["status"] == "applied"


def test_aj06_an_unsettled_earlier_put_back_refuses_the_whole_undo(store, today):
    """Contract level (the restore claim is written directly): an earlier
    put-back of this change has no settled outcome while sessions of it
    would be taken off - refused whole, nothing written."""
    fake = _Cancel()
    d1, d2, w1, w2, p = _two_session_change(store, today, fake)
    owner_apply(store, fake, p["id"], today=today)
    r = plan.read(p["id"], store)
    x1, x2 = (it["workout_id"] for it in r["items"])
    assert store.claim_proposal_item(p["id"], plan.RESTORE_CLAIM_INDEX)
    store.mark_proposal_item_unknown(p["id"], plan.RESTORE_CLAIM_INDEX)
    fake.data["calls"] = {}
    u = owner_undo(store, fake, p["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _calls(fake, "restore") == 0, u
    assert _on_day(fake, d1) == [x1] and _on_day(fake, d2) == [x2]
    err = u.get("error") or ""
    assert err.startswith("undo refused, nothing was changed"), u
    assert "an earlier put-back of this change has no settled outcome" in err, u


def test_aj06_control_a_complete_two_session_undo_still_works(store, today):
    """Control: nothing uncertain, nothing left alone - both come off, both
    old sessions go back, the change closes."""
    fake = _Cancel()
    d1, d2, w1, w2, p = _two_session_change(store, today, fake)
    owner_apply(store, fake, p["id"], today=today)
    u = owner_undo(store, fake, p["id"], today=today)
    assert u["status"] == "undone" and _on_day(fake, d1) == [w1] and _on_day(fake, d2) == [w2], u


# ── AJ-01: a complete undo is terminal in one durable step ───────────────────

def _addition(store, today, fake, offset=3):
    seed_current_evidence(store, today)
    day = today + timedelta(days=offset)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied" and out["items"][0]["schedule_id"], out
    return day, p["id"], out["items"][0]["workout_id"]


def _change(store, today, fake):
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "change",
                                     "kind": "easy", "minutes": 30}], today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied" and not out.get("error"), out
    return day, w1, p["id"], out["items"][0]["workout_id"]


@pytest.mark.parametrize("kind", ["addition", "change"])
def test_aj01_unresolved_a_complete_undo_killed_at_its_save_is_not_terminal(store, today,
                                                                             monkeypatch,
                                                                             kind):
    """AJ-01 / Codex T3 - UNRESOLVED (Owner decision 2026-11-21, Option A:
    left open, disclosed and bounded; register, WRITER_CONTRACTS): the
    auditor's p01. Reached only through a capable test double - the pinned
    adapter cannot cancel (`test_r4_aj01_unresolved`). The undo
    completed on Garmin and the process dies at the one file save that
    carries `undone_at`. Without new persisted state the completion cannot be
    told apart from the R4-03 crashed-undo state that `reproduce_replay_race`
    requires to stay re-appliable, so the proposal is NOT terminal. Pinned
    here exactly as it is - this test fails if the behaviour changes either
    way, so the decision cannot drift unseen. What stays safe: no duplicate
    on the day (the change's replacement is held by its put-back), and a
    later apply of the addition puts back exactly ONE session."""
    fake = _Cancel()
    if kind == "addition":
        day, pid, new = _addition(store, today, fake)
        before = []
    else:
        day, w1, pid, new = _change(store, today, fake)
        before = [w1]
    real = paths.write_authority_json

    def w(path, data, db=None):
        if isinstance(data, dict) and data.get("undone_at"):
            raise _Die()
        return real(path, data, db)
    with monkeypatch.context() as m:
        m.setattr(paths, "write_authority_json", w)
        with pytest.raises(_Die):
            owner_undo(store, fake, pid, today=today)
    assert _on_day(fake, day) == before
    s2 = Store(store.path)
    p = plan.read(pid, s2)
    fake.data["calls"] = {}
    a = owner_apply(s2, fake, pid, today=today)
    seen = {"status": p["status"], "pending": plan.pending_of(p),
            "schedules": _calls(fake, "schedule"), "cancels": _calls(fake, "cancel"),
            "on_day": _on_day(fake, day)}
    if kind == "addition":
        # Re-appliable (the R4-03 contract): one session back, never two.
        assert seen == {"status": "applied", "pending": 1, "schedules": 1, "cancels": 0,
                        "on_day": [a["items"][0]["workout_id"]]}, (seen, a)
    else:
        # The replacement is held: the old session is back, nothing beside it.
        assert seen == {"status": "applied", "pending": 1, "schedules": 0, "cancels": 0,
                        "on_day": before}, (seen, a)
        assert (a.get("error") or "").startswith("not complete"), a


def _everything(store):
    """Every row of every table, and every proposal file's bytes."""
    with store._conn() as c:
        names = [r["name"] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        rows = {n: sorted(map(tuple, c.execute(f'SELECT * FROM "{n}"')), key=repr)
                for n in names}
    files = {f.name: f.read_bytes() for f in sorted(paths.proposals_dir().glob("*.json"))}
    return rows, files


@pytest.mark.parametrize("kind", ["addition", "change"])
def test_aj01_unresolved_the_interrupted_undo_notice_writes_nothing(store, today, monkeypatch,
                                                                    kind):
    """R1-01A R4-T3-notice: the notice is DERIVED on read (the undo's
    confirmed cancellation in the ledger, the proposal still `applied`).
    Reading it through every surface - `plan.read`, `interrupted_undo`, the
    API view, `describe_result`, `doctor` - leaves every table and every
    proposal file byte-identical, and the file never carries it."""
    import contextlib
    import io

    from runspector import cli
    from runspector.web import server
    fake = _Cancel()
    if kind == "addition":
        day, pid, new = _addition(store, today, fake)
    else:
        day, w1, pid, new = _change(store, today, fake)
    real = paths.write_authority_json

    def w(path, data, db=None):
        if isinstance(data, dict) and data.get("undone_at"):
            raise _Die()
        return real(path, data, db)
    with monkeypatch.context() as m:
        m.setattr(paths, "write_authority_json", w)
        with pytest.raises(_Die):
            owner_undo(store, fake, pid, today=today)
    monkeypatch.setattr(paths, "db_path", lambda: store.path)
    before = _everything(store)
    r = plan.read(pid, store)
    cut = plan.interrupted_undo(store, r)
    view = server._proposal_view(r)
    text = plan.describe_result(r)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            cli.main(["doctor", "--offline"])
        except SystemExit:
            pass
    assert [x["workout_id"] for x in cut] == [new], cut
    assert view["interrupted_undo"] and "did not finish" in text and "did not finish" in buf.getvalue()
    assert _everything(store) == before
    on_file = json.loads((paths.proposals_dir() / f"{pid}.json").read_text())
    assert "interrupted_undo" not in on_file and "effects" not in on_file


def test_aj01_unresolved_no_notice_after_a_complete_undo_or_a_re_apply(store, today, monkeypatch):
    """Controls: a complete undo is `undone` - no notice; in the window, a
    fresh owner apply that puts the session back ends the notice (the
    ledger's last confirmed event is that scheduling)."""
    fake = _Cancel()
    day, pid, new = _addition(store, today, fake)
    assert owner_undo(store, fake, pid, today=today)["status"] == "undone"
    assert "interrupted_undo" not in plan.read(pid, store)
    day2, pid2, new2 = _addition(store, today, fake, offset=5)
    real = paths.write_authority_json

    def w(path, data, db=None):
        if isinstance(data, dict) and data.get("undone_at"):
            raise _Die()
        return real(path, data, db)
    with monkeypatch.context() as m:
        m.setattr(paths, "write_authority_json", w)
        with pytest.raises(_Die):
            owner_undo(store, fake, pid2, today=today)
    assert plan.read(pid2, store)["interrupted_undo"][0]["workout_id"] == new2
    owner_apply(store, fake, pid2, today=today)
    assert "interrupted_undo" not in plan.read(pid2, store)


def test_aj01_the_undone_state_is_written_once(store, today, monkeypatch):
    """One file save carries the outcome AND `undone_at` - never a save
    without it followed by a second one."""
    fake = _Cancel()
    day, pid, new = _addition(store, today, fake)
    real = paths.write_authority_json
    saves = []

    def w(path, data, db=None):
        if str(path).endswith(f"{pid}.json"):
            saves.append(bool(isinstance(data, dict) and data.get("undone_at")))
        return real(path, data, db)
    with monkeypatch.context() as m:
        m.setattr(paths, "write_authority_json", w)
        u = owner_undo(store, fake, pid, today=today)
    assert u["status"] == "undone" and saves == [True], saves
    # No other durable state is written for it: the claims are the upload's.
    from test_cancellation_contract import _claims
    assert _claims(store, pid) == {0: "done"}, _claims(store, pid)


def test_aj01_an_incomplete_undo_never_reads_terminal(store, today):
    """Control: a refused undo never reads `undone` - the ledger does not
    prove it complete."""
    fake = _SecondScheduleTimeout()
    d1, d2, w1, w2, p = _two_session_change(store, today, fake)
    fake.data["arm"] = fake.data["sched_n"] + 2
    owner_apply(store, fake, p["id"], today=today)
    fake.data["arm"] = None
    owner_undo(store, fake, p["id"], today=today)
    r = plan.read(p["id"], store)
    assert r["status"] == "applied" and not r.get("undone_at"), r


def test_aj01_a_change_filed_by_the_coach_is_written_once(store, today, monkeypatch):
    """Two-write review: `propose_change` wrote the proposal and then wrote it
    again to add `filed_by`; one save now carries it."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    real = paths.write_authority_json
    saves = []

    def w(path, data, db=None):
        if "/proposals/" in str(path).replace("\\", "/"):
            saves.append(data.get("filed_by"))
        return real(path, data, db)
    with monkeypatch.context() as m:
        m.setattr(paths, "write_authority_json", w)
        p = plan.propose_change(store, [{"schedule_id": sid1, "action": "change",
                                         "kind": "easy", "minutes": 30}], today=today,
                                filed_by="coach")
    assert saves == ["coach"], saves
    assert plan.read(p["id"], store)["filed_by"] == "coach"


# ── AJ-02: the approval is consumed before the first effect ──────────────────

def test_aj02_the_grant_is_used_before_the_run_starts(store, today, monkeypatch):
    """Inside the run the grant is already 'used'; a death inside the run
    leaves no reusable approval."""
    fake = _Cancel()
    seed_current_evidence(store, today)
    p = plan.propose(store, "easy", duration_min=30, day=today + timedelta(days=3), today=today)
    tok = owner_token(store, p["id"], "apply", today=today)
    from runspector import garmin
    seen = {}

    def upload(client, spec):
        with store._conn() as c:
            seen["state"] = c.execute("SELECT state FROM writer_grants WHERE token=?",
                                      (write_guard._hash(tok),)).fetchone()["state"]
        raise _Die()
    with monkeypatch.context() as m:
        m.setattr(garmin, "upload_workout", upload)
        with pytest.raises(_Die):
            plan.apply(store, fake, p["id"], authorization=tok, today=today)
    assert seen == {"state": "used"}
    again = plan.apply(store, fake, p["id"], authorization=tok, today=today)
    assert again["status"] == "blocked" and "used" in again["error"], again
    assert _calls(fake, "upload") == 0


# ── AJ-03: doctor ────────────────────────────────────────────────────────────

class _ScheduleTimeout(_Cancel):
    def schedule_workout(self, workout_id, date_str):
        self._n("schedule")
        super().schedule_workout(workout_id, date_str)      # Garmin filed it...
        raise TimeoutError("read timed out")                 # ...the answer was lost


def _lost_record_state(store, pid, idx=0):
    p = plan.read(pid, store)
    wid = p["items"][idx]["workout_id"]
    with store._conn() as c:
        c.execute("UPDATE runcoach_workouts SET schedule_id=NULL, scheduled_day=NULL "
                  "WHERE workout_id=?", (wid,))
    return wid


@pytest.mark.parametrize("state", ["placed_unrecorded", "schedule_unknown"])
def test_aj03_p06_doctor_never_tells_to_schedule_a_session_that_may_be_on_the_calendar(
        today, capsys, state):
    """The auditor's p06, plus what doctor says instead."""
    from runspector import cli
    store = Store()
    init_writer(store)
    fake = _ScheduleTimeout() if state == "schedule_unknown" else _Cancel()
    seed_current_evidence(store, today)
    day = today + timedelta(days=3)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    owner_apply(store, fake, p["id"], today=today)
    if state == "placed_unrecorded":
        _lost_record_state(store, p["id"])
    r = plan.read(p["id"], Store(store.path))
    assert r["items"][0].get(state) is True, r["items"][0]
    assert len(_on_day(fake, day)) == 1
    capsys.readouterr()
    cli.main(["doctor", "--offline"])
    out = capsys.readouterr().out
    assert "schedule them in Garmin Connect" not in out, out
    assert "may already be on your calendar" in out and "do not schedule them again" in out, out
    assert day.isoformat() in out, out


def test_aj03_control_an_undone_session_is_still_listed_as_without_a_day(today, capsys):
    """Control: a session this app's own undo confirmed off is in the library
    without a day, as before."""
    from runspector import cli
    store = Store()
    init_writer(store)
    fake = _Cancel()
    day, pid, new = _addition(store, today, fake)
    assert owner_undo(store, fake, pid, today=today)["status"] == "undone"
    capsys.readouterr()
    cli.main(["doctor", "--offline"])
    out = capsys.readouterr().out
    assert "without a day" in out and "may already be on your calendar" not in out, out


def _doctor_out(capsys):
    from runspector import cli
    capsys.readouterr()
    cli.main(["doctor", "--offline"])
    return capsys.readouterr().out


@pytest.mark.parametrize("state", ["placed_unrecorded", "schedule_unknown"])
def test_aj03_the_ledger_decides_when_the_proposal_file_is_gone(today, capsys, state):
    """The ledger half of the rule, alone: the proposal file is gone (swept or
    lost), so no item flag exists - only the writer ledger says Garmin
    CONFIRMED the session on its day (lost record) or may have filed it
    (lost answer). Never "schedule them"."""
    store = Store()
    init_writer(store)
    fake = _ScheduleTimeout() if state == "schedule_unknown" else _Cancel()
    seed_current_evidence(store, today)
    day = today + timedelta(days=3)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    owner_apply(store, fake, p["id"], today=today)
    if state == "placed_unrecorded":
        _lost_record_state(store, p["id"])
    wid = plan.read(p["id"], Store(store.path))["items"][0]["workout_id"]
    (paths.proposals_dir() / f"{p['id']}.json").unlink()
    assert plan.may_be_on_calendar(store).get(wid) == day.isoformat()
    out = _doctor_out(capsys)
    assert "schedule them in Garmin Connect" not in out, out
    assert "may already be on your calendar" in out and day.isoformat() in out, out
    if state == "schedule_unknown":
        assert "upload(s) never gave an answer" not in out, out
        assert "calendar step(s)" in out and "do not repeat them by hand" in out, out


# ── AJ-04: an exact decline of a put-back ────────────────────────────────────

class _DeclineRestore(_Cancel):
    def conditional_schedule_workout(self, workout_id, date_str, expected_digest):
        self._n("restore")
        return False


def test_aj04_p02_an_exactly_declined_put_back_is_not_called_unconfirmed(store, today):
    """The auditor's p02: "nothing was written", and not in the same breath
    "unclear whether your earlier session is back"; no uncertain day, no
    `put_back_unresolved`."""
    fake = _DeclineRestore()
    day, w1, pid, new = _change(store, today, fake)
    u = owner_undo(store, fake, pid, today=today)
    assert _calls(fake, "restore") == 1 and _on_day(fake, day) == []
    text = plan.describe_undo(u) + " " + " ".join(u.get("warnings") or [])
    p = plan.read(pid, store)
    seen = {"says_nothing_written": "nothing was written" in text,
            "says_unconfirmed_back": "unclear whether your earlier session is back" in text,
            "uncertain_days": p.get("uncertain_days") or [],
            "put_back_unresolved": bool(p.get("put_back_unresolved"))}
    assert seen == {"says_nothing_written": True, "says_unconfirmed_back": False,
                    "uncertain_days": [], "put_back_unresolved": False}, (seen, text)
    assert p["status"] == "applied"                         # RV4-05: not established


def test_aj04_a_new_apply_after_the_decline_says_why_it_waits(store, today):
    """Never a quiet success: the replacement waits (the removal is not
    established, RV4-05) and the apply says so as an error, without "may
    have brought it back"."""
    fake = _DeclineRestore()
    day, w1, pid, new = _change(store, today, fake)
    owner_undo(store, fake, pid, today=today)
    fake.data["calls"] = {}
    a = owner_apply(store, fake, pid, today=today)
    assert _calls(fake, "schedule") == 0 and _calls(fake, "upload") == 0
    assert (a.get("error") or "").startswith("not complete"), a
    assert not any("may have brought it back" in w for w in a.get("warnings") or [])


# ── AJ-05: an apply-side cancellation failed with a class-name hint ──────────

class SSLError(Exception):
    """Named like requests'/urllib3's: a TLS failure AFTER the request."""


class _CancelThenSSL(_Cancel):
    def conditional_unschedule_workout(self, scheduled_workout_id, workout_id):
        if self.data.get("ssl_once"):
            self.data["ssl_once"] = False
            self._n("cancel")
            FakeGarmin.conditional_unschedule_workout(self, scheduled_workout_id, workout_id)
            raise SSLError("EOF occurred in violation of protocol")
        return super().conditional_unschedule_workout(scheduled_workout_id, workout_id)


def test_aj05_p07_a_hint_failed_cancellation_is_never_called_still_there(store, today):
    """The auditor's p07, honesty half: Garmin took X off and the answer was
    lost as `SSLError`. Never "it is still on the calendar"; on the next
    apply never "remove it yourself" for an entry that is gone, and the
    replacement is not placed. (The remaining state - X off, Y not placed,
    no in-app reconciliation - is documented, WRITER_CONTRACTS AJ-05.)"""
    fake = _CancelThenSSL()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose_change(store, [{"schedule_id": sid1, "action": "change", "kind": "easy",
                                     "minutes": 30}], today=today)
    fake.data["ssl_once"] = True
    a1 = owner_apply(store, fake, p["id"], today=today)
    assert _on_day(fake, day) == [], "Garmin took X off"
    t1 = " ".join(a1.get("warnings") or [])
    assert "still on the calendar" not in t1, t1
    assert "did not prove whether it came off" in t1, t1
    _sync_mirror(store, fake, today)
    a2 = owner_apply(store, fake, p["id"], today=today)
    t2 = " ".join(a2.get("warnings") or [])
    assert "remove it yourself" not in t2, t2
    assert "may have taken it off" in t2, t2
    assert "was not taken off by this app" not in t2, t2
    assert "may be what took it off" in t2, t2
    assert "perhaps taken off by this change's earlier cancellation" in (a2.get("error") or ""), a2
    assert _on_day(fake, day) == [] and _calls(fake, "schedule") == 1, "only X's own placement"


# ── AJ-07: one day, one truthful line ────────────────────────────────────────

def test_aj07_a_lost_record_is_never_called_unconfirmed_in_the_undo(store, today, monkeypatch):
    """A swap whose replacement Garmin confirmed while the record was lost:
    the undo's lines about that day say confirmed, never "Garmin did not
    confirm the outcome"."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    owner_apply(store, fake, p["id"], today=today)
    _lost_record_state(store, p["id"])
    fake.data["calls"] = {}
    u = owner_undo(store, fake, p["id"], today=today)
    text = (u.get("error") or "") + " " + " ".join(u.get("warnings") or [])
    assert "Garmin confirmed a session of this change on that day" in text, text
    assert "Garmin did not confirm the outcome" not in text, text
    assert _calls(fake, "restore") == 0 and _calls(fake, "cancel") == 0


# ── AJ-08: `_moved_on_by`'s record-empty branch ──────────────────────────────

def test_aj08_moved_on_with_an_empty_record_after_a_movers_lost_put_back(store, today,
                                                                         monkeypatch):
    """P swaps E -> W on D. Q moves W on; Q's apply dies before its
    `taken_off_by` mark. Q's undo puts W back (confirmed) and dies before the
    app's record follows: the record of W is empty, the last scheduling of W
    is Q's confirmed put-back and P's own undo never took it off. P's undo
    must refuse as "a later change moved it on" - decided by the
    record-empty branch (`_moved_on_by`), nothing written."""
    fake = _Cancel()
    day, e, sid_e = _place(store, today, fake, 2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid_e])
    op = owner_apply(store, fake, p["id"], today=today)
    w, sw = op["items"][0]["workout_id"], op["items"][0]["schedule_id"]
    q = plan.propose_change(store, [{"schedule_id": sw, "action": "move",
                                     "day": (day + timedelta(days=1)).isoformat()}], today=today)

    def crash(*a, **k):
        raise _Crash()
    with monkeypatch.context() as m:
        m.setattr(plan, "_mark_taken_off", crash)
        with pytest.raises(_Crash):
            owner_apply(store, fake, q["id"], today=today)
    real = Store.set_workout_schedule

    def die_on_put_back(self, workout_id, schedule_id, day_, *, only_if):
        if schedule_id is not None and int(workout_id) == int(w):
            raise _Crash()
        return real(self, workout_id, schedule_id, day_, only_if=only_if)
    with monkeypatch.context() as m:
        m.setattr(Store, "set_workout_schedule", die_on_put_back)
        with pytest.raises(_Crash):
            owner_undo(store, fake, q["id"], today=today)
    assert _on_day(fake, day) == [w], "Q's put-back reached Garmin"
    rec = {x["workout_id"]: x["schedule_id"] for x in store.own_workouts()}
    assert rec.get(w) is None
    assert not plan.read(p["id"], store)["items"][0].get("taken_off_by")
    assert plan._moved_on_by(store, p["id"], plan.read(p["id"], store)["items"][0]), \
        "the record-empty branch decides: moved on"
    fake.data["calls"] = {}
    up = owner_undo(store, fake, p["id"], today=today)
    # Refused before any write (here by the restore-content check, which
    # names Q: its put-back came after P's entry came off).
    assert (up.get("error") or "").startswith("undo refused, nothing was changed"), up
    assert q["id"] in up["error"], up
    assert _calls(fake, "cancel") == 0 and _calls(fake, "restore") == 0
    assert _on_day(fake, day) == [w] and plan.read(p["id"], store)["status"] == "applied"


# ── T2 (Codex) <-> AJ-06: the undo's preflight is complete ───────────────────

def _n_session_change(store, today, fake, n, *, move=False):
    """`n` placed sessions E_i on days 2, 4, 6...; one change replaces all of
    them (a change in place, or a move of each to the next day)."""
    placed = [_place(store, today, fake, 2 + 2 * i) for i in range(n)]
    edits = [({"schedule_id": s, "action": "move", "day": (d + timedelta(days=1)).isoformat()}
              if move else
              {"schedule_id": s, "action": "change", "kind": "easy", "minutes": 25 + i})
             for i, (d, w, s) in enumerate(placed)]
    p = plan.propose_change(store, edits, today=today)
    return placed, p


def _state(store, fake, pid, days):
    """What an assertion compares: the calendar, the ledger, the claims and
    the proposal."""
    from test_cancellation_contract import _claims, _events
    r = plan.read(pid, store)
    return {"calendar": {d.isoformat(): _on_day(fake, d) for d in days},
            "undo_events": [(e["operation"], e["outcome"]) for e in
                            _events(store, pid, "unschedule") + _events(store, pid, "schedule")
                            if e["action"] == "undo"],
            "claims": _claims(store, pid), "status": r["status"],
            "states": plan.item_states(r)}


@pytest.mark.parametrize("blocked", ["first", "last"])
@pytest.mark.parametrize("files", [True, False], ids=["filed", "not-filed"])
def test_t2_three_replacements_one_unknown_scheduling_refuses_whole(store, today, blocked,
                                                                     files):
    """Multiple replacements; the blocking session first or last; its
    scheduling answer lost (filed or not). Nothing is written by the undo,
    and a second undo attempt is refused the same way."""
    fake = _SecondScheduleTimeout()
    placed, p = _n_session_change(store, today, fake, 3)
    fake.data["arm"] = fake.data["sched_n"] + (1 if blocked == "first" else 3)
    fake.data["files"] = files
    owner_apply(store, fake, p["id"], today=today)
    fake.data["arm"] = None
    days = [d for d, _, _ in placed]
    before = _state(store, fake, p["id"], days)
    k = 0 if blocked == "first" else 2
    assert before["states"][k] == plan.ITEM_UNKNOWN, before
    for attempt in (1, 2):
        fake.data["calls"] = {}
        u = owner_undo(store, fake, p["id"], today=today)
        assert _calls(fake, "cancel") == 0 and _calls(fake, "restore") == 0, (attempt, u)
        assert (u.get("error") or "").startswith("undo refused, nothing was changed"), u
        assert _state(store, fake, p["id"], days) == before, attempt


def test_t2_cross_day_move_one_moved_in_connect_refuses_whole(store, today):
    """A cross-day move of two sessions; one new session was then moved in
    Garmin Connect (mirror synced) - a changed day known before any write."""
    fake = _Cancel()
    placed, p = _n_session_change(store, today, fake, 2, move=True)
    owner_apply(store, fake, p["id"], today=today)
    r = plan.read(p["id"], store)
    s0 = int(r["items"][0]["schedule_id"])
    elsewhere = today + timedelta(days=9)
    fake.data["schedule"][s0]["date"] = elsewhere.isoformat()
    _sync_mirror(store, fake, today)
    days = [d for d, _, _ in placed] + [d + timedelta(days=1) for d, _, _ in placed] + [elsewhere]
    before = _state(store, fake, p["id"], days)
    fake.data["calls"] = {}
    u = owner_undo(store, fake, p["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _calls(fake, "restore") == 0, u
    assert f"moved to {elsewhere.isoformat()}" in (u.get("error") or ""), u
    assert _state(store, fake, p["id"], days) == before


def test_t2_cross_day_move_confirmed_control_completes(store, today):
    """Control: the same move, all confirmed - taken off, put back, undone."""
    fake = _Cancel()
    placed, p = _n_session_change(store, today, fake, 2, move=True)
    owner_apply(store, fake, p["id"], today=today)
    u = owner_undo(store, fake, p["id"], today=today)
    assert u["status"] == "undone", u
    for d, w, _ in placed:
        assert _on_day(fake, d) == [w] and _on_day(fake, d + timedelta(days=1)) == []
    assert set(plan.item_states(plan.read(p["id"], store))) == {plan.ITEM_COMPLETE}


def test_t2_a_failure_after_the_first_effect_is_partial_then_a_second_undo_completes(store,
                                                                                     today):
    """Not knowable before the first write: the second cancellation is
    refused at connect AFTER the first came off. Partial, truthfully: one
    session off, nothing put back (P1-03), not undone. A second undo
    completes."""
    fake = _Cancel()
    placed, p = _n_session_change(store, today, fake, 2)
    owner_apply(store, fake, p["id"], today=today)
    r = plan.read(p["id"], store)
    (d1, w1, _), (d2, w2, _) = placed
    x1, x2 = (it["workout_id"] for it in r["items"])
    real = fake.conditional_unschedule_workout
    n = {"c": 0}

    def second_refused(sid, wid):
        n["c"] += 1
        if n["c"] == 2:
            fake._n("cancel")
            raise ConnectionRefusedError("refused")
        return real(sid, wid)
    fake.conditional_unschedule_workout = second_refused
    u1 = owner_undo(store, fake, p["id"], today=today)
    assert n["c"] == 2
    st = _state(store, fake, p["id"], [d1, d2])
    assert st["calendar"] == {d1.isoformat(): [], d2.isoformat(): [x2]}, (st, u1)
    assert st["status"] == "applied" and st["states"][1] == plan.ITEM_PLACED, st
    assert ("unschedule", "confirmed") in st["undo_events"] and \
        ("schedule", "confirmed") not in st["undo_events"], st
    text = " ".join(u1.get("warnings") or [])
    assert "is not put back" in text, text
    fake.conditional_unschedule_workout = real
    u2 = owner_undo(store, fake, p["id"], today=today)
    assert u2["status"] == "undone", u2
    assert _on_day(fake, d1) == [w1] and _on_day(fake, d2) == [w2], u2


def test_t2_every_left_alone_decision_is_made_before_the_first_write(store, today,
                                                                     monkeypatch):
    """The loop acts on the preflight's decisions: `_left_alone` is never
    called once the first cancellation has been sent."""
    fake = _Cancel()
    placed, p = _n_session_change(store, today, fake, 3)
    owner_apply(store, fake, p["id"], today=today)
    seen = {"sent": 0, "late": 0}
    real_left, real_cancel = plan._left_alone, fake.conditional_unschedule_workout

    def left(*a, **k):
        if seen["sent"]:
            seen["late"] += 1
        return real_left(*a, **k)

    def cancel(sid, wid):
        seen["sent"] += 1
        return real_cancel(sid, wid)
    monkeypatch.setattr(plan, "_left_alone", left)
    fake.conditional_unschedule_workout = cancel
    assert owner_undo(store, fake, p["id"], today=today)["status"] == "undone"
    assert seen == {"sent": 3, "late": 0}, seen


# ── T5: per-effect facts, pure, from the ledger ──────────────────────────────

def _durable(store, pid):
    with store._conn() as c:
        ev = [tuple(r) for r in c.execute("SELECT * FROM writer_events ORDER BY seq")]
        cl = [tuple(r) for r in c.execute("SELECT * FROM proposal_items ORDER BY proposal_id, "
                                          "item_index")]
    return ev, cl, (paths.proposals_dir() / f"{pid}.json").read_bytes()


def test_t5_one_item_a_confirmed_upload_and_an_unknown_scheduling(store, today):
    """T5: an item's history is facts per EFFECT, not one state: session 2's
    upload is confirmed and its scheduling unknown (Garmin filed it, the
    answer was lost). `item_effects` is pure - the ledger, the claims and
    the file are byte-identical after it - and a flag removed from the file
    does not change it (the claim and the ledger decide)."""
    seed_current_evidence(store, today)
    fake = _SecondScheduleTimeout()
    days = [today + timedelta(days=k) for k in (2, 3)]
    p = plan.propose_change(store, [{"action": "add", "day": d.isoformat(), "kind": "easy",
                                     "minutes": 30 + 5 * k} for k, d in enumerate(days)],
                            today=today)
    fake.data["arm"] = 2
    owner_apply(store, fake, p["id"], today=today)
    r = plan.read(p["id"], store)
    before = _durable(store, p["id"])
    e0, e1 = plan.item_effects(store, r, 0), plan.item_effects(store, r, 1)
    assert e0 == {"upload": "confirmed", "schedule": "confirmed", "association": "complete",
                  "cancelled_by": [], "dependent": "permitted"}, e0
    assert e1 == {"upload": "confirmed", "schedule": "unknown", "association": "none",
                  "cancelled_by": [], "dependent": "permitted"}, e1
    assert r["effects"] == [e0, e1]
    assert plan.item_states(r) == [plan.ITEM_PLACED, plan.ITEM_UNKNOWN]
    forged = json.loads(json.dumps(r))
    forged["items"][1].pop("schedule_unknown", None)
    assert plan.item_effects(store, forged, 1) == e1
    assert _durable(store, p["id"]) == before
    assert "effects" not in json.loads((paths.proposals_dir() / f"{p['id']}.json").read_text())


def test_t5_a_placement_superseded_by_another_changes_confirmed_cancellation(store, today):
    """T5: a session placed by A and taken off by change Q's CONFIRMED
    cancellation: A's facts name Q in `cancelled_by` (ledger order) while
    its upload stays confirmed; Q's own session is placed."""
    fake = _Cancel()
    day, pid, w = _addition(store, today, fake)
    sid = plan.read(pid, store)["items"][0]["schedule_id"]
    q = plan.propose_change(store, [{"schedule_id": sid, "action": "change", "kind": "easy",
                                     "minutes": 35}], today=today)
    assert owner_apply(store, fake, q["id"], today=today)["status"] == "applied"
    ea = plan.item_effects(store, plan.read(pid, store), 0)
    assert ea == {"upload": "confirmed", "schedule": "superseded", "association": "none",
                  "cancelled_by": [q["id"]], "dependent": "permitted"}, ea
    eq = plan.item_effects(store, plan.read(q["id"], store), 0)
    assert (eq["upload"], eq["schedule"], eq["cancelled_by"]) == ("confirmed", "confirmed", []), eq


# ── policy upgrade on a historical database with unresolved effects ──────────

@pytest.mark.parametrize("history", ["unknown_scheduling", "clean"])
def test_policy_upgrade_on_a_historical_db_is_refused_while_an_effect_is_unresolved(
        store, today, monkeypatch, history):
    """A database written under the policy this commit replaces (here: the
    digest the suite runs under), then this commit's code (`policy_digest`
    changes). With an UNRESOLVED effect in it - a scheduling whose answer
    was lost (claim and ledger `unknown`) - `accept_policy` is refused
    ("external outcome uncertain"): the policy, its sequence and the
    outstanding grants are untouched and the writer stays disabled. The
    gate is not bypassed. Control: a clean history is accepted and every
    outstanding grant is invalidated."""
    seed_current_evidence(store, today)
    fake = _SecondScheduleTimeout()
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    if history == "unknown_scheduling":
        fake.data["arm"] = 1
    owner_apply(store, fake, p["id"], today=today)
    q = plan.propose(store, "easy", duration_min=35, day=today + timedelta(days=4), today=today)
    outstanding = owner_token(store, q["id"], "apply", today=today)
    assert outstanding
    with store._conn() as c:
        unknown = c.execute("SELECT COUNT(*) AS n FROM writer_events WHERE outcome='unknown'").fetchone()["n"]
    assert unknown == (1 if history == "unknown_scheduling" else 0)
    row = write_guard._row(store)
    monkeypatch.setattr(write_guard, "policy_digest", lambda: "e" * 64)   # the new code
    accept = dict(principal="owner", expected_policy=row["policy"],
                  expected_sequence=row["policy_sequence"], accepted_policy="e" * 64)
    with store._conn() as c:
        grant = lambda: c.execute("SELECT state FROM writer_grants WHERE token=?",  # noqa: E731
                                  (write_guard._hash(outstanding),)).fetchone()["state"]
        if history == "unknown_scheduling":
            with pytest.raises(write_guard.Denied, match="external outcome uncertain"):
                write_guard.accept_policy(store, **accept)
            after = write_guard._row(store)
            assert (after["policy"], after["policy_sequence"]) == (row["policy"],
                                                                   row["policy_sequence"])
            assert grant() == "ready"
            with pytest.raises(write_guard.Denied, match="policy changed"):
                write_guard.current(store, today=today)
        else:
            write_guard.accept_policy(store, **accept)
            after = write_guard._row(store)
            assert (after["policy"], after["policy_sequence"]) == ("e" * 64,
                                                                   row["policy_sequence"] + 1)
            assert grant() == "invalidated_by_policy"
    fake.data["calls"] = {}
    out = plan.apply(store, fake, q["id"], authorization=outstanding, today=today)
    assert out["status"] == "blocked" and _calls(fake, "upload") == 0, out


def test_t5_an_upload_killed_in_flight_is_unknown_from_its_claim(store, today, monkeypatch):
    """T5: the process dies INSIDE the upload request (claim `sending`, ledger
    `upload` `unknown`, no flag in the file). The next read derives the
    upload fact from the claim - `unknown`, never `none` - and so the
    projection: unknown remote outcome, nothing pending."""
    seed_current_evidence(store, today)
    fake = _Cancel()
    p = plan.propose(store, "easy", duration_min=30, day=today + timedelta(days=2), today=today)

    def dies(self, workout_json):
        raise _Die()
    with monkeypatch.context() as m, pytest.raises(_Die):
        m.setattr(_Cancel, "upload_workout", dies)
        owner_apply(store, fake, p["id"], today=today)
    on_file = json.loads((paths.proposals_dir() / f"{p['id']}.json").read_text())
    assert not on_file["items"][0].get("upload_unknown"), "precondition: no flag in the file"
    r = plan.read(p["id"], store)
    assert r["effects"][0]["upload"] == "unknown", r["effects"]
    assert r["items"][0].get("upload_unknown") is True
    assert plan.item_states(r) == [plan.ITEM_UNKNOWN] and plan.pending_of(r) == 0
