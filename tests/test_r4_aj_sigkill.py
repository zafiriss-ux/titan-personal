"""R1-01A AJ-01 / AJ-02 (final audit of 3a55300): REAL SIGKILL probes with
fresh processes, adopted from the auditor's `test_aj_sigkill.py`.

- AJ-01 / T3 is UNRESOLVED (Owner decision: Option A, left open, disclosed
  and bounded): a complete undo killed at its one terminal file save is not
  terminal; pinned in `test_r4_aj_final_audit`. Here: killed AFTER that
  save (terminal), and the window itself bounded
  (`test_aj01_unresolved_window_...`); unreachable with the pinned adapter
  (`test_r4_aj01_unresolved`).
- T1, T3, T5 (Codex diagnostic of 3a55300): see each test.
- K2 (AJ-02, single-use approval): the apply killed inside its effect (in
  the read-back, after the upload). The approval is consumed in the
  transaction that validates it, BEFORE the run - so a fresh process can
  not use the same approval a second time.

The kill is `os.kill(os.getpid(), SIGKILL)` and the test asserts the exit
status -9. Each step runs to completion in its own process (real flock,
real SQLite file, real proposal files, the provider double's state on disk).

The file is also the worker: `python tests/test_r4_aj_sigkill.py <step>`.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

T = 60  # seconds per step; a timeout is a failure
_HERE = Path(__file__).resolve()
_SRC = _HERE.parents[1] / "src"


# ═══ worker side ═════════════════════════════════════════════════════════════

def _out(x):
    print("@@" + json.dumps(["out", x], default=str), flush=True)


def _sigkill(fake=None):
    if fake is not None:
        fake.save()                  # what Garmin did stays done
    os.kill(os.getpid(), signal.SIGKILL)


STEPS = {}


def _step(f):
    STEPS[f.__name__] = f
    return f


@_step
def where():
    import runspector
    _out(runspector.__file__)


@_step
def setup_applied(kind):
    """An applied addition, or an applied change of a placed session."""
    from conftest import init_writer, owner_apply, seed_current_evidence
    from runspector import plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    init_writer(store)
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    w1 = None
    if kind == "addition":
        p = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    else:
        e = plan.propose(store, "easy", duration_min=40, day=day, today=today)
        oe = owner_apply(store, fake, e["id"], today=today)
        assert oe["status"] == "applied" and not oe.get("error"), oe
        sid1, w1 = oe["items"][0]["schedule_id"], oe["items"][0]["workout_id"]
        p = plan.propose_change(store, [{"schedule_id": sid1, "action": "change",
                                         "kind": "easy", "minutes": 30}], today=today)
    o = owner_apply(store, fake, p["id"], today=today)
    assert o["status"] == "applied" and not o.get("error"), o
    _ctx(p=p["id"], day=day.isoformat(), w1=w1, new=o["items"][0]["workout_id"])
    fake.data["calls"] = {}
    fake.save()


@_step
def look_and_reapply():
    from conftest import owner_apply
    from runspector import plan
    from test_cancellation_contract import _calls, _on_day
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    day = date.fromisoformat(c["day"])
    r = plan.read(c["p"], store)
    seen = {"status": r["status"], "undone_at": r.get("undone_at"),
            "pending": plan.pending_of(r, today), "on_day_before": _on_day(fake, day),
            "changes": [x.get("id") for x in plan.changes_on_calendar(store)]}
    fake.data["calls"] = {}
    a = owner_apply(store, fake, c["p"], today=today)
    fake.save()
    seen.update(schedules=_calls(fake, "schedule"), cancels=_calls(fake, "cancel"),
                uploads=_calls(fake, "upload"), on_day_after=_on_day(fake, day),
                apply_error=a.get("error"), apply_status=a.get("status"))
    _out(seen)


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
def apply_kill_in_readback():
    """Killed after the upload, in the read-back before scheduling."""
    from runspector import garmin, plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    garmin.read_back = lambda client, wid: _sigkill(fake)
    plan.apply(store, fake, c["p"], authorization=c["token"], today=today)
    os._exit(4)


@_step
def reuse_token():
    from runspector import plan, write_guard
    from test_cancellation_contract import _calls, _on_day
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    with store._conn() as cn:
        st = cn.execute("SELECT state FROM writer_grants WHERE token=?",
                        (write_guard._hash(c["token"]),)).fetchone()["state"]
    fake.data["calls"] = {}
    a = plan.apply(store, fake, c["p"], authorization=c["token"], today=today)
    fake.save()
    _out({"grant_state_after_kill": st, "status": a.get("status"), "error": a.get("error"),
          "schedules": _calls(fake, "schedule"), "uploads": _calls(fake, "upload"),
          "on_day": _on_day(fake, date.fromisoformat(c["day"]))})


# ── T1 (Codex) <-> AJ-02 ────────────────────────────────────────────────────

@_step
def apply_die_after_upload(mode):
    """The upload is confirmed and recorded; the process dies in the
    read-back before scheduling - SIGKILL, or `os._exit(78)`."""
    from runspector import garmin, plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()

    def die(client, wid):
        fake.save()
        if mode == "exit78":
            os._exit(78)
        _sigkill()
    garmin.read_back = die
    plan.apply(store, fake, c["p"], authorization=c["token"], today=today)
    os._exit(4)


@_step
def fresh_grant_apply():
    from conftest import owner_apply
    from test_cancellation_contract import _calls, _on_day
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    fake.data["calls"] = {}
    a = owner_apply(store, fake, c["p"], today=today)
    fake.save()
    _out({"uploads": _calls(fake, "upload"), "schedules": _calls(fake, "schedule"),
          "error": a.get("error"), "library": len(fake.data.get("library", {})),
          "on_day": _on_day(fake, date.fromisoformat(c["day"])),
          "workout": (a.get("items") or [{}])[0].get("workout_id")})


@_step
def apply_die_before_upload(point, mode):
    """T1 boundary (A): the grant is consumed (the guard's validating
    transaction has run) and the process dies before the FIRST provider
    call. `claimed`: at the step that marks the upload claim `sending` -
    the claim is `in_flight`, no request can have left. `sending`: in
    `garmin.upload_workout`, before the client is called - the claim says
    `sending`, so the app must treat the upload as possibly sent."""
    from runspector import garmin, plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()

    def die(*a, **k):
        fake.save()
        if mode == "exit78":
            os._exit(78)
        _sigkill()
    if point == "claimed":
        store.mark_proposal_item_sending = die
    else:
        garmin.upload_workout = die
    plan.apply(store, fake, c["p"], authorization=c["token"], today=today)
    os._exit(4)


@_step
def setup_open_week(n):
    """An approved, not yet applied addition of `n` sessions on `n` days."""
    from conftest import init_writer, owner_token, seed_current_evidence
    from runspector import plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    init_writer(store)
    seed_current_evidence(store, today)
    days = [today + timedelta(days=2 + k) for k in range(int(n))]
    p = plan.propose_change(store, [{"action": "add", "day": d.isoformat(), "kind": "easy",
                                     "minutes": 30 + 5 * k} for k, d in enumerate(days)],
                            today=today)
    tok = owner_token(store, p["id"], "apply", today=today)
    assert tok
    _ctx(p=p["id"], day=days[0].isoformat(), days=[d.isoformat() for d in days], token=tok)
    fake.save()


@_step
def continue_with_fresh_grant(later="now"):
    """A NEW owner grant for the same proposal (what the owner's next press
    issues): what it writes, and what stays recorded afterwards. `later`:
    the press comes after `CLAIM_STALE_MINUTES` - simulated by dating the
    claims back by that much (the clock moves; nothing else is touched)."""
    from datetime import UTC, datetime
    from datetime import timedelta as td

    from conftest import owner_apply
    from runspector import plan
    from runspector import store as store_mod
    from test_cancellation_contract import _calls, _claims, _events, _on_day
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    if later == "later":
        past = (datetime.now(UTC) - td(minutes=store_mod.CLAIM_STALE_MINUTES + 1)).isoformat()
        with store._conn() as cn:
            cn.execute("UPDATE proposal_items SET claimed_at=? WHERE proposal_id=?", (past, c["p"]))
    days = [date.fromisoformat(d) for d in c.get("days") or [c["day"]]]
    before = {d.isoformat(): _on_day(fake, d) for d in days}
    fake.data["calls"] = {}
    a = owner_apply(store, fake, c["p"], today=today)
    fake.save()
    _out({"uploads": _calls(fake, "upload"), "schedules": _calls(fake, "schedule"),
          "cancels": _calls(fake, "cancel"), "library": len(fake.data.get("library", {})),
          "before": before, "after": {d.isoformat(): _on_day(fake, d) for d in days},
          "claims": {str(k): v for k, v in _claims(store, c["p"]).items()},
          "sched_events": [e["outcome"] for e in _events(store, c["p"], "schedule")],
          "upload_events": [e["outcome"] for e in _events(store, c["p"], "upload")],
          "states": plan.item_states(plan.read(c["p"], store)), "error": a.get("error")})


# ── T3 (Codex) <-> AJ-01: the undo's completion boundary ─────────────────────

@_step
def undo_die(point, mode):
    """A complete undo (all confirmed on Garmin) interrupted during or after
    its terminal file save - an injected `OSError` (caught: the process ends
    normally) or a real SIGKILL."""
    from conftest import owner_undo
    from runspector import paths
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()

    def die():
        if mode == "sigkill":
            _sigkill(fake)
        raise OSError(28, "No space left on device")
    real = paths.write_authority_json

    def w(path, data, db=None):
        terminal = isinstance(data, dict) and data.get("undone_at")
        if terminal and point == "during":
            die()
        out = real(path, data, db)
        if terminal and point == "after":
            die()
        return out
    paths.write_authority_json = w
    try:
        owner_undo(store, fake, _ctx()["p"], today=today)
    except OSError:
        fake.save()
        _out("raised")
        return
    os._exit(4)                      # not reached: the undo was interrupted


@_step
def undo_kill_in_window():
    """AJ-01 / T3 UNRESOLVED crash window: every effect of the undo is
    confirmed on Garmin and the process is SIGKILLed at the one file save
    that would carry `undone_at` - before it lands. The undo's grant is kept
    in the context so the next step can try to reuse it."""
    from conftest import owner_token
    from runspector import paths, plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    tok = owner_token(store, c["p"], "undo", today=today)
    assert tok
    _ctx(undo_token=tok)
    real = paths.write_authority_json

    def w(path, data, db=None):
        if isinstance(data, dict) and data.get("undone_at"):
            _sigkill(fake)
        return real(path, data, db)
    paths.write_authority_json = w
    plan.undo(store, fake, c["p"], authorization=tok, today=today)
    os._exit(4)                      # not reached: the save was never made


@_step
def window_probe():
    """After the AJ-01 window, in a fresh process: what every surface says,
    and what each way of writing again does - the dead undo's grant (as an
    undo and as an apply), no grant at all, then a fresh owner apply and a
    fresh owner undo. Each attempt's provider calls are counted separately."""
    import contextlib
    import io

    from conftest import owner_apply, owner_undo
    from runspector import cli, paths, plan, write_guard
    from runspector.web import server
    from test_cancellation_contract import _calls, _on_day
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    day = date.fromisoformat(c["day"])
    r = plan.read(c["p"], store)
    view = server._proposal_view(r)
    paths.db_path = lambda: Path(store.path)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            cli.main(["doctor", "--offline"])
        except SystemExit:
            pass
    with store._conn() as cn:
        gstate = cn.execute("SELECT state FROM writer_grants WHERE token=?",
                            (write_guard._hash(c["undo_token"]),)).fetchone()["state"]
    seen = {"status": r["status"], "undone_at": r.get("undone_at"),
            "pending": plan.pending_of(r, today), "on_day": _on_day(fake, day),
            "describe": plan.describe_result(r), "doctor": buf.getvalue(),
            "view": {k: view.get(k) for k in ("status", "pending", "placed", "unknown",
                                              "can_undo", "uncertain_days", "interrupted_undo",
                                              "interrupted_undo_text", "offered_pending")},
            "changes": [x.get("id") for x in plan.changes_on_calendar(store)],
            "undo_grant": gstate}

    def attempt(name, fn):
        fake.data["calls"] = {}
        try:
            out = fn()
            res = {"status": out.get("status"), "error": out.get("error")}
        except write_guard.Denied as e:
            res = {"denied": str(e)[:200]}
        fake.save()
        res.update(uploads=_calls(fake, "upload"), schedules=_calls(fake, "schedule"),
                   cancels=_calls(fake, "cancel"), restores=_calls(fake, "restore"),
                   on_day=_on_day(fake, day))
        seen[name] = res
    attempt("reuse_undo_grant_as_undo",
            lambda: plan.undo(store, fake, c["p"], authorization=c["undo_token"], today=today))
    attempt("reuse_undo_grant_as_apply",
            lambda: plan.apply(store, fake, c["p"], authorization=c["undo_token"], today=today))
    attempt("apply_without_grant",
            lambda: plan.apply(store, fake, c["p"], authorization=None, today=today))
    attempt("fresh_apply", lambda: owner_apply(store, fake, c["p"], today=today))
    attempt("fresh_undo", lambda: owner_undo(store, fake, c["p"], today=today))
    seen["status_end"] = plan.read(c["p"], store)["status"]
    _out(seen)


