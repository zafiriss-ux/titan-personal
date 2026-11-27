"""R4 across processes: the real flock on `<db>.writer.lock`, the real SQLite
file and the real proposal files, each step in its OWN Python process.

Two kinds of evidence, named apart:

- `test_process_lock_*`: competing processes. The orchestration is
  line-by-line over pipes: a worker announces where it stands ("@@" lines on
  stdout) and waits on stdin for "go". A timeout is a failure, never pacing;
  nothing waits for time to pass.
- `test_hardkill_*`: a worker dies with `os._exit(137)` at a fault point - no
  `finally`, no `except`, no flush of anything the app holds in memory;
  exactly what a SIGKILL leaves. A FRESH process then reopens the persisted
  state and acts. (Exception-injection tests are elsewhere, named
  `test_exception_*`; they are not hard-kill proof.)

Garmin is the FakeGarmin-derived `_Cancel` double, its state kept in a JSON
file beside the database: the "provider" outlives the app's process, as
Garmin does. Offline; no real adapter.

The file is also the worker: `python tests/test_r4_process_safety.py <step>`.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from datetime import timedelta
from pathlib import Path

T = 30  # seconds per wait; a timeout is a failure
_HERE = Path(__file__).resolve()
#: RV4-02: the tree this file sits in. Workers import `runspector` from HERE,
#: never from whatever editable install the interpreter carries: a copy of the
#: tree (a mutant, another checkout) is tested against its own code.
_SRC = _HERE.parents[1] / "src"


# ═══ worker side ═════════════════════════════════════════════════════════════

def _home() -> Path:
    return Path(os.environ["RUNSPECTOR_HOME"])


def _emit(tag, payload=None):
    print("@@" + json.dumps([tag, payload], default=str), flush=True)


def _wait_go():
    line = sys.stdin.readline()
    if line.strip() != "go":
        os._exit(3)


def _ctx(**update):
    f = _home() / "ctx.json"
    data = json.loads(f.read_text()) if f.exists() else {}
    if update:
        data.update(update)
        f.write_text(json.dumps(data))
    return data


def _worker_env():
    from conftest import TODAY, FakeGarmin
    from runspector import garmin, paths
    garmin.adapter_class = lambda: FakeGarmin
    paths.legacy_program = lambda: None
    paths.today = lambda: TODAY
    return TODAY


def _disk_fake():
    """The provider double, its state on disk: loaded at start, saved at the
    end of a step and by `_die` (what Garmin did before the app died stays
    done)."""
    from test_cancellation_contract import _Cancel

    class Disk(_Cancel):
        file = _home() / "fake.json"

        def __init__(self):
            data = json.loads(self.file.read_text()) if self.file.exists() else {}
            for k in ("library", "schedule"):
                data[k] = {int(i): v for i, v in data.get(k, {}).items()}
            super().__init__(**data)

        def save(self):
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data))
            os.replace(tmp, self.file)

        def schedule_workout(self, workout_id, date_str):
            res = super().schedule_workout(workout_id, date_str)
            if self.data.pop("die_after_filing", False):
                _die(self)            # Garmin filed the entry; the answer never arrives
            return res
    return Disk()


def _die(fake):
    fake.save()
    os._exit(137)


def _store():
    from runspector.store import Store
    return Store(_home() / "t.db")


def _view(store, fake, day):
    """What every step reports: the provider, the ledger, the claims, the app's
    record and the proposal files - read WITHOUT `plan.read` (no recovery)."""
    from runspector import paths, plan
    from test_cancellation_contract import _claims, _events, _on_day
    ctx = _ctx()
    out = {"on_day": _on_day(fake, day), "calls": dict(fake.data.get("calls", {})),
           "assoc": {str(w["workout_id"]): w["schedule_id"] for w in store.own_workouts()}}
    for name in ("p", "a", "b"):
        pid = ctx.get(name)
        if not pid:
            continue
        f = paths.read_json(plan._path(pid))
        out[name] = {
            "status": f.get("status"),
            "items": [{k: it.get(k) for k in ("workout_id", "schedule_id")} for it in f["items"]],
            "removed": [r.get("removed") for r in f.get("replaces") or []],
            "claims": {str(k): v for k, v in _claims(store, pid).items()},
            "unschedule": [(e["action"], e["outcome"]) for e in _events(store, pid)],
            "schedule": [(e["action"], e["outcome"]) for e in _events(store, pid, "schedule")],
        }
    return out


STEPS = {}


def _step(f):
    STEPS[f.__name__] = f
    return f


@_step
def setup_swap():
    from conftest import init_writer, owner_apply, seed_current_evidence
    from runspector import plan
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    init_writer(store)
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    placed = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    out = owner_apply(store, fake, placed["id"], today=today)
    assert out["status"] == "applied", out
    sid1 = out["items"][0]["schedule_id"]
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    _ctx(p=swap["id"], day=day.isoformat(), w1=out["items"][0]["workout_id"], sid1=sid1)
    fake.data["calls"] = {}
    fake.save()


@_step
def apply_swap_die_after_removal():
    """Dies after the ledger CONFIRMED the swap's cancellation, before the
    proposal file or the app's record followed."""
    from conftest import owner_apply
    from runspector import plan
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    plan._after_removal = lambda *a, **k: _die(fake)
    owner_apply(store, fake, _ctx()["p"], today=today)
    os._exit(4)                       # never reached


