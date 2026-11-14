"""R4-03: ledger replay is decided and done in ONE critical section under the
writer lock. A reader's check outside the lock only finds candidates; inside
the lock the ledger is read again and that decision is acted on. A reader
that does not hold the lock never waits for it (`lock_for(blocking=False)`):
while an apply, an undo or another process holds it, a read replays nothing
and changes nothing. A newer scheduling (confirmed or unknown) is never
cleared by an older confirmed cancellation, and a claim is released only by
compare-and-delete ('done' for that workout).

Threads are coordinated with `threading.Event`s and timeouts only; a timeout
is a failure, never pacing. The reproducer's own test
(`reproduce_replay_race.py`) is imported below so the gate collects it; it
passes with its ORIGINAL hooks (its pause sits in the check outside the lock).
The scenarios here add the lock-aware interleavings:

(i)   the reader holds the lock mid-replay: the writer's apply is legitimately
      blocked (not a lock-order deadlock: the reader waits for nothing) and
      runs after it;
(ii)  the writer holds the lock: the reader's non-blocking attempt fails at
      once and its replay is skipped - no change. Its later plain database
      reads wait behind the lock (`Store._conn` takes it on every access),
      a block, not a deadlock; the writer recovers under its own lock;
(iii) the reader is paused after its check, before the lock; the writer
      completes; the reader takes the lock, re-reads, and does not replay.
"""
from __future__ import annotations

import contextlib
import json
import threading

from conftest import owner_apply
from reproduce_replay_race import _assoc, _crashed_undo
from reproduce_replay_race import (
    test_reconciled_read_cannot_clear_a_newer_schedule_and_release_its_claim as _repro,
)
from runspector import paths, plan, write_guard
from test_cancellation_contract import _calls, _Cancel, _claims, _events, _on_day

#: The reproduction, collected under its R4 name (its own file is not test_*.py).
test_repro_reconciled_read_cannot_clear_a_newer_schedule_and_release_its_claim = _repro

T = 10
CLAIM = plan.SCHEDULE_CLAIM_BASE


def _oracle(store, fake, pid, day, wid, sid, today):
    """The newer association and claim stand, repeated reads keep them, and a
    further apply schedules nothing."""
    for _ in range(3):
        p = plan.read(pid, store)
        assert p["items"][0]["schedule_id"] == sid
        assert _assoc(store, wid) == sid and _claims(store, pid)[CLAIM] == "done"
    fake.data["calls"] = {}
    out = owner_apply(store, fake, pid, today=today)
    assert _calls(fake, "schedule") == 0 and _calls(fake, "upload") == 0, out
    assert _on_day(fake, day) == [wid]
    sched = [(e["action"], e["outcome"]) for e in _events(store, pid, "schedule")]
    assert sched == [("apply", "confirmed"), ("apply", "confirmed")], sched


def _thread(target, name, errors):
    def run():
        try:
            target()
        except BaseException as exc:  # noqa: BLE001 - reported by the test
            errors.append(exc)
    t = threading.Thread(target=run, name=name, daemon=True)
    t.start()
    return t


def test_i_reader_inside_the_lock_blocks_the_writer_until_it_is_done(store, today, monkeypatch):
    fake = _Cancel()
    pid, day, wid, sid = _crashed_undo(store, today, fake, monkeypatch)
    fake.data.update(next_schedule_ids=[sid], calls={})
    inside, resume, writer_done = threading.Event(), threading.Event(), threading.Event()
    real_plan = plan._replay_plan
    calls = {"reader": 0}

    def hooked(st, p):
        steps = real_plan(st, p)
        if threading.current_thread().name == "reader":
            calls["reader"] += 1
            if calls["reader"] == 2:            # the decision INSIDE the lock
                inside.set()
                assert resume.wait(T), "reader never resumed"
        return steps
    monkeypatch.setattr(plan, "_replay_plan", hooked)
    errors: list[BaseException] = []
    r = _thread(lambda: plan.read(pid, store), "reader", errors)
    assert inside.wait(T)
    w = _thread(lambda: (owner_apply(store, fake, pid, today=today), writer_done.set()),
                "writer", errors)
    # The writer cannot complete while the reader holds the lock (a negative
    # check only: correctness rests on the final state, not on this wait).
    assert not writer_done.wait(0.3)
    assert _calls(fake, "schedule") == 0
    resume.set()
    r.join(T)
    w.join(T)
    assert not r.is_alive() and not w.is_alive() and not errors, errors
    assert writer_done.is_set()
    _oracle(store, fake, pid, day, wid, sid, today)