# ── T5 (Codex) <-> AJ-03: one classification, every surface ─────────────────

@_step
def apply_kill_in_schedule(nth="1"):
    """Garmin files the `nth` scheduling; the process is SIGKILLed before the
    answer is recorded (claim `sending`, ledger `schedule` `unknown`)."""
    from runspector import plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    real = fake.schedule_workout
    seen = {"n": 0}

    def filed_then_killed(workout_id, date_str):
        out = real(workout_id, date_str)
        seen["n"] += 1
        if seen["n"] == int(nth):
            _sigkill(fake)
        return out
    fake.schedule_workout = filed_then_killed
    plan.apply(store, fake, c["p"], authorization=c["token"], today=today)
    os._exit(4)


@_step
def t5_surfaces():
    import contextlib
    import io

    from conftest import owner_click
    from runspector import cli, garmin, plan
    from runspector.web import server
    from test_cancellation_contract import _calls, _claims, _events, _on_day
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    from test_week_changes import _app
    _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    day = date.fromisoformat(c["day"])
    p = plan.read(c["p"], store)
    view = server._proposal_view(p)
    # `doctor` opens the app's database (`paths.db_path()`); the workers keep
    # theirs in `t.db` (`_store`) - the same file for this step.
    from runspector import paths
    paths.db_path = lambda: Path(store.path)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            cli.main(["doctor", "--offline"])
        except SystemExit:
            pass
    seen = {"claims": {str(k): v for k, v in _claims(store, c["p"]).items()},
            "sched_events": [e["outcome"] for e in _events(store, c["p"], "schedule")],
            "states": plan.item_states(p), "pending": plan.pending_of(p),
            "describe": plan.describe_result(p), "uncertain_days": p.get("uncertain_days"),
            "view": {k: view.get(k) for k in ("pending", "unknown", "placed", "item_states",
                                              "uncertain_days", "status")},
            "doctor": buf.getvalue(), "on_day_before": _on_day(fake, day)}
    # Following what the surfaces offer: the owner presses apply again.
    garmin.login = lambda tokenstore=None: fake
    fake.data["calls"] = {}
    out, code = owner_click(_app(store), "apply", {"proposal_id": c["p"]})
    fake.save()
    seen.update(api={"code": code, "ok": out.get("ok"), "pending": out.get("pending"),
                     "unknown": out.get("unknown"), "error": out.get("error")},
                uploads=_calls(fake, "upload"), schedules=_calls(fake, "schedule"),
                on_day_after=_on_day(fake, day),
                library=len(fake.data.get("library", {})))
    _out(seen)