@_step
def setup_remove_then_add(other_day="0"):
    """A takes X off D (confirmed); B adds a session on D (or on D+1)."""
    from conftest import init_writer, owner_apply, seed_current_evidence
    from runspector import plan
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    init_writer(store)
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    placed = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    out = owner_apply(store, fake, placed["id"], today=today)
    sid1 = out["items"][0]["schedule_id"]
    a = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    b_day = day + timedelta(days=int(other_day))
    b = plan.propose_change(store, [{"action": "add", "day": b_day.isoformat(), "kind": "easy",
                                     "minutes": 30}], today=today)
    oa = owner_apply(store, fake, a["id"], today=today)
    assert oa["status"] == "applied", oa
    _ctx(a=a["id"], b=b["id"], day=day.isoformat(), b_day=b_day.isoformat(),
         w1=out["items"][0]["workout_id"], sid1=sid1)
    fake.data["calls"] = {}
    fake.save()


@_step
def apply_b_die(fault):
    """'filed': Garmin files B's entry, the process dies before the answer.
    'receipt': the confirmed receipt is in the ledger, the process dies
    before the claim and the record follow."""
    from conftest import owner_apply
    from runspector import plan
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    if fault == "filed":
        fake.data["die_after_filing"] = True
    else:
        # R1-01A R4-AI-01: the claim and the record are one call now
        # (`record_claimed_workout`, one transaction); the kill is put in
        # place of it - the same point (was `record_proposal_item`).
        real = store.record_claimed_workout

        def record(pid, idx, wid, **kw):
            if idx <= plan.SCHEDULE_CLAIM_BASE:
                _die(fake)
            return real(pid, idx, wid, **kw)
        store.record_claimed_workout = record
    owner_apply(store, fake, _ctx()["b"], today=today)
    os._exit(4)


@_step
def setup_placed():
    from conftest import init_writer, owner_apply, seed_current_evidence
    from runspector import plan
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    init_writer(store)
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    assert out["status"] == "applied", out
    _ctx(p=p["id"], day=day.isoformat(), wid=out["items"][0]["workout_id"],
         sid=out["items"][0]["schedule_id"])
    fake.data["calls"] = {}
    fake.save()


@_step
def undo_die_after_cancel():
    """The undo's cancellation is CONFIRMED in the ledger; the process dies
    before the app's record, the claim and the proposal file follow."""
    from conftest import owner_undo
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    store.record_workout = lambda *a, **k: _die(fake)
    owner_undo(store, fake, _ctx()["p"], today=today)
    os._exit(4)


@_step
def observe():
    from datetime import date
    _worker_env()
    store, fake = _store(), _disk_fake()
    _emit("result", _view(store, fake, date.fromisoformat(_ctx()["day"])))