def test_ii_writer_inside_the_lock_makes_the_reader_skip(store, today, monkeypatch):
    """The reader has found its candidates (outside the lock); before it asks
    for the lock, the writer - the owner's approval step of the apply,
    `write_guard.authorize`, which reads the proposal inside the lock - holds
    it, paused before its own replay decision. The reader's non-blocking
    attempt fails: it replays nothing, writes nothing, and returns. (Every
    `Store._conn` takes the writer lock too, so a reader that arrives while
    the writer ALREADY holds it simply waits at its first database read -
    a legitimate block, not a deadlock: the writer waits for nothing the
    reader holds.) `owner_apply` would read the proposal before the lock and
    recover first, so the token is asked for directly with the file's
    authority."""
    fake = _Cancel()
    pid, day, wid, sid = _crashed_undo(store, today, fake, monkeypatch)
    fake.data.update(next_schedule_ids=[sid], calls={})
    reader_checked, reader_go = threading.Event(), threading.Event()
    writer_inside, writer_go = threading.Event(), threading.Event()
    real_plan = plan._replay_plan
    mutations: list[str] = []
    for name in ("set_workout_schedule", "release_schedule_claim"):
        real = getattr(store, name)

        def spy(*a, _real=real, _name=name, **k):
            mutations.append(f"{threading.current_thread().name}:{_name}")
            return _real(*a, **k)
        monkeypatch.setattr(store, name, spy)
    reader_calls = []

    def hooked(st, p):
        me = threading.current_thread().name
        steps = real_plan(st, p) if me != "writer" or writer_inside.is_set() else None
        if me == "reader":
            reader_calls.append(steps)
            if len(reader_calls) == 1:
                reader_checked.set()
                assert reader_go.wait(T)
        elif me == "writer" and not writer_inside.is_set():
            writer_inside.set()                  # holds the lock, nothing decided yet
            assert writer_go.wait(T)
            steps = real_plan(st, p)
        return steps
    monkeypatch.setattr(plan, "_replay_plan", hooked)
    real_lock = write_guard.lock_for
    reader_tried = threading.Event()
    reader_held: list[bool] = []

    @contextlib.contextmanager
    def watched_lock(path, *, blocking=True):
        with real_lock(path, blocking=blocking) as held:
            if not blocking and threading.current_thread().name == "reader":
                reader_held.append(held)
                reader_tried.set()
            yield held
    monkeypatch.setattr(write_guard, "lock_for", watched_lock)
    a = paths.read_json(plan._path(pid))["authority"]
    token: list[str] = []
    seen: list[dict] = []
    errors: list[BaseException] = []
    r = _thread(lambda: seen.append(plan.read(pid, store)), "reader", errors)
    assert reader_checked.wait(T)
    w = _thread(lambda: token.append(write_guard.authorize(
        store, pid, principal="owner", action="apply", revision=a["revision"],
        epoch=a["epoch"], digest=a["digest"])), "writer", errors)
    assert writer_inside.wait(T)
    reader_go.set()
    assert reader_tried.wait(T), "the reader never tried the lock"
    assert reader_held == [False]                # the non-blocking attempt failed at once
    assert reader_calls == [[("undo", 0, sid, wid)]], "the reader never decided under the lock"
    assert not any(m.startswith("reader:") for m in mutations), mutations
    # The reader's later plain database reads wait behind the writer lock
    # (Store._conn): a block, not a deadlock - the writer needs nothing the
    # reader holds, so it finishes and the reader then completes.
    writer_go.set()
    w.join(T)
    assert not w.is_alive() and not errors and token, errors
    r.join(T)
    assert not r.is_alive() and not errors, errors
    assert reader_calls == [[("undo", 0, sid, wid)]] and reader_held == [False]
    assert seen[0]["items"][0]["schedule_id"] == sid           # it replayed nothing
    assert not any(m.startswith("reader:") for m in mutations), mutations
    # The writer's own locked read recovered; the apply then schedules again.
    assert _assoc(store, wid) is None and CLAIM not in _claims(store, pid)
    out = plan.apply(store, fake, pid, authorization=token[0], today=today)
    assert out["items"][0]["schedule_id"] == sid and _calls(fake, "schedule") == 1, out
    _oracle(store, fake, pid, day, wid, sid, today)


def test_iii_reader_paused_before_the_lock_rereads_and_does_not_replay(store, today,
                                                                         monkeypatch):
    fake = _Cancel()
    pid, day, wid, sid = _crashed_undo(store, today, fake, monkeypatch)
    fake.data["next_schedule_ids"] = [sid]
    paused, resume = threading.Event(), threading.Event()
    real_plan = plan._replay_plan
    seen = []

    def hooked(st, p):
        steps = real_plan(st, p)
        if threading.current_thread().name == "reader":
            seen.append(list(steps))
            if len(seen) == 1:
                paused.set()                     # decided outside the lock, not yet locked
                assert resume.wait(T), "reader never resumed"
        return steps
    monkeypatch.setattr(plan, "_replay_plan", hooked)
    errors: list[BaseException] = []
    r = _thread(lambda: plan.read(pid, store), "reader", errors)
    assert paused.wait(T)
    out = owner_apply(store, fake, pid, today=today)          # the newer confirmed scheduling
    assert out["items"][0]["schedule_id"] == sid and _assoc(store, wid) == sid
    resume.set()
    r.join(T)
    assert not r.is_alive() and not errors, errors
    assert seen[0] == [("undo", 0, sid, wid)] and seen[1] == [], seen
    _oracle(store, fake, pid, day, wid, sid, today)


