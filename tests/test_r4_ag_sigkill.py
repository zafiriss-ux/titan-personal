"""R1-01A AG-01 (final audit of 9cff22b): a REAL SIGKILL, then FRESH
processes on the persisted state (real flock, real SQLite file, real proposal
files, the provider double's state on disk).

- G1: the later change A's confirmed cancellation of a session the earlier
  change Y placed, then SIGKILL inside `_after_removal` before
  `_mark_taken_off` - the file mark is never written.
- G2: Y's own apply dies by SIGKILL right after its session was scheduled
  (before its file was saved); a sync and a later change A then move it on -
  A's mark matches nothing in Y's stale file.

The oracle in both: Y's undo refuses to put the original back while its
moved copy is on the calendar ("a later change moved it on") - decided from
the writer ledger, not from the lost or mismatched mark. No restore, nothing
on the old day, Y stays applied.

The kill is `os.kill(os.getpid(), SIGKILL)` and the test asserts the exit
status -9. Each step runs to completion in its own process.

The file is also the worker: `python tests/test_r4_ag_sigkill.py <step>`.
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

def _sigkill(fake=None):
    if fake is not None:
        fake.save()                  # what Garmin did stays done
    os.kill(os.getpid(), signal.SIGKILL)


def _out(x):
    print("@@" + json.dumps(["out", x], default=str), flush=True)


STEPS = {}


def _step(f):
    STEPS[f.__name__] = f
    return f


def _start(store, fake, today):
    from conftest import init_writer, owner_apply, seed_current_evidence
    from runspector import plan
    init_writer(store)
    seed_current_evidence(store, today)
    d1, d2, d3 = (today + timedelta(days=k) for k in (2, 3, 4))
    z = plan.propose(store, "easy", duration_min=40, day=d1, today=today)
    oz = owner_apply(store, fake, z["id"], today=today)
    assert oz["status"] == "applied" and not oz.get("error"), oz
    y = plan.propose_change(store, [{"schedule_id": oz["items"][0]["schedule_id"],
                                     "action": "move", "day": d2.isoformat()}], today=today)
    return d1, d2, d3, oz["items"][0]["workout_id"], y


@_step
def setup_moved():
    """Z on D1; Y moved it to D2 (applied); A, moving it on to D3, proposed."""
    from conftest import owner_apply
    from runspector import plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    d1, d2, d3, wz, y = _start(store, fake, today)
    oy = owner_apply(store, fake, y["id"], today=today)
    assert oy["status"] == "applied" and not oy.get("error"), oy
    a = plan.propose_change(store, [{"schedule_id": oy["items"][0]["schedule_id"],
                                     "action": "move", "day": d3.isoformat()}], today=today)
    _ctx(y=y["id"], a=a["id"], wz=wz, d1=d1.isoformat(), d2=d2.isoformat(), d3=d3.isoformat())
    fake.data["calls"] = {}
    fake.save()


@_step
def apply_a_sigkill_before_mark():
    """G1: SIGKILL in place of `_mark_taken_off` (after the confirmed
    cancellation and the record write)."""
    from conftest import owner_apply
    from runspector import plan
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    plan._mark_taken_off = lambda *a, **k: _sigkill(fake)
    owner_apply(store, fake, _ctx()["a"], today=today)
    os._exit(4)                       # never reached


@_step
def read_then_apply_a():
    from conftest import owner_apply
    from runspector import plan
    from test_cancellation_contract import _on_day
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    plan.read(c["a"], store)
    out = owner_apply(store, fake, c["a"], today=today)
    fake.save()
    ra, ry = plan.read(c["a"], store), plan.read(c["y"], store)
    _out({"error": out.get("error"), "a_status": ra["status"],
          "n": ra["items"][0]["workout_id"], "y_mark": ry["items"][0].get("taken_off_by"),
          "d2": _on_day(fake, date.fromisoformat(c["d2"])),
          "d3": _on_day(fake, date.fromisoformat(c["d3"]))})


@_step
def setup_unapplied():
    """Z on D1; Y (moving it to D2) proposed, not applied."""
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    d1, d2, d3, wz, y = _start(store, fake, today)
    _ctx(y=y["id"], wz=wz, d1=d1.isoformat(), d2=d2.isoformat(), d3=d3.isoformat())
    fake.data["calls"] = {}
    fake.save()


@_step
def apply_y_sigkill_after_scheduling():
    """G2: SIGKILL in place of the device push - the session is scheduled
    (confirmed), Y's file is not saved."""
    from conftest import owner_apply
    from runspector import garmin
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    garmin.push_to_device = lambda *a, **k: _sigkill(fake)
    owner_apply(store, fake, _ctx()["y"], today=today)
    os._exit(4)                       # never reached


