"""R1-01A R4-FA: the ONE bounded correction the Owner approved on top of
daccbf7 for the final audit's findings F1, F2, F3, F6 and F9
(`/mnt/project-files/r1/evidence/final-audit-daccbf7/PHASE1.md`, PHASE2.md).

- F1: what is offered comes from the per-item projection, never from
  `status`. An `open` proposal whose upload answer was lost (a ReadTimeout
  after Garmin created it, or a SIGKILL inside the upload) offers no apply
  on the API view, and `doctor` names it unresolved - not "waiting for a
  yes" - and counts its `sending` claim as an upload without an answer.
- F2: the whole-undo preflight makes the LOCAL checks `owner_target` makes
  per cancellation (the confirmed schedule receipt, the claim identity) for
  every session before the first write: a known blocker means zero
  cancellations.
- F3: a stored `undone` is terminal only while no unknown remains for the
  proposal; otherwise it is read as not terminal (still closed to writes)
  and keeps its uncertain days and its unknown session.
- F6: `initialize` runs the same uncertainty gate as `accept_policy`.
- F9: one direct test per surviving auditor mutant (M03, M05, M24, M16,
  M17, M22b).

The file is also the worker of the SIGKILL case:
`python tests/test_r4_fa.py <step>`.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

T = 60  # seconds per worker step; a timeout is a failure
_HERE = Path(__file__).resolve()
_SRC = _HERE.parents[1] / "src"


# ═══ worker side (the SIGKILL case of F1) ════════════════════════════════════

def _out(x):
    print("@@" + json.dumps(["out", x], default=str), flush=True)


STEPS = {}


def _step(f):
    STEPS[f.__name__] = f
    return f


@_step
def where():
    import runspector
    _out(runspector.__file__)


@_step
def setup_open():
    from conftest import init_writer, owner_token, seed_current_evidence
    from runspector import plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    init_writer(store)
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    tok = owner_token(store, p["id"], "apply", today=today)
    assert tok
    _ctx(p=p["id"], day=day.isoformat(), token=tok)
    fake.save()


@_step
def apply_killed_after_the_upload():
    """Garmin creates the workout; the process is SIGKILLed before the
    answer is recorded - the claim stays `sending`, the event `unknown`."""
    from runspector import plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    real = fake.upload_running_workout

    def created_then_killed(w):
        real(w)
        fake.save()                  # what Garmin did stays done
        os.kill(os.getpid(), signal.SIGKILL)
    fake.upload_running_workout = created_then_killed
    plan.apply(store, fake, c["p"], authorization=c["token"], today=today)
    os._exit(4)


@_step
def surfaces():
    import contextlib
    import io

    from runspector import cli, paths, plan
    from runspector.web import server
    from test_cancellation_contract import _claims
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    p = plan.read(c["p"], store)
    view = server._proposal_view(p)
    paths.db_path = lambda: Path(store.path)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            cli.main(["doctor", "--offline"])
        except SystemExit:
            pass
    _out({"claims": {str(k): v for k, v in _claims(store, c["p"]).items()},
          "library": len(fake.data.get("library", {})),
          "view": {k: view.get(k) for k in ("status", "pending", "offered_pending", "unknown",
                                            "placed", "item_states", "uncertain_days")},
          "doctor": buf.getvalue(), "id": c["p"]})


if __name__ == "__main__":
    sys.path.insert(0, str(_SRC))     # this tree's runspector (RV4-02)
    sys.path.insert(0, str(_HERE.parent))
    STEPS[sys.argv[1]](*sys.argv[2:])
    sys.exit(0)


# ═══ test side ═══════════════════════════════════════════════════════════════

import contextlib  # noqa: E402

import garminconnect  # noqa: E402
import pytest  # noqa: E402

from conftest import owner_apply, owner_click, owner_token, owner_undo, seed_current_evidence  # noqa: E402
from runspector import cli, garmin, paths, plan, write_guard  # noqa: E402
from runspector.store import Store  # noqa: E402
from runspector.web import server  # noqa: E402
from test_cancellation_contract import _calls, _Cancel, _claims, _on_day  # noqa: E402
from test_r4_aj01_unresolved import AJ01_ENABLERS, _production_garmin_module  # noqa: E402
from test_week_changes import _app, _CalendarFake, _the_return_week  # noqa: E402

UNCERTAIN = "external outcome uncertain; reconciliation required before upgrade"


def init_writer(store):
    write_guard.initialize(store, principal="owner", accepted_policy=write_guard.policy_digest())


class ReadTimeout(Exception):  # noqa: N818 - named as requests names it
    """Named like requests' ReadTimeout: the answer was lost after the POST."""