if __name__ == "__main__":
    sys.path.insert(0, str(_SRC))     # this tree's runspector (RV4-02)
    STEPS[sys.argv[1]](*sys.argv[2:])
    sys.exit(0)


# ═══ test side ═══════════════════════════════════════════════════════════════

import pytest  # noqa: E402


@pytest.fixture()
def home(tmp_path, monkeypatch):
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


def test_aj_k0_workers_run_this_tree(home):
    assert Path(_run(home, "where")).resolve() == (_SRC / "runspector" / "__init__.py").resolve()


def test_aj02_k2_sigkill_inside_apply_leaves_no_reusable_approval(home):
    _run(home, "setup_open")
    _run(home, "apply_kill_in_readback", rc=-signal.SIGKILL)
    s = _run(home, "reuse_token")
    assert s["grant_state_after_kill"] == "used", s
    assert (s["status"], s["schedules"], s["uploads"], s["on_day"]) == ("blocked", 0, 0, []), s


@pytest.mark.parametrize("mode", ["sigkill", "exit78"])
def test_t1_a_dead_apply_leaves_no_reusable_grant_and_a_fresh_grant_continues(home, mode):
    """T1 <-> AJ-02: killed (SIGKILL or `os._exit(78)`) after a CONFIRMED
    upload. A fresh process with the SAME grant makes zero effects; a newly
    issued owner grant continues only as far as the durable record allows:
    it schedules the uploaded workout, it does not upload a second one."""
    _run(home, "setup_open")
    _run(home, "apply_die_after_upload", mode, rc=-signal.SIGKILL if mode == "sigkill" else 78)
    s = _run(home, "reuse_token")
    assert s["grant_state_after_kill"] == "used", s
    assert (s["status"], s["schedules"], s["uploads"], s["on_day"]) == ("blocked", 0, 0, []), s
    f = _run(home, "fresh_grant_apply")
    assert (f["uploads"], f["schedules"], f["library"]) == (0, 1, 1), f
    assert f["on_day"] == [f["workout"]] and not f["error"], f