@_step
def sync_and_move_on():
    from conftest import owner_apply
    from runspector import garmin, plan
    from test_cancellation_contract import _on_day
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    lo, hi = today - timedelta(days=7), today + timedelta(days=14)
    entries, _complete = garmin.fetch_scheduled_workouts(fake, lo, hi)
    store.replace_scheduled_workouts(entries, lo, hi)
    c = _ctx()
    sidw = plan.read(c["y"], store)["items"][0]["schedule_id"]
    a = plan.propose_change(store, [{"schedule_id": sidw, "action": "move", "day": c["d3"]}],
                            today=today)
    _ctx(a=a["id"])
    out = owner_apply(store, fake, a["id"], today=today)
    fake.save()
    ra = plan.read(a["id"], store)
    _out({"error": out.get("error"), "sidw": sidw, "a_status": ra["status"],
          "n": ra["items"][0]["workout_id"],
          "d2": _on_day(fake, date.fromisoformat(c["d2"])),
          "d3": _on_day(fake, date.fromisoformat(c["d3"]))})


@_step
def undo_y():
    from conftest import owner_undo
    from runspector import plan
    from test_cancellation_contract import _on_day
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    fake.data["calls"] = {}
    c = _ctx()
    out = owner_undo(store, fake, c["y"], today=today)
    fake.save()
    _out({"restores": fake.data.get("calls", {}).get("restore", 0),
          "d1": _on_day(fake, date.fromisoformat(c["d1"])),
          "d3": _on_day(fake, date.fromisoformat(c["d3"])),
          "y_status": plan.read(c["y"], store)["status"],
          "error": out.get("error"), "warnings": out.get("warnings")})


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


def _undo_refused(home, n):
    u = _run(home, "undo_y")
    assert {k: u[k] for k in ("restores", "d1", "d3", "y_status")} == {
        "restores": 0, "d1": [], "d3": [n], "y_status": "applied"}, u
    # R1-01A R4-AH-01: refused WHOLE before anything is written - an error.
    assert "a later change moved it on" in (u["error"] or ""), u


def test_g1_sigkill_before_the_taken_off_mark_keeps_the_moved_on_guard(home):
    _run(home, "setup_moved")
    _run(home, "apply_a_sigkill_before_mark", rc=-signal.SIGKILL)
    a = _run(home, "read_then_apply_a")
    assert a["a_status"] == "applied" and a["d2"] == [] and a["d3"] == [a["n"]], a
    assert not a["y_mark"], a                                  # the mark is lost
    _undo_refused(home, a["n"])


def test_g2_sigkill_in_the_earlier_apply_after_scheduling_keeps_the_moved_on_guard(home):
    _run(home, "setup_unapplied")
    _run(home, "apply_y_sigkill_after_scheduling", rc=-signal.SIGKILL)
    m = _run(home, "sync_and_move_on")
    assert m["sidw"] and not m["error"] and m["a_status"] == "applied", m
    assert m["d2"] == [] and m["d3"] == [m["n"]], m
    _undo_refused(home, m["n"])