class _CreatesThenTimesOut(_Cancel):
    """Garmin creates the workout; the answer is lost (`lose_upload` > 0)."""

    def upload_running_workout(self, w):
        out = super().upload_running_workout(w)
        if self.data.get("lose_upload"):
            self.data["lose_upload"] -= 1
            raise ReadTimeout("read timed out")
        return out


def _doctor(capsys):
    capsys.readouterr()
    with contextlib.suppress(SystemExit):
        cli.main(["doctor", "--offline"])
    return capsys.readouterr().out


def _mirror(store, fake, today):
    lo, hi = today - timedelta(days=7), today + timedelta(days=14)
    entries, complete = garmin.fetch_scheduled_workouts(fake, lo, hi)
    assert complete
    store.replace_scheduled_workouts(entries, lo, hi)


def _two_placed(store, today, fake):
    """A two-session addition, applied and mirrored (capable double)."""
    seed_current_evidence(store, today)
    d1, d2 = today + timedelta(days=2), today + timedelta(days=4)
    p = plan.propose_change(store, [{"action": "add", "day": d1.isoformat(), "kind": "easy",
                                     "minutes": 30},
                                    {"action": "add", "day": d2.isoformat(), "kind": "easy",
                                     "minutes": 35}], today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied" and all(it["schedule_id"] for it in out["items"]), out
    _mirror(store, fake, today)
    return p["id"], out, d1, d2


# ── F1: offerable from the per-item projection ──────────────────────────────

def test_fa_f1_an_open_proposal_whose_upload_answer_was_lost_offers_no_apply(today, capsys,
                                                                             monkeypatch):
    """ReadTimeout after Garmin created the workout: the proposal stays
    `open` with an unknown upload. Before R4-FA the card offered "Put on
    Garmin" (it decided by `status`) and doctor said "1 waiting for a yes"."""
    store = Store()                      # the app's database: `doctor` reads it
    init_writer(store)
    seed_current_evidence(store, today)
    fake = _CreatesThenTimesOut()
    fake.data["lose_upload"] = 1
    p = plan.propose(store, "easy", duration_min=30, day=today + timedelta(days=2), today=today)
    owner_apply(store, fake, p["id"], today=today)
    assert len(fake.data.get("library", {})) == 1              # Garmin created it
    assert _claims(store, p["id"]).get(0) == "unknown"
    r = plan.read(p["id"], store)
    view = server._proposal_view(r)
    assert view["status"] == "open", view                       # the real `open` view
    assert (view["pending"], view["offered_pending"], view["unknown"], view["placed"]) \
        == (0, 0, 1, 0), view
    assert plan.offered_pending_of(r) == 0
    out = _doctor(capsys)
    assert "proposals: 0 waiting for a yes, 0 applied only in part" in out, out
    assert f"proposal {p['id']}: unresolved - an outcome Garmin did not settle" in out, out
    assert "1 upload(s) never gave an answer" in out, out
    # The API, pressed anyway (a stale page): nothing is uploaded again, the
    # answer is not ok, and the view it returns offers nothing either.
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: fake)
    fake.data["calls"] = {}
    res, code = owner_click(_app(store), "apply", {"proposal_id": p["id"]})
    assert len(fake.data.get("library", {})) == 1, "a second workout was uploaded"
    assert not res.get("ok"), res
    if code == 200:
        assert (res["proposal"]["offered_pending"], res["proposal"]["unknown"]) == (0, 1), res


def test_fa_f1_control_an_open_proposal_with_nothing_sent_is_waiting_for_a_yes(today, capsys):
    store = Store()
    init_writer(store)
    seed_current_evidence(store, today)
    p = plan.propose(store, "easy", duration_min=30, day=today + timedelta(days=2), today=today)
    view = server._proposal_view(plan.read(p["id"], store))
    assert (view["status"], view["pending"], view["offered_pending"], view["unknown"]) \
        == ("open", 1, 1, 0), view
    out = _doctor(capsys)
    assert "proposals: 1 waiting for a yes, 0 applied only in part" in out, out
    assert "unresolved - an outcome Garmin did not settle" not in out, out
    assert "never gave an answer" not in out, out


