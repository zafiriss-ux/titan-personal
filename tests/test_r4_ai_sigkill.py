"""R1-01A AI-01 (final audit of e720a7e): a REAL SIGKILL in `_place` after
Garmin CONFIRMED the scheduling, then FRESH processes on the persisted state
(real flock, real SQLite file, real proposal files, the provider double's
state on disk). For a plain swap, a change and a plain addition:

- `inside`: killed INSIDE the one transaction that writes the scheduling
  claim `done` and the app's record of the calendar id
  (`Store.record_claimed_workout`), after the claim UPDATE ran and before
  the commit. SQLite rolls it back: the claim stays `sending` (RV4-08).
- `lost-record`: the state the OLD two-transaction order left - the claim
  committed `done`, the process killed before the record's calendar id was
  written (`plan._placed_unrecorded` reads it).

The oracle in both: the confirmed session is on the day; a fresh process's
undo never puts the replaced entry back beside it, never closes `undone`,
and for an addition never says "nothing of this proposal is on the
calendar"; a fresh re-apply never schedules it again.

The kill is `os.kill(os.getpid(), SIGKILL)` and the test asserts the exit
status -9. Each step runs to completion in its own process.

The file is also the worker: `python tests/test_r4_ai_sigkill.py <step>`.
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


@_step
def setup(kind):
    """A placed session E on D (swap / change), or nothing (addition); the
    proposal that replaces it - or adds one - proposed, not applied."""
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
        p = (plan.propose_change(store, [{"schedule_id": sid1, "action": "change",
                                          "kind": "easy", "minutes": 30}], today=today)
             if kind == "change" else
             plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1]))
    _ctx(p=p["id"], day=day.isoformat(), w1=w1)
    fake.data["calls"] = {}
    fake.save()


@_step
def apply_sigkill(mode):
    """SIGKILL right after Garmin confirmed the scheduling (the receipt is
    in the ledger, the provider's state saved)."""
    from conftest import owner_apply
    from runspector import store as store_mod
    from runspector.store import Store
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    real = Store.record_claimed_workout

    def rcw(self, proposal_id, index, workout_id, **kw):
        if kw.get("schedule_id") is None:
            return real(self, proposal_id, index, workout_id, **kw)
        if mode == "inside":
            # The claim UPDATE runs on the open transaction; the record's
            # `created_at` is evaluated next - the kill lands there.
            store_mod._now = lambda: _sigkill(fake)
            return real(self, proposal_id, index, workout_id, **kw)
        self.record_proposal_item(proposal_id, index, workout_id)    # the old first step
        _sigkill(fake)
        return None                   # never reached
    Store.record_claimed_workout = rcw
    owner_apply(store, fake, _ctx()["p"], today=today)
    os._exit(4)                       # never reached


def _state(store, fake, pid, day):
    from test_cancellation_contract import _claims, _events, _on_day
    return {"on_day": _on_day(fake, day),
            "claims": {str(k): v for k, v in _claims(store, pid).items()},
            "sched": [[e["action"], e["outcome"], e["evidence"].get("workout_id")]
                      for e in _events(store, pid, "schedule")],
            "record": {str(w["workout_id"]): w["schedule_id"] for w in store.own_workouts()}}


@_step
def undo():
    from conftest import owner_undo
    from runspector import plan
    from test_cancellation_contract import _calls
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    day = date.fromisoformat(c["day"])
    before = _state(store, fake, c["p"], day)
    fake.data["calls"] = {}
    u = owner_undo(store, fake, c["p"], today=today)
    fake.save()
    _out({"before": before, "after": _state(store, fake, c["p"], day),
          "restores": _calls(fake, "restore"), "cancels": _calls(fake, "cancel"),
          "status": plan.read(c["p"], store)["status"], "error": u.get("error"),
          "warnings": u.get("warnings"), "uncertain_days": u.get("uncertain_days")})


@_step
def reapply():
    from conftest import owner_apply
    from runspector import plan
    from test_cancellation_contract import _calls, _on_day
    from test_r4_process_safety import _ctx, _disk_fake, _store, _worker_env
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    c = _ctx()
    day = date.fromisoformat(c["day"])
    fake.data["calls"] = {}
    a = owner_apply(store, fake, c["p"], today=today)
    fake.save()
    r = plan.read(c["p"], store)
    _out({"schedules": _calls(fake, "schedule"), "uploads": _calls(fake, "upload"),
          "on_day": _on_day(fake, day), "pending": plan.pending_of(r, today),
          "uncertain_days": r.get("uncertain_days"), "warnings": a.get("warnings")})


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


@pytest.mark.parametrize("mode", ["inside", "lost-record"])
@pytest.mark.parametrize("kind", ["swap", "change", "addition"])
def test_ai01_sigkill_after_a_confirmed_scheduling_then_a_fresh_undo(home, kind, mode):
    _run(home, "setup", kind)
    _run(home, "apply_sigkill", mode, rc=-signal.SIGKILL)
    u = _run(home, "undo")
    ctx = json.loads((home / "ctx.json").read_text())
    b = u["before"]
    assert [s[:2] for s in b["sched"]] == [["apply", "confirmed"]], b
    new = b["sched"][0][2]
    assert b["on_day"] == [new], b
    assert b["record"].get(str(new)) is None, b                  # no calendar id on record
    # inside: rolled back with the transaction; lost-record: the old state
    assert b["claims"][str(-1000)] == ("sending" if mode == "inside" else "done"), b
    # the oracle
    assert u["after"]["on_day"] == [new] and u["restores"] == 0 and u["cancels"] == 0, u
    assert ctx["w1"] is None or ctx["w1"] not in u["after"]["on_day"], u
    assert u["status"] == "applied", u
    assert ctx["day"] in (u["uncertain_days"] or []) or ctx["day"] in (u["error"] or ""), u
    if kind == "addition":
        assert "nothing of this proposal is on the calendar" not in (u["error"] or ""), u
    a = _run(home, "reapply")
    assert a["schedules"] == 0 and a["uploads"] == 0 and a["on_day"] == [new], a
    assert a["pending"] == 0 and ctx["day"] in (a["uncertain_days"] or []), a