@pytest.mark.parametrize("mode", ["exception", "sigkill"])
@pytest.mark.parametrize("kind", ["addition", "change"])
def test_t3_complete_undo_interrupted_after_its_terminal_save_stays_terminal(home, kind, mode):
    """T3 <-> AJ-01, the part that holds: interrupted AFTER the one file save
    that carries `undone_at` (an injected OSError or a real SIGKILL), then a
    fresh process - `undone`, nothing pending, an owner-approved apply
    writes nothing. Interrupted BEFORE or DURING that save is AJ-01,
    UNRESOLVED (`test_aj01_unresolved_window_...` and
    `test_r4_aj_final_audit::test_aj01_unresolved_...`)."""
    point = "after"
    _run(home, "setup_applied", kind)
    _run(home, "undo_die", point, mode, rc=-signal.SIGKILL if mode == "sigkill" else 0)
    s = _run(home, "look_and_reapply")
    ctx = json.loads((home / "ctx.json").read_text())
    want_day = [ctx["w1"]] if ctx["w1"] else []
    assert s["on_day_before"] == want_day, s
    assert ctx["p"] not in s["changes"], s
    assert (s["status"], s["pending"], s["schedules"], s["cancels"], s["uploads"],
            s["on_day_after"]) == ("undone", 0, 0, 0, 0, want_day), s
    assert s["apply_status"] == "blocked", s