def test_fa_f1_a_pending_session_is_not_offered_beside_an_unknown_one(today, capsys):
    """Three sessions: one placed, one refused before the request (`Denied`,
    pending), one whose upload answer was lost (unknown). `pending_of` (what
    an apply would add) is 1; nothing is offered beside the unknown one."""
    store = Store()
    init_writer(store)
    seed_current_evidence(store, today)

    class DeniedThenLost(_CreatesThenTimesOut):
        def upload_running_workout(self, w):
            n = self.data["n"] = self.data.get("n", 0) + 1
            if n == 2:
                raise write_guard.Denied("refused before the request")
            if n == 3:
                self.data["lose_upload"] = 1
            return super().upload_running_workout(w)
    fake = DeniedThenLost()
    days = [today + timedelta(days=d) for d in (2, 4, 6)]
    p = plan.propose_change(store, [{"action": "add", "day": d.isoformat(), "kind": "easy",
                                     "minutes": 30 + i} for i, d in enumerate(days)],
                            today=today)
    owner_apply(store, fake, p["id"], today=today)
    r = plan.read(p["id"], store)
    assert plan.item_states(r) == [plan.ITEM_PLACED, plan.ITEM_CONTINUE, plan.ITEM_UNKNOWN], \
        plan.item_states(r)
    assert (plan.pending_of(r), plan.offered_pending_of(r), plan.unknown_of(r)) == (1, 0, 1)
    view = server._proposal_view(r)
    assert (view["status"], view["pending"], view["offered_pending"], view["unknown"]) \
        == ("applied", 1, 0, 1), view
    assert "Still NOT on Garmin" not in plan.describe_result(r)
    out = _doctor(capsys)
    assert "0 applied only in part" in out, out
    assert f"proposal {p['id']}: unresolved" in out, out


def test_fa_f1_sigkill_inside_the_upload_offers_no_apply_and_doctor_names_it(proc_home):
    _run(proc_home, "setup_open")
    _run(proc_home, "apply_killed_after_the_upload", rc=-signal.SIGKILL)
    s = _run(proc_home, "surfaces")
    assert s["library"] == 1 and s["claims"] == {"0": "sending"}, s
    v = s["view"]
    assert v["status"] == "open", v
    assert (v["pending"], v["offered_pending"], v["unknown"], v["placed"]) == (0, 0, 1, 0), v
    d = s["doctor"]
    assert "proposals: 0 waiting for a yes, 0 applied only in part" in d, d
    assert f"proposal {s['id']}: unresolved - an outcome Garmin did not settle" in d, d
    # The `sending` claim is an upload without an answer (before R4-FA:
    # only `unknown` claims were listed, and a kill left nothing named).
    assert "1 upload(s) never gave an answer" in d and f"{s['id']}#0" in d, d


@pytest.fixture()
def proc_home(tmp_path, monkeypatch):
    h = tmp_path / "proc-home"
    h.mkdir(mode=0o700)
    monkeypatch.setenv("RUNSPECTOR_HOME", str(h))
    return h


def _run(home, step, *args, rc=0):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(_SRC), env.get("PYTHONPATH", "")) if x)
    p = subprocess.run([sys.executable, str(_HERE), step, *args], env=env, capture_output=True,
                       text=True, timeout=T, cwd=str(_HERE.parents[1]))
    assert p.returncode == rc, (step, p.returncode, p.stderr[-3000:])
    out = [json.loads(x[2:]) for x in p.stdout.splitlines() if x.startswith("@@")]
    return out[-1][1] if out else None


def test_fa_workers_run_this_tree(proc_home):
    assert Path(_run(proc_home, "where")).resolve() == \
        (_SRC / "runspector" / "__init__.py").resolve()


# ── F2: the preflight makes owner_target's local checks ─────────────────────

