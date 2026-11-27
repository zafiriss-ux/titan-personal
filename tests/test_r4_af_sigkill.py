"""R1-01A AF-01 (final audit of ce7c840): a REAL SIGKILL between the record
write and the claim release - in the undo loop (K4) and inside a dashboard
read's locked ledger replay (K5) - and then FRESH processes on the persisted
state: the real flock on `<db>.writer.lock`, the real SQLite file, the real
proposal files, the provider double's state on disk.

The kill is `os.kill(os.getpid(), SIGKILL)` and the test asserts the exit
status -9. Each step runs to completion in its own process (`subprocess.run`):
no step waits for another, nothing waits for time to pass.

The oracle: the next locked recovery releases the provably orphaned claim
(the session is off Garmin and the app's record says so), repeated reads
keep the result, a later apply schedules the session exactly once, and a
further apply schedules nothing (no duplicate).

The file is also the worker: `python tests/test_r4_af_sigkill.py <step>`.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

T = 60  # seconds per step; a timeout is a failure
_HERE = Path(__file__).resolve()
_SRC = _HERE.parents[1] / "src"


# ═══ worker side ═════════════════════════════════════════════════════════════

def _sigkill(fake=None):
    if fake is not None:
        fake.save()                  # what Garmin did stays done
    os.kill(os.getpid(), signal.SIGKILL)


STEPS = {}


def _step(f):
    STEPS[f.__name__] = f
    return f


@_step
def setup_placed():
    from test_r4_process_safety import setup_placed as s
    s()


@_step
def undo_sigkill_before_claim_release():
    """K4: the undo's cancellation is confirmed and the app's record cleared;
    SIGKILL before the scheduling claim is released."""
    from conftest import owner_undo
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    store.release_schedule_claim = lambda *a, **k: _sigkill(fake)
    owner_undo(store, fake, _ctx()["p"], today=today)
    os._exit(4)                       # never reached


@_step
def undo_crash_in_record():
    """The undo's cancellation is confirmed; the record write raises (an
    injected BaseException) - the record still names the calendar id, the
    claim is still 'done'. This process then exits normally."""
    from conftest import owner_undo
    from test_cancellation_contract import _Crash
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()

    def crash(*a, **k):
        raise _Crash()
    store.record_workout = crash
    try:
        owner_undo(store, fake, _ctx()["p"], today=today)
    except _Crash:
        pass
    fake.save()


@_step
def read_sigkill_inside_replay():
    """K5: a dashboard read whose ledger replay (inside the writer lock)
    clears the app's record and is SIGKILLed before it releases the claim."""
    from runspector import plan
    from test_r4_process_safety import _ctx, _store, _worker_env
    _worker_env()
    store = _store()
    store.release_schedule_claim = lambda *a, **k: _sigkill()
    plan.read(_ctx()["p"], store)
    os._exit(4)                       # never reached


@_step
def setup_swap_applied():
    """P places W1 on D; a swap S replaces it with N (applied)."""
    from conftest import init_writer, owner_apply, seed_current_evidence
    from runspector import plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    init_writer(store)
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    placed = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    out = owner_apply(store, fake, placed["id"], today=today)
    sid1 = out["items"][0]["schedule_id"]
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    o = owner_apply(store, fake, swap["id"], today=today)
    assert o["status"] == "applied" and not o.get("error"), o
    _ctx(p=swap["id"], day=day.isoformat(), w1=out["items"][0]["workout_id"], sid1=sid1,
         n=o["items"][0]["workout_id"])
    fake.data["calls"] = {}
    fake.save()


@_step
def undo_sigkill_after_restore():
    """AF-07 (K3): the undo's put-back is CONFIRMED in the ledger; SIGKILL
    before the proposal file and the app's record follow."""
    from conftest import owner_undo
    from runspector import plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    plan._untake = lambda *a, **k: _sigkill(fake)
    owner_undo(store, fake, _ctx()["p"], today=today)
    os._exit(4)                       # never reached


@_step
def act(what):
    from test_r4_process_safety import act as a
    a(what, "p")