def test_t5_a_killed_scheduling_is_unknown_on_every_surface(home):
    """T5 <-> AJ-03: SIGKILL after Garmin filed the scheduling, before the
    answer was recorded (claim `sending`, ledger `unknown`). A fresh process:
    the writer, the API view, the pending count, `describe_result` and
    `doctor` all say unknown - never "NOT scheduled", never "schedule them"
    - and pressing apply again (what a surface could offer) writes nothing."""
    _run(home, "setup_open")
    _run(home, "apply_kill_in_schedule", rc=-signal.SIGKILL)
    s = _run(home, "t5_surfaces")
    ctx = json.loads((home / "ctx.json").read_text())
    assert s["claims"].get("-1000") == "sending" and s["sched_events"] == ["unknown"], s
    assert len(s["on_day_before"]) == 1, s                       # Garmin filed it
    assert s["states"] == ["unknown remote outcome"] and s["pending"] == 0, s
    assert "NOT scheduled" not in s["describe"] and "is unclear" in s["describe"], s
    assert s["view"]["pending"] == 0 and s["view"]["unknown"] == 1, s
    assert s["view"]["item_states"] == ["unknown remote outcome"], s
    assert ctx["day"] in (s["uncertain_days"] or []), s
    assert "schedule them in Garmin Connect" not in s["doctor"], s["doctor"]
    assert "may already be on your calendar" in s["doctor"], s["doctor"]
    assert s["api"]["ok"] is not True, s
    assert (s["uploads"], s["schedules"], s["library"]) == (0, 0, 1), s
    assert s["on_day_after"] == s["on_day_before"], s