@pytest.mark.parametrize("blocker", ["receipt_missing", "claim_identity"])
def test_fa_f2_a_locally_known_blocker_refuses_the_whole_undo(store, today, blocker):
    """The SECOND session fails a check `owner_target` would make at its
    cancellation - no confirmed schedule receipt (a placement older than the
    ledger), or an upload claim naming another workout. Known before the
    first write: zero cancellations (before R4-FA: the first session came
    off, the second was refused, and the AJ-01 notice misnamed it)."""
    fake = _Cancel()
    pid, out, d1, d2 = _two_placed(store, today, fake)
    w0, w1 = out["items"][0]["workout_id"], out["items"][1]["workout_id"]
    with store._conn() as c:
        if blocker == "receipt_missing":
            for r in c.execute("SELECT seq, evidence FROM writer_events WHERE operation='schedule' "
                               "AND outcome='confirmed'").fetchall():
                if json.loads(r["evidence"]).get("workout_id") == w1:
                    c.execute("DELETE FROM writer_events WHERE seq=?", (r["seq"],))
        else:
            c.execute("UPDATE proposal_items SET workout_id=? WHERE proposal_id=? AND item_index=1",
                      (w0, pid))
    sid1 = int(out["items"][1]["schedule_id"])
    assert write_guard.removable(store, sid1, w1) is (blocker != "receipt_missing")
    fake.data["calls"] = {}
    u = owner_undo(store, fake, pid, today=today)
    assert _calls(fake, "cancel") == 0, (u.get("warnings"), u.get("error"))
    assert u.get("error", "").startswith("undo refused, nothing was changed"), u
    assert "this undo is NOT complete" in u["error"], u["error"]
    assert ("no durable schedule association receipt" if blocker == "receipt_missing"
            else "identity conflicts with durable native claim") in u["error"], u["error"]
    assert _on_day(fake, d1) == [w0] and _on_day(fake, d2) == [w1]
    after = plan.read(pid, store)
    assert after["status"] == "applied" and not after.get("interrupted_undo"), after


def test_fa_f2_control_without_a_blocker_both_sessions_come_off(store, today):
    fake = _Cancel()
    pid, out, d1, d2 = _two_placed(store, today, fake)
    fake.data["calls"] = {}
    u = owner_undo(store, fake, pid, today=today)
    assert _calls(fake, "cancel") == 2 and u["status"] == "undone", u
    assert _on_day(fake, d1) == [] and _on_day(fake, d2) == []


# ── F3: a stored `undone` with an open outcome is not terminal ──────────────

def _legacy_undone(store, today, *, lose_second):
    """A two-session addition; with `lose_second` the second scheduling's
    answer is lost (claim + ledger unknown). Then an undo as an earlier
    build made it: the first session cancelled (confirmed), the file closed
    `undone` on that cancellation evidence alone."""
    class LoseSecond(_Cancel):
        def schedule_workout(self, workout_id, date_str):
            r = super().schedule_workout(workout_id, date_str)
            if lose_second and self.data.setdefault("n", 0) == 1:
                raise TimeoutError("read timed out")
            self.data["n"] = self.data.get("n", 0) + 1
            return r
    fake = LoseSecond()
    seed_current_evidence(store, today)
    d1, d2 = today + timedelta(days=2), today + timedelta(days=4)
    p = plan.propose_change(store, [{"action": "add", "day": d1.isoformat(), "kind": "easy",
                                     "minutes": 30},
                                    {"action": "add", "day": d2.isoformat(), "kind": "easy",
                                     "minutes": 35}], today=today)
    owner_apply(store, fake, p["id"], today=today)
    _mirror(store, fake, today)
    r = plan.read(p["id"], store)
    tok = owner_token(store, p["id"], "undo", today=today)

    @write_guard.controlled("undo")
    def legacy_undo(store_, client, pid, *, today=None):
        for it in r["items"]:
            if it.get("schedule_id"):
                garmin.unschedule(client, int(it["schedule_id"]))
        return {}
    legacy_undo(store, fake, p["id"], authorization=tok, today=today)
    raw = paths.read_json(plan._path(p["id"]))
    for it in raw["items"]:
        it["schedule_id"] = None
    raw.update(status="undone", undone_at="2026-11-13T07:00:00+00:00")
    paths.write_authority_json(plan._path(p["id"]), raw, store.path)
    for it in r["items"]:
        if it.get("workout_id"):
            store.record_workout(it["workout_id"], name="x", kind="easy",
                                 spec_json=json.dumps(it["spec"]), schedule_id=None,
                                 scheduled_day=None)
    return p["id"], fake, d1, d2