def test_many_readers_paused_before_the_lock_change_nothing(store, today, monkeypatch):
    fake = _Cancel()
    pid, day, wid, sid = _crashed_undo(store, today, fake, monkeypatch)
    fake.data["next_schedule_ids"] = [sid]
    n = 4
    arrived = threading.Barrier(n + 1, timeout=T)
    resume = threading.Event()
    real_plan = plan._replay_plan
    first = set()

    def hooked(st, p):
        steps = real_plan(st, p)
        me = threading.current_thread().name
        if me.startswith("reader") and me not in first:
            first.add(me)
            arrived.wait()
            assert resume.wait(T)
        return steps
    monkeypatch.setattr(plan, "_replay_plan", hooked)
    errors: list[BaseException] = []
    readers = [_thread(lambda: plan.read(pid, store), f"reader-{i}", errors) for i in range(n)]
    arrived.wait()
    owner_apply(store, fake, pid, today=today)
    resume.set()
    for t in readers:
        t.join(T)
    assert not any(t.is_alive() for t in readers) and not errors, errors
    _oracle(store, fake, pid, day, wid, sid, today)


def test_sequential_recovery_is_idempotent(store, today, monkeypatch):
    fake = _Cancel()
    pid, day, wid, sid = _crashed_undo(store, today, fake, monkeypatch)
    for _ in range(3):
        p = plan.read(pid, store)
        assert p["items"][0]["schedule_id"] is None
        assert _assoc(store, wid) is None and CLAIM not in _claims(store, pid)
    assert plan._replay_plan(store, plan.read(pid, store)) == []
    fake.data.update(next_schedule_ids=[sid], calls={})
    owner_apply(store, fake, pid, today=today)
    assert _calls(fake, "schedule") == 1
    _oracle(store, fake, pid, day, wid, sid, today)


def test_an_unknown_later_scheduling_also_blocks_the_replay(store, today, monkeypatch):
    """Invariant B: a scheduling of the workout whose outcome is unknown is
    newer state too - the older cancellation is not replayed over it."""
    fake = _Cancel()
    pid, day, wid, sid = _crashed_undo(store, today, fake, monkeypatch)
    with store._conn() as c:
        row = c.execute("SELECT * FROM writer_events ORDER BY seq DESC LIMIT 1").fetchone()
        c.execute("INSERT INTO writer_events VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (row["seq"] + 1, pid, "apply", row["principal"], row["revision"],
                   row["epoch"], row["digest"], "schedule",
                   json.dumps({"day": day.isoformat(), "workout_id": wid}), "unknown"))
    assert plan._replay_plan(store, plan.read(pid, store)) == []
    assert _assoc(store, wid) == sid and _claims(store, pid)[CLAIM] == "done"


# ── the lock and the claim primitives ───────────────────────────────────────

def test_the_non_blocking_lock_never_waits(store):
    held, release, results = threading.Event(), threading.Event(), []

    def holder():
        with write_guard.lock_for(store.path) as ok:
            results.append(("holder", ok))
            held.set()
            assert release.wait(T)
    t = threading.Thread(target=holder, daemon=True)
    t.start()
    assert held.wait(T)
    with write_guard.lock_for(store.path, blocking=False) as ok:
        results.append(("other", ok))
    release.set()
    t.join(T)
    with (write_guard.lock_for(store.path) as outer,
          write_guard.lock_for(store.path, blocking=False) as inner):     # re-entrant
        results.append(("reentrant", outer, inner))
    assert results == [("holder", True), ("other", False), ("reentrant", True, True)]


def test_the_claim_release_is_a_compare_and_delete(store):
    assert store.claim_proposal_item("p-x", CLAIM)
    assert store.release_schedule_claim("p-x", 0, only_done_for=1) is False   # in flight
    store.record_proposal_item("p-x", CLAIM, 7)
    assert store.release_schedule_claim("p-x", 0, only_done_for=8) is False   # another workout
    assert store.claim_state("p-x", CLAIM) == "done"
    assert store.release_schedule_claim("p-x", 0, only_done_for=7) is True
    assert store.claim_state("p-x", CLAIM) is None