@_step
def act(what, name):
    """A fresh process: `read` (three times), `apply` or `undo` of proposal
    `name`, by the owner; reports the answer and the state after it."""
    from datetime import date

    from conftest import owner_apply, owner_undo
    from runspector import plan
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    ctx = _ctx()
    pid = ctx[name]
    if "next_sid" in ctx:
        fake.data["next_schedule_ids"] = [ctx["next_sid"]]
    fake.data["calls"] = {}
    answer = None
    if what == "read":
        answer = [plan.read(pid, store) for _ in range(3)]
        answer = [{"status": p["status"], "removed": [r.get("removed") for r in p.get("replaces") or []],
                   "schedule_ids": [it.get("schedule_id") for it in p["items"]]} for p in answer]
    elif what == "apply":
        out = owner_apply(store, fake, pid, today=today)
        answer = {k: out.get(k) for k in ("status", "error", "warnings")}
    else:
        out = owner_undo(store, fake, pid, today=today)
        answer = {k: out.get(k) for k in ("status", "error", "warnings", "restored")}
    fake.save()
    _emit("result", {"answer": answer, "after": _view(store, fake, date.fromisoformat(ctx["day"]))})


@_step
def hold_lock():
    from runspector import write_guard
    _worker_env()
    with write_guard.lock_for(_home() / "t.db") as held:
        _emit("held", held)
        _wait_go()
    _emit("released")


@_step
def read_paused():
    """A dashboard read of P that pauses after its replay check (outside the
    lock) and reports its non-blocking lock attempt."""
    import contextlib

    from runspector import plan, write_guard
    _worker_env()
    store = _store()
    real_plan, real_lock = plan._replay_plan, write_guard.lock_for
    decided = []

    def hooked(st, p):
        steps = real_plan(st, p)
        decided.append(steps)
        if len(decided) == 1:
            _emit("checked", steps)
            _wait_go()
        return steps

    @contextlib.contextmanager
    def watched(path, *, blocking=True):
        with real_lock(path, blocking=blocking) as held:
            if not blocking:
                _emit("tried", held)
            yield held
    plan._replay_plan, write_guard.lock_for = hooked, watched
    p = plan.read(_ctx()["p"], store)
    _emit("result", {"decided": decided, "schedule_ids": [it.get("schedule_id") for it in p["items"]]})


@_step
def authorize_paused_then_apply():
    """The owner's apply, its approval step (`write_guard.authorize`, which
    reads the proposal INSIDE the writer lock) paused there before its replay
    decision. The authority is the file's: `owner_apply` would read - and
    recover - before the lock."""
    from runspector import paths, plan, write_guard
    today = _worker_env()
    store, fake = _store(), _disk_fake()
    ctx = _ctx()
    fake.data.update(next_schedule_ids=[ctx["sid"]], calls={})
    real_plan = plan._replay_plan
    first = []

    def hooked(st, p):
        if not first:
            first.append(1)
            _emit("inside")
            _wait_go()
        return real_plan(st, p)
    plan._replay_plan = hooked
    a = paths.read_json(plan._path(ctx["p"]))["authority"]
    token = write_guard.authorize(store, ctx["p"], principal="owner", action="apply",
                                  revision=a["revision"], epoch=a["epoch"], digest=a["digest"])
    out = plan.apply(store, fake, ctx["p"], authorization=token, today=today)
    fake.save()
    _emit("result", {"status": out.get("status"), "calls": fake.data.get("calls", {}),
                     "schedule_ids": [it.get("schedule_id") for it in out["items"]]})


def _worker_main(argv):
    STEPS[argv[0]](*argv[1:])


@_step
def where():
    """RV4-02: which `runspector` this worker imported."""
    import runspector
    _emit("where", str(Path(runspector.__file__).resolve()))


if __name__ == "__main__":
    sys.path.insert(0, str(_SRC))     # before any `runspector` import (RV4-02)
    _worker_main(sys.argv[1:])
    sys.exit(0)


# ═══ test side ═══════════════════════════════════════════════════════════════

import pytest  # noqa: E402


@pytest.fixture()
def home(tmp_path, monkeypatch):
    h = tmp_path / "proc-home"
    h.mkdir(mode=0o700)
    monkeypatch.setenv("RUNSPECTOR_HOME", str(h))
    return h