def test_fa_f3_a_legacy_undone_record_with_an_unknown_scheduling_is_not_terminal(store, today):
    pid, fake, d1, d2 = _legacy_undone(store, today, lose_second=True)
    assert _on_day(fake, d2), "the second session is on Garmin, its answer lost"
    after = plan.read(pid, store)
    assert after["status"] != "undone", after["status"]
    assert d2.isoformat() in (after.get("uncertain_days") or []), after.get("uncertain_days")
    assert plan.item_states(after) == [plan.ITEM_COMPLETE, plan.ITEM_UNKNOWN]
    assert (plan.unknown_of(after), plan.pending_of(after), plan.offered_pending_of(after)) \
        == (1, 0, 0)
    view = server._proposal_view(after)
    assert view["unknown"] == 1 and d2.isoformat() in view["uncertain_days"], view
    # Still closed to every write (`undone_at`): no approval is issued, and
    # neither an apply nor an undo writes.
    assert owner_token(store, pid, "apply", today=today) is None
    assert owner_token(store, pid, "undo", today=today) is None
    fake.data["calls"] = {}
    a = owner_apply(store, fake, pid, today=today)
    u = owner_undo(store, fake, pid, today=today)
    for res in (a, u):
        assert res["status"] == "blocked" and "closed" in (res.get("error") or ""), res
    assert fake.data["calls"] == {}, fake.data["calls"]
    assert not plan.can_be_undone(store, after)


def test_fa_f3_a_legacy_undone_record_with_only_an_unknown_upload_is_not_terminal(store, today):
    """No session has a workout id (its upload answer was lost): the record
    is read `applied` (it may have touched Garmin), not `undone`, with the
    unknown upload and its day kept - and still closed to writes."""
    fake = _CreatesThenTimesOut()
    fake.data["lose_upload"] = 1
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    owner_apply(store, fake, p["id"], today=today)
    raw = paths.read_json(plan._path(p["id"]))
    raw.update(status="undone", undone_at="2026-11-13T07:00:00+00:00")
    paths.write_authority_json(plan._path(p["id"]), raw, store.path)
    after = plan.read(p["id"], store)
    assert after["status"] == "applied", after["status"]
    assert day.isoformat() in (after.get("uncertain_days") or []), after.get("uncertain_days")
    assert plan.item_states(after) == [plan.ITEM_UNKNOWN]
    assert (plan.unknown_of(after), plan.offered_pending_of(after)) == (1, 0)
    assert owner_token(store, p["id"], "apply", today=today) is None
    assert owner_token(store, p["id"], "undo", today=today) is None


def test_fa_f3_control_a_legacy_undone_record_with_nothing_open_stays_terminal(store, today):
    pid, fake, d1, d2 = _legacy_undone(store, today, lose_second=False)
    after = plan.read(pid, store)
    assert after["status"] == "undone" and not after.get("uncertain_days"), after
    assert plan.item_states(after) == [plan.ITEM_COMPLETE, plan.ITEM_COMPLETE]
    assert _on_day(fake, d1) == [] and _on_day(fake, d2) == []


# ── F6 + F9 (M16, M17): one uncertainty gate for initialize and accept_policy ─