@pytest.mark.parametrize("mode", ["sigkill", "exit78"])
@pytest.mark.parametrize("point", ["claimed", "sending"])
def test_t1_a_killed_after_the_grant_is_consumed_before_any_provider_call(home, point, mode):
    """T1 boundary (A): the grant is consumed in the guard's validating
    transaction and the process dies (SIGKILL or `os._exit(78)`) before the
    FIRST provider call. The same grant in a fresh process authorizes zero
    effects. A new owner grant pressed at once writes nothing either: the
    dead apply's claim still holds the session. After `CLAIM_STALE_MINUTES`:

    - `claimed` (no request can have left): a new owner grant does the
      whole session once - one upload, one scheduling;
    - `sending` (the app cannot know the request did not leave): the claim
      turns `unknown` and is never uploaded again - zero effects, reported
      as an unknown outcome (the T4/T5 contract), never a duplicate."""
    _run(home, "setup_open")
    _run(home, "apply_die_before_upload", point, mode,
         rc=-signal.SIGKILL if mode == "sigkill" else 78)
    s = _run(home, "reuse_token")
    assert s["grant_state_after_kill"] == "used", s
    assert (s["status"], s["schedules"], s["uploads"], s["on_day"]) == ("blocked", 0, 0, []), s
    assert "used" in s["error"], s
    ctx = json.loads((home / "ctx.json").read_text())
    held = "in_flight" if point == "claimed" else "sending"
    n = _run(home, "continue_with_fresh_grant")
    assert (n["uploads"], n["schedules"], n["cancels"], n["library"]) == (0, 0, 0, 0), n
    assert n["claims"] == {"0": held} and n["after"][ctx["day"]] == [], n
    f = _run(home, "continue_with_fresh_grant", "later")
    if point == "claimed":
        assert (f["uploads"], f["schedules"], f["cancels"], f["library"]) == (1, 1, 0, 1), f
        assert len(f["after"][ctx["day"]]) == 1 and not f["error"], f
        assert f["states"] == ["confirmed placed"], f
    else:
        assert (f["uploads"], f["schedules"], f["cancels"], f["library"]) == (0, 0, 0, 0), f
        assert f["claims"] == {"0": "unknown"} and f["after"][ctx["day"]] == [], f
        assert f["states"] == ["unknown remote outcome"], f


def test_t1_c_a_fresh_grant_with_an_open_unknown_continues_only_safely(home):
    """T1 control (C), with an open unknown: a three-session week; session 1
    complete, session 2's scheduling filed by Garmin and the process
    SIGKILLed before the answer was recorded (unknown), session 3 not
    started. The dead apply's grant writes nothing. A FRESH owner grant
    continues only safely: it uploads and schedules session 3 once, never
    repeats session 1, never re-sends session 2's scheduling, and leaves
    the unknown unknown (claim `sending`, ledger `unknown`)."""
    _run(home, "setup_open_week", "3")
    _run(home, "apply_kill_in_schedule", "2", rc=-signal.SIGKILL)
    s = _run(home, "reuse_token")
    assert s["grant_state_after_kill"] == "used", s
    assert (s["status"], s["schedules"], s["uploads"]) == ("blocked", 0, 0), s
    f = _run(home, "continue_with_fresh_grant")
    d1, d2, d3 = json.loads((home / "ctx.json").read_text())["days"]
    assert (f["uploads"], f["schedules"], f["cancels"], f["library"]) == (1, 1, 0, 3), f
    assert f["after"][d1] == f["before"][d1] and len(f["before"][d1]) == 1, f
    assert f["after"][d2] == f["before"][d2] and len(f["before"][d2]) == 1, f   # filed, unknown
    assert f["before"][d3] == [] and len(f["after"][d3]) == 1, f
    assert f["claims"]["-1001"] == "sending", f                       # never cleared
    assert f["sched_events"] == ["confirmed", "unknown", "confirmed"], f
    assert f["upload_events"] == ["confirmed"] * 3, f
    assert f["states"] == ["confirmed placed", "unknown remote outcome", "confirmed placed"], f