def _worker_os_env() -> dict:
    """RV4-02: the worker's environment - this tree's `src` first on
    PYTHONPATH (as tests/test_writer_lock_scope.py does), so the worker never
    imports another tree's code."""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(_SRC), env.get("PYTHONPATH", "")) if x)
    return env


class _Worker:
    """One worker process. Its "@@" lines are read by a thread into a queue,
    so every wait is `queue.get(timeout=T)` - no polling, no sleeps."""

    def __init__(self, home, step, *args):
        self.err = open(home / f"{step}-{os.getpid()}-{id(self)}.err", "w")  # noqa: SIM115
        self.proc = subprocess.Popen(
            [sys.executable, str(_HERE), step, *args], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=self.err, text=True, env=_worker_os_env(),
            cwd=str(_HERE.parents[1]))
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            if line.startswith("@@"):
                self.lines.put(json.loads(line[2:]))
        self.lines.put(["<eof>", None])

    def expect(self, tag):
        got, payload = self.lines.get(timeout=T)
        assert got == tag, (got, payload, self.stderr())
        return payload

    def go(self):
        self.proc.stdin.write("go\n")
        self.proc.stdin.flush()

    def finish(self, rc=0):
        assert self.proc.wait(timeout=T) == rc, self.stderr()
        self.err.close()

    def stderr(self):
        self.err.flush()
        return Path(self.err.name).read_text()[-3000:]


def _run(home, step, *args, rc=0):
    w = _Worker(home, step, *args)
    w.proc.stdin.close()
    w.finish(rc)
    out = []
    while True:
        tag, payload = w.lines.get(timeout=T)
        if tag == "<eof>":
            return out[-1] if out else None
        out.append(payload)


def _ctx_of(home):
    return json.loads((home / "ctx.json").read_text())


# ── the code under test ─────────────────────────────────────────────────────

def test_process_workers_import_runspector_from_this_tree(home):
    """RV4-02: a worker runs THIS tree's `runspector` - the one in the `src`
    beside these tests - never an editable install of another checkout; and
    so does the test process (conftest). Otherwise the process evidence below
    tests other code than the tree it sits in."""
    import runspector
    mine = (_SRC / "runspector" / "__init__.py").resolve()
    assert Path(runspector.__file__).resolve() == mine
    assert Path(_run(home, "where")) == mine


# ── locking across processes ────────────────────────────────────────────────

def test_process_lock_non_blocking_attempt_fails_at_once_while_another_process_holds_it(home):
    from runspector import write_guard
    w = _Worker(home, "hold_lock")
    assert w.expect("held") is True
    with write_guard.lock_for(home / "t.db", blocking=False) as held:
        assert held is False                     # answered at once, nothing waited
    w.go()
    w.expect("released")
    w.finish()
    with write_guard.lock_for(home / "t.db", blocking=False) as held:
        assert held is True


def test_process_lock_is_released_by_the_kernel_when_its_holder_is_killed(home):
    from runspector import write_guard
    w = _Worker(home, "hold_lock")
    assert w.expect("held") is True
    w.proc.kill()                                # SIGKILL while holding it
    assert w.proc.wait(timeout=T) == -9
    w.err.close()
    with write_guard.lock_for(home / "t.db", blocking=False) as held:
        assert held is True                      # no stale lock after a crash


def _crashed_undo_on_disk(home):
    """P placed W on D as S; its undo's cancellation is CONFIRMED in the
    ledger and the process is killed before anything else followed."""
    _run(home, "setup_placed")
    _run(home, "undo_die_after_cancel", rc=137)
    ctx = _ctx_of(home)
    v = _run(home, "observe")
    assert v["on_day"] == [] and v["p"]["unschedule"] == [["undo", "confirmed"]], v
    assert v["assoc"][str(ctx["wid"])] == ctx["sid"]          # the record lags
    assert v["p"]["claims"].get("-1000") == "done" and v["p"]["items"][0]["schedule_id"] == ctx["sid"]
    return ctx