def _historical(state, pid="p-20261101-080000-abcd"):
    """A database the imported upstream app wrote (no writer yet), holding one
    open outcome."""
    s = Store(paths.db_path())
    with s._conn() as c:
        if state.startswith("claim_"):
            c.execute("INSERT INTO proposal_items(proposal_id,item_index,claimed_at,state) "
                      "VALUES (?,?,?,?)", (pid, 0, "2026-11-01T08:00:00+00:00",
                                           state.removeprefix("claim_")))
        elif state == "event_unknown":
            c.execute("INSERT INTO writer_events VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (99, pid, "apply", "owner", 1, 1, "d", "schedule", "{}", "unknown"))
    return s


@pytest.mark.parametrize("state", ["claim_sending", "claim_unknown", "claim_in_flight",
                                   "event_unknown"])
def test_fa_f6_initialize_on_a_historical_db_is_refused_like_accept_policy(today, state):
    s = _historical(state)
    with pytest.raises(write_guard.Denied) as exc:
        write_guard.initialize(s, principal="owner", accepted_policy=write_guard.policy_digest())
    assert str(exc.value) == UNCERTAIN
    assert write_guard._row(s) is None, "a refused initialization wrote the writer state"
    with write_guard.lock_for(s.path):
        assert not write_guard._anchor(s.path).exists(), "a refused initialization wrote the anchor"


def test_fa_f6_control_initialize_on_a_clean_db_succeeds(today):
    s = _historical("clean")
    write_guard.initialize(s, principal="owner", accepted_policy=write_guard.policy_digest())
    assert write_guard._row(s) is not None


@pytest.mark.parametrize("state", ["event_unknown", "claim_in_flight", "clean"])
def test_fa_f9_m16_m17_accept_policy_refuses_on_one_open_outcome_alone(store, today,
                                                                        monkeypatch, state):
    """M16 (unknown writer events ignored) and M17 (`in_flight` claims
    ignored): each one open outcome ALONE refuses the policy upgrade."""
    seed_current_evidence(store, today)
    p = plan.propose(store, "easy", duration_min=30, day=today + timedelta(days=2), today=today)
    with store._conn() as c:
        if state == "claim_in_flight":
            c.execute("INSERT INTO proposal_items(proposal_id,item_index,claimed_at,state) "
                      "VALUES (?,?,?,?)", (p["id"], 0, "2026-06-10T00:00:00+00:00", "in_flight"))
        elif state == "event_unknown":
            c.execute("INSERT INTO writer_events VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (99, p["id"], "apply", "owner", 1, 1, "d", "schedule", "{}", "unknown"))
    row = write_guard._row(store)
    monkeypatch.setattr(write_guard, "policy_digest", lambda: "e" * 64)

    def accept():
        return write_guard.accept_policy(store, principal="owner", expected_policy=row["policy"],
                                         expected_sequence=row["policy_sequence"],
                                         accepted_policy="e" * 64)
    if state == "clean":
        accept()
        assert write_guard._row(store)["policy"] == "e" * 64
        return
    with pytest.raises(write_guard.Denied, match="external outcome uncertain"):
        accept()
    assert write_guard._row(store)["policy"] == row["policy"], "the policy changed"


# ── F9 (M03): an apply approval never runs an undo ──────────────────────────

def test_fa_f9_m03_an_apply_approval_never_runs_an_undo(store, today):
    fake = _Cancel()
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied", out
    _mirror(store, fake, today)
    wid = out["items"][0]["workout_id"]
    tok = owner_token(store, p["id"], "apply", today=today)
    assert tok, "an apply approval is issued"
    fake.data["calls"] = {}
    u = plan.undo(store, fake, p["id"], authorization=tok, today=today)
    assert u["status"] == "blocked" and "unauthorized effect approval" in u["error"], u
    assert _calls(fake, "cancel") == 0 and _on_day(fake, day) == [wid]
    assert plan.read(p["id"], store)["status"] == "applied"
    # Control: an UNDO approval takes it off.
    assert owner_undo(store, fake, p["id"], today=today)["status"] == "undone"
    assert _on_day(fake, day) == []


# ── F9 (M05, M24): an open cancellation of the SECOND session ───────────────

@pytest.mark.parametrize("who", ["foreign_apply_hint", "own_earlier"])
def test_fa_f9_m05_m24_an_open_cancellation_of_the_second_session_refuses_the_whole_undo(
        store, today, who):
    """M05 (the preflight ignores another change's open cancellation - one a
    class-name hint calls harmless) and M24 (it ignores an earlier, own
    cancellation with no outcome). Either one, known before the first write,
    refuses the whole undo: zero cancellations."""
    fake = _Cancel()
    pid, out, d1, d2 = _two_placed(store, today, fake)
    sid2 = int(out["items"][1]["schedule_id"])
    with store._conn() as c:
        seq = (c.execute("SELECT MAX(seq) AS m FROM writer_events").fetchone()["m"] or 0) + 1000
        prop, action = ("p-20261101-080000-ffff", "apply") if who.startswith("foreign") \
            else (pid, "undo")
        ev = {"schedule_id": sid2}
        if who == "foreign_apply_hint":   # a class-name hint only, not a Denied
            ev["failure"] = {"nothing_sent": True, "class": "ConnectionError"}
        c.execute("INSERT INTO writer_events VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (seq, prop, action, "owner", 1, 1, "x", "unschedule",
                   json.dumps(ev, sort_keys=True), "unknown"))
    # Isolated: the hint-only foreign event is not "unresolved" to the
    # own-cancellation check, the own one is not "foreign".
    assert write_guard.cancellation_unresolved(store, sid2) is (who == "own_earlier")
    assert write_guard.foreign_cancellation_open(store, sid2, pid) is (who != "own_earlier")
    fake.data["calls"] = {}
    u = owner_undo(store, fake, pid, today=today)
    assert _calls(fake, "cancel") == 0, (u.get("warnings"), u.get("error"))
    assert u.get("error", "").startswith("undo refused, nothing was changed"), u
    assert ("another change's cancellation" if who != "own_earlier"
            else "an earlier cancellation of it") in u["error"], u["error"]
    assert _on_day(fake, d1) == [out["items"][0]["workout_id"]]


# ── F9 (M22b): the client `garmin.login()` builds has no capability ─────────

def _check_login_client(prod, tmp_path):
    client = prod.login(tokenstore=str(tmp_path / "tokens"))
    assert isinstance(client, garminconnect.Garmin)
    for name in sorted(AJ01_ENABLERS | set(prod.OPTIONAL_CLIENT_CAPABILITIES)):
        assert not hasattr(type(client), name), f"login() builds a client with {name}"
        assert not hasattr(client, name), f"login() builds a client with {name}"
    assert prod.can_cancel_safely(type(client)) is False
    assert prod.can_restore_safely(type(client)) is False


def test_fa_f9_m22b_the_client_login_builds_has_no_capability_that_reaches_aj01(monkeypatch,
                                                                                tmp_path):
    """AJ-01 stays UNRESOLVED only while the production client cannot cancel
    or restore. The guard checks the pinned `adapter_class()`; this checks
    the object `garmin.login()` actually returns (its network stubbed), so a
    capable subclass built inside `login` fails it too."""
    prod = _production_garmin_module()
    monkeypatch.setattr(garminconnect.Garmin, "login", lambda self, *a, **k: None)
    _check_login_client(prod, tmp_path)


def test_fa_f9_m22b_the_check_fires_for_a_capable_client_from_login(monkeypatch, tmp_path):
    """The check's own control: a `login` that builds a capable subclass is
    caught."""
    prod = _production_garmin_module()
    monkeypatch.setattr(garminconnect.Garmin, "login", lambda self, *a, **k: None)

    class Capable(garminconnect.Garmin):
        def conditional_unschedule_workout(self, sid, wid):
            raise NotImplementedError

    def capable_login(tokenstore=None):
        c = Capable()
        c.login(tokenstore=tokenstore)
        return c
    monkeypatch.setattr(prod, "login", capable_login)
    with pytest.raises(AssertionError, match=r"login\(\) builds a client with"):
        _check_login_client(prod, tmp_path)


# ── R4-FA2 N1/N2: a replaced entry with an unknown outcome counts as unknown ─

class _LostCancellation(_CalendarFake):
    """Garmin takes the entry off; the cancellation's answer is lost (the
    mirror read afterwards fails too). Counts every provider write."""

    def unschedule_workout(self, sid):
        super().unschedule_workout(sid)
        if self.data.get("lose_cancel"):
            self.data["lose_cancel"] = False
            self.data["calendar_down"] = True
            raise TimeoutError("read timed out")

    def upload_running_workout(self, w):
        self.data["writes"] = self.data.get("writes", 0) + 1
        return super().upload_running_workout(w)

    def schedule_workout(self, workout_id, date_str):
        self.data["writes"] = self.data.get("writes", 0) + 1
        return super().schedule_workout(workout_id, date_str)

    def conditional_unschedule_workout(self, sid, wid):
        self.data["writes"] = self.data.get("writes", 0) + 1
        return super().conditional_unschedule_workout(sid, wid)


def _lost_cancellation(today, edit, sid, day):
    store = Store()                      # the app's database: `doctor` reads it
    init_writer(store)
    monday = _the_return_week(store, today)
    p = plan.propose_change(store, [edit(monday)], today=today)
    g = _LostCancellation(schedule={sid: {"workoutId": 4000 + sid, "date": day(monday)}},
                          calendar_down=False, lose_cancel=True)
    owner_apply(store, g, p["id"], today=today)
    g.data["calendar_down"] = False
    r = plan.read(p["id"], store)
    assert [x.get("cancel_unresolved") for x in r["replaces"]] == [True], r["replaces"]
    return store, g, p["id"], r


def _removal(today):
    return _lost_cancellation(today, lambda m: {"schedule_id": 12, "action": "remove"}, 12,
                              lambda m: (m + timedelta(days=1)).isoformat())


def _move(today):
    return _lost_cancellation(today, lambda m: {"schedule_id": 16, "action": "move",
                                                "day": (m + timedelta(days=4)).isoformat()}, 16,
                              lambda m: (m + timedelta(days=5)).isoformat())


@pytest.mark.parametrize("kind", ["removal", "move"])
def test_fa2_n1_a_lost_cancellation_is_never_offered_on_the_api_or_doctor(today, capsys,
                                                                         monkeypatch, kind):
    """N1: the cancellation of the entry the change replaces went out and its
    answer was lost (`cancel_unresolved`). Before R4-FA2 a removal-only
    change showed "Take it off the watch" and doctor "[ok] 1 waiting for a
    yes"; a move offered its new session. Now: nothing offered on the API
    view, doctor names it unresolved, and a press anyway sends nothing."""
    store, g, pid, r = (_removal if kind == "removal" else _move)(today)
    view = server._proposal_view(r)
    assert view["status"] == "open", view
    assert (view["offered_pending"], view["unsettled_replaces"], view["unknown"]) == (0, 1, 0), view
    assert view["pending"] == (0 if kind == "removal" else 1), view
    assert plan.offered_pending_of(r) == 0 and plan.unsettled_replaces_of(r) == 1
    assert "Still NOT on Garmin" not in plan.describe_result(r)
    out = _doctor(capsys)
    assert "proposals: 0 waiting for a yes, 0 applied only in part" in out, out
    assert f"proposal {pid}: unresolved - an outcome Garmin did not settle" in out, out
    monkeypatch.setattr(garmin, "login", lambda tokenstore=None: g)
    g.data["writes"] = 0
    res, code = owner_click(_app(store), "apply", {"proposal_id": pid})
    assert g.data["writes"] == 0, "a press beside a lost cancellation wrote to Garmin"
    assert not res.get("ok"), res
    if code == 200:
        assert res["proposal"]["offered_pending"] == 0, res


def test_fa2_n1_an_unclear_put_back_counts_as_unknown():
    """N1, the put-back clause (`put_back_unresolved`, the proposal-level
    flag `_reconcile` sets from the restore claim and the undo-side
    scheduling events)."""
    base = {"id": "p-20261127-090000-ab12", "change": True, "items": [],
            "replaces": [{"schedule_id": 12, "removed": True, "restored": None}]}
    assert plan.unsettled_replaces_of(base) == 0
    assert plan.unsettled_replaces_of({**base, "put_back_unresolved": True}) == 1
    moved = {**base, "items": [{"day": "2999-01-01", "spec": {}}], "replaces": [
        {"schedule_id": 16, "removed": True, "restored": None, "for_item": 0}]}
    assert plan.offered_pending_of(moved) == 1                      # control
    assert plan.offered_pending_of({**moved, "put_back_unresolved": True}) == 0


def test_fa2_n2_a_closed_removal_only_change_with_an_open_cancellation_offers_nothing(today):
    """N2: a removal-only change stored `undone` by an earlier build while its
    cancellation outcome is open. It is not terminal (F3); it reads `open`
    (a removal-only change's status follows its entries) - and with N1
    nothing is offered: no apply on the view, no approval issued, nothing
    written."""
    store, g, pid, _ = _removal(today)
    raw = paths.read_json(plan._path(pid))
    raw.update(status="undone", undone_at="2026-11-13T07:00:00+00:00")
    paths.write_authority_json(plan._path(pid), raw, store.path)
    after = plan.read(pid, store)
    assert after["status"] != "undone" and after.get("uncertain_days"), after
    view = server._proposal_view(after)
    assert (view["offered_pending"], view["unsettled_replaces"]) == (0, 1), view
    assert owner_token(store, pid, "apply", today=today) is None
    g.data["writes"] = 0
    a = owner_apply(store, g, pid, today=today)
    assert a["status"] == "blocked" and "closed" in a["error"], a
    assert g.data["writes"] == 0