@pytest.mark.parametrize("kind", ["addition", "change"])
def test_aj01_unresolved_window_no_false_terminal_no_replay_no_duplicate(home, kind):
    """AJ-01 / T3 UNRESOLVED - the crash window, bounded. Reached ONLY through
    a capable test double (the pinned adapter cannot cancel:
    `test_r4_aj01_unresolved`). Every effect of the undo is confirmed on
    Garmin and the process is SIGKILLed at its terminal file save. In a
    fresh process:

    - no false terminal completion: not `undone`, no `undone_at`;
    - the dead undo's grant is `used`: as an undo and as an apply it writes
      nothing; an apply with no grant writes nothing;
    - only a FRESH owner grant writes again. Addition: it puts the session
      back exactly once (the R4-03 re-apply `reproduce_replay_race`
      requires - the limitation: the undo's completion is not remembered).
      Change: nothing - the replacement is held, no duplicate on the day.
    - a fresh owner undo: addition takes the one session off again and
      closes; change is refused, nothing written.

    R1-01A R4-T3-notice (Owner-approved correction): the surfaces name the
    unfinished undo and the session it took off - the API view
    (`interrupted_undo`, `offered_pending` 0), `describe_result` and
    `doctor` - and none says "still to add" or advises applying or undoing
    again (the card: web-tests). Was: an applied proposal with 1 session
    still to add, and `doctor` "apply them again"."""
    _run(home, "setup_applied", kind)
    _run(home, "undo_kill_in_window", rc=-signal.SIGKILL)
    s = _run(home, "window_probe")
    ctx = json.loads((home / "ctx.json").read_text())
    old = [ctx["w1"]] if ctx["w1"] else []
    zero = {"uploads": 0, "schedules": 0, "cancels": 0, "restores": 0, "on_day": old}
    assert (s["status"], s["undone_at"], s["on_day"]) == ("applied", None, old), s
    assert s["undo_grant"] == "used", s
    for k in ("reuse_undo_grant_as_undo", "reuse_undo_grant_as_apply", "apply_without_grant"):
        got = dict(s[k])
        assert got.pop("status") == "blocked" and "used" in got.pop("error"), (k, s[k])
        assert got == zero, (k, s[k])
    assert "undone and closed" not in s["describe"].lower(), s["describe"]
    # R1-01A R4-T3-notice: was `"applied only in part" in doctor` and (addition)
    # `"Still NOT on Garmin: 1 session(s)" in describe`. `pending_of` (what an
    # apply would add) is unchanged; nothing offers it.
    v = s["view"]
    assert v["status"] == "applied" and v["pending"] == 1 and v["offered_pending"] == 0, v
    assert s["pending"] == 1, s
    new_name = "Easy run 30 min"
    assert [x["name"] for x in v["interrupted_undo"]] == [new_name], v
    assert v["interrupted_undo"][0]["day"] == ctx["day"], v
    for where, text in (("describe", s["describe"]), ("view", v["interrupted_undo_text"]),
                        ("doctor", s["doctor"])):
        assert "An undo of this change did not finish" in text, (where, text)
        assert f'{ctx["day"]} "{new_name}"' in text and "AJ-01" in text, (where, text)
    for where, text in (("describe", s["describe"]), ("doctor", s["doctor"])):
        low = text.lower()
        assert "still not on garmin" not in low and "apply them again" not in low, (where, text)
        assert "apply this proposal again" not in low and "undo it again" not in low, (where, text)
        assert "schedule them in garmin connect" not in low, (where, text)
    assert "applied only in part" in s["doctor"] and "0 applied only in part" in s["doctor"], s
    if kind == "addition":
        fa = s["fresh_apply"]
        assert (fa["uploads"], fa["schedules"], fa["cancels"], fa["restores"]) == (0, 1, 0, 0), s
        assert len(fa["on_day"]) == 1 and not fa["error"], s
        fu = s["fresh_undo"]
        assert (fu["cancels"], fu["schedules"], fu["on_day"], fu["status"]) == (1, 0, [], "undone"), s
        assert s["status_end"] == "undone", s
    else:
        fa = dict(s["fresh_apply"])
        assert fa.pop("error").startswith("not complete"), s
        assert fa.pop("status") == "applied" and fa == zero, s
        fu = dict(s["fresh_undo"])
        assert fu.pop("error").startswith("undo refused, nothing was changed"), s
        assert fu.pop("status") == "applied" and fu == zero, s
        assert s["status_end"] == "applied", s