def _oracle_on_disk(home, ctx):
    """In fresh processes: the newer association and claim stand, repeated
    reads keep them, a further apply schedules nothing."""
    r = _run(home, "act", "read", "p")
    assert [x["schedule_ids"] for x in r["answer"]] == [[ctx["sid"]]] * 3, r
    assert r["after"]["assoc"][str(ctx["wid"])] == ctx["sid"]
    assert r["after"]["p"]["claims"].get("-1000") == "done"
    again = _run(home, "act", "apply", "p")
    assert again["after"]["calls"].get("schedule", 0) == 0, again
    assert again["after"]["calls"].get("upload", 0) == 0
    assert again["after"]["on_day"] == [ctx["wid"]]
    assert again["after"]["p"]["schedule"] == [["apply", "confirmed"], ["apply", "confirmed"]]


def test_process_lock_a_reader_process_skips_replay_while_a_writer_process_holds_the_lock(home):
    """Cross-process (ii): the reader has its candidates; the writer process
    holds the lock (paused inside `authorize`); the reader's non-blocking
    attempt fails at once and it replays nothing. Its later plain database
    reads then wait for the lock (`Store._conn`) - a legitimate block: the
    writer needs nothing the reader holds, so it finishes and the reader then
    completes. Not a lock-order deadlock."""
    ctx = _crashed_undo_on_disk(home)
    _ctx_write(home, next_sid=ctx["sid"])
    r = _Worker(home, "read_paused")
    assert r.expect("checked") == [["undo", 0, ctx["sid"], ctx["wid"]]]
    w = _Worker(home, "authorize_paused_then_apply")
    w.expect("inside")
    r.go()
    assert r.expect("tried") is False
    w.go()
    res = w.expect("result")
    assert res["schedule_ids"] == [ctx["sid"]] and res["calls"].get("schedule") == 1, res
    w.finish()
    got = r.expect("result")
    r.finish()
    assert got["decided"] == [[["undo", 0, ctx["sid"], ctx["wid"]]]], got   # never re-planned
    assert got["schedule_ids"] == [ctx["sid"]]                            # replayed nothing
    _oracle_on_disk(home, ctx)


def test_process_lock_a_reader_process_paused_before_the_lock_rereads_and_does_not_replay(home):
    """Cross-process (iii), the R4-03 interleaving: the reader decided to
    replay on its snapshot; ANOTHER process recovers and schedules W again
    (Garmin hands back the same id S, a newer confirmed scheduling). The
    reader then takes the lock, reads the ledger again and replays nothing."""
    ctx = _crashed_undo_on_disk(home)
    _ctx_write(home, next_sid=ctx["sid"])
    r = _Worker(home, "read_paused")
    assert r.expect("checked") == [["undo", 0, ctx["sid"], ctx["wid"]]]
    out = _run(home, "act", "apply", "p")
    assert out["answer"]["status"] == "applied" and out["after"]["calls"]["schedule"] == 1, out
    assert out["after"]["assoc"][str(ctx["wid"])] == ctx["sid"]
    r.go()
    assert r.expect("tried") is True
    got = r.expect("result")
    r.finish()
    assert got["decided"] == [[["undo", 0, ctx["sid"], ctx["wid"]]], []], got
    _oracle_on_disk(home, ctx)


def _ctx_write(home, **update):
    f = home / "ctx.json"
    data = json.loads(f.read_text())
    data.update(update)
    f.write_text(json.dumps(data))


# ── hard kill, then a fresh process ─────────────────────────────────────────

def test_hardkill_after_a_confirmed_undo_cancellation_recovers_once_and_idempotently(home):
    """Killed after durable confirmation, before the local record, the claim
    and the proposal file. A fresh process recovers it from the ledger; the
    recovery repeats as a no-op; the next apply schedules exactly once and
    its newer association survives every later read."""
    ctx = _crashed_undo_on_disk(home)
    r = _run(home, "act", "read", "p")
    assert [x["schedule_ids"] for x in r["answer"]] == [[None]] * 3, r
    assert str(ctx["wid"]) not in r["after"]["assoc"] or r["after"]["assoc"][str(ctx["wid"])] is None
    assert "-1000" not in r["after"]["p"]["claims"] and r["after"]["calls"] == {}
    _ctx_write(home, next_sid=ctx["sid"])
    out = _run(home, "act", "apply", "p")
    assert out["after"]["calls"].get("schedule") == 1 and out["after"]["on_day"] == [ctx["wid"]], out
    _oracle_on_disk(home, ctx)