@_step
def observe():
    from test_r4_process_safety import observe as o
    o()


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


def _ctx(home):
    return json.loads((home / "ctx.json").read_text())


def _recovers_and_never_duplicates(home, ctx):
    """Fresh processes: a read releases the orphaned claim and keeps it so
    (three reads, then three more), an apply schedules the session ONCE, a
    further apply schedules nothing."""
    r = _run(home, "act", "read")
    assert [x["schedule_ids"] for x in r["answer"]] == [[None]] * 3, r
    assert "-1000" not in r["after"]["p"]["claims"], r              # released
    assert r["after"]["p"]["claims"].get("0") == "done", r          # the upload stays ours
    assert r["after"]["assoc"][str(ctx["wid"])] is None and r["after"]["on_day"] == []
    r2 = _run(home, "act", "read")
    assert r2["after"]["p"]["claims"] == r["after"]["p"]["claims"], r2   # idempotent
    (home / "ctx.json").write_text(json.dumps({**ctx, "next_sid": ctx["sid"]}))
    a = _run(home, "act", "apply")
    assert not any("another apply is scheduling it" in w for w in a["answer"]["warnings"] or []), a
    assert a["after"]["calls"].get("schedule") == 1 and a["after"]["calls"].get("upload", 0) == 0, a
    assert a["after"]["on_day"] == [ctx["wid"]], a
    assert a["after"]["p"]["claims"].get("-1000") == "done", a
    a2 = _run(home, "act", "apply")
    assert a2["after"]["calls"].get("schedule", 0) == 0 and a2["after"]["calls"].get("upload", 0) == 0
    assert a2["after"]["on_day"] == [ctx["wid"]], a2


def test_k4_sigkill_between_record_and_claim_release_in_undo_recovers_once(home):
    _run(home, "setup_placed")
    _run(home, "undo_sigkill_before_claim_release", rc=-signal.SIGKILL)
    ctx = _ctx(home)
    v = _run(home, "observe")
    # The state the kill left: off Garmin, confirmed in the ledger, the
    # record cleared, the claim still 'done', the file still says placed.
    assert v["on_day"] == [] and v["p"]["unschedule"] == [["undo", "confirmed"]], v
    assert v["assoc"][str(ctx["wid"])] is None and v["p"]["claims"].get("-1000") == "done", v
    assert v["p"]["items"][0]["schedule_id"] == ctx["sid"] and v["p"]["status"] == "applied", v
    _recovers_and_never_duplicates(home, ctx)


def test_k5_sigkill_inside_the_locked_read_replay_recovers_once(home):
    _run(home, "setup_placed")
    _run(home, "undo_crash_in_record")
    ctx = _ctx(home)
    v = _run(home, "observe")
    assert v["assoc"][str(ctx["wid"])] == ctx["sid"] and v["p"]["claims"].get("-1000") == "done", v
    _run(home, "read_sigkill_inside_replay", rc=-signal.SIGKILL)
    v = _run(home, "observe")
    # The replay's first write is durable, its second never happened.
    assert v["assoc"][str(ctx["wid"])] is None and v["p"]["claims"].get("-1000") == "done", v
    _recovers_and_never_duplicates(home, ctx)


def test_k3_sigkill_after_a_confirmed_restore_fails_closed(home):
    """AF-07 (documented limitation, not fixed): the state is not recovered,
    but it fails closed - no second put-back, never 'undone', and a
    re-apply writes nothing beside the restored session."""
    _run(home, "setup_swap_applied")
    _run(home, "undo_sigkill_after_restore", rc=-signal.SIGKILL)
    ctx = _ctx(home)
    u = _run(home, "act", "undo")
    assert u["after"]["calls"].get("restore", 0) == 0 and u["after"]["on_day"] == [ctx["w1"]], u
    assert u["after"]["p"]["status"] != "undone" and u["answer"]["error"], u
    a = _run(home, "act", "apply")
    assert a["after"]["calls"].get("schedule", 0) == 0 and a["after"]["calls"].get("upload", 0) == 0
    assert a["after"]["on_day"] == [ctx["w1"]], a