def test_hardkill_after_a_confirmed_swap_removal_lets_a_fresh_apply_finish_once(home):
    """Killed after the swap's cancellation was CONFIRMED in the ledger and
    before the proposal file said so. The fresh process establishes the
    removal from the ledger (R4-01 positive evidence) and places the
    replacement exactly once; nothing is cancelled twice."""
    _run(home, "setup_swap")
    _run(home, "apply_swap_die_after_removal", rc=137)
    ctx = _ctx_of(home)
    v = _run(home, "observe")
    assert v["on_day"] == [] and v["p"]["unschedule"] == [["apply", "confirmed"]], v
    assert v["p"]["removed"] != [True] and v["p"]["status"] != "applied"    # the file lags
    assert v["calls"] == {"cancel": 1}
    r = _run(home, "act", "read", "p")
    assert [x["removed"] for x in r["answer"]] == [[True]] * 3, r
    out = _run(home, "act", "apply", "p")
    calls = out["after"]["calls"]
    assert out["answer"]["status"] == "applied" and not out["answer"]["error"], out
    assert calls.get("cancel", 0) == 0 and calls.get("upload") == 1 and calls.get("schedule") == 1
    new = out["after"]["p"]["items"][0]["workout_id"]
    assert out["after"]["on_day"] == [new] and new != ctx["w1"]
    again = _run(home, "act", "apply", "p")
    assert again["after"]["calls"] == {} and again["after"]["on_day"] == [new], again


@pytest.mark.parametrize("fault", ["filed", "receipt"])
def test_hardkill_of_a_foreign_placement_holds_the_undo_in_a_fresh_process(home, fault):
    """R4-02 after a hard kill: A confirmed X off D; B's scheduling on D was
    filed by Garmin and the process died - 'filed': before the answer
    (event unknown, claim sending); 'receipt': after the confirmed receipt,
    before the claim and the record. A fresh process's undo of A puts
    nothing back beside B; A stays applied; B's own retry places nothing
    twice."""
    _run(home, "setup_remove_then_add")
    _run(home, "apply_b_die", fault, rc=137)
    ctx = _ctx_of(home)
    v = _run(home, "observe")
    wb = v["b"]["items"][0]["workout_id"]
    assert v["on_day"] == [wb], v
    assert v["b"]["schedule"] == [["apply", "unknown" if fault == "filed" else "confirmed"]]
    assert v["b"]["claims"]["-1000"] == "sending"
    out = _run(home, "act", "undo", "a")
    ans, after = out["answer"], out["after"]
    assert after["calls"].get("restore", 0) == 0 and after["calls"].get("cancel", 0) == 0, out
    assert after["on_day"] == [wb] and after["a"]["status"] == "applied"
    assert after["a"]["unschedule"] == [["apply", "confirmed"]]
    assert ans["status"] != "undone" and ans["error"], ans
    assert ctx["b"] in ans["error"] and "Nothing on your calendar changed" in ans["error"]
    assert ("outcome unknown" if fault == "filed" else "(placed)") in ans["error"], ans["error"]
    retry = _run(home, "act", "apply", "b")
    assert retry["after"]["calls"].get("schedule", 0) == 0, retry
    assert retry["after"]["on_day"] == [wb]


def test_hardkill_of_an_unknown_placement_on_another_day_does_not_hold_the_undo(home):
    """The control: the same hard kill, B on D+1 - not relevant to D. A's
    undo puts X back on D."""
    _run(home, "setup_remove_then_add", "1")
    _run(home, "apply_b_die", "filed", rc=137)
    ctx = _ctx_of(home)
    v = _run(home, "observe")
    assert v["on_day"] == [] and v["b"]["schedule"] == [["apply", "unknown"]], v
    out = _run(home, "act", "undo", "a")
    assert out["answer"]["status"] == "undone" and not out["answer"]["error"], out
    assert out["after"]["calls"].get("restore") == 1 and out["after"]["on_day"] == [ctx["w1"]]
