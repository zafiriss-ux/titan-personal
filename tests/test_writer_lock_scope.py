"""Which writes wait for the database writer lock, and which do not (R1-01A).

The hardening patch put `paths.write_json_atomic` - every job, card, card
evidence and account-settings file - under the writer `flock` of the default
database. An apply holds that lock across its provider calls, so the web
server's job and card writes waited behind it. A second thread of the same
process also opens its own lock descriptor, and `flock` serialises descriptors,
not processes: `test_two_threads_of_one_process_do_not_share_a_temp_file`
deadlocked until its 10 s guard gave up.

The contract now: authority files (proposals, the athlete profile) are written
under the lock; files the authority never reads are not.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

import pytest

from runspector import paths, write_guard
from runspector.web import jobs

HELD = 0.6        # how long a "provider call" holds the lock in these tests


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    anchors = tmp_path / "anchors"
    home.mkdir(mode=0o700)
    anchors.mkdir(mode=0o700)
    monkeypatch.setenv("RUNSPECTOR_HOME", str(home))
    monkeypatch.setenv("RUNSPECTOR_RECOVERY_ANCHOR_DIR", str(anchors))
    return home


def _hold_lock(db, started: threading.Event, release: threading.Event):
    with write_guard.lock_for(db):
        started.set()
        release.wait(10)


def _timed(fn) -> float:
    t = time.monotonic()
    fn()
    return time.monotonic() - t


def test_a_job_file_is_written_while_another_thread_holds_the_writer_lock(home):
    started, release = threading.Event(), threading.Event()
    holder = threading.Thread(target=_hold_lock, args=(paths.db_path(), started, release))
    holder.start()
    try:
        assert started.wait(5)
        took = _timed(lambda: jobs.write_job({"id": "j-lock", "status": "running"}))
        assert took < HELD, f"a job write waited {took:.2f}s for the writer lock"
        assert jobs.read_job("j-lock")["status"] == "running"
    finally:
        release.set()
        holder.join(5)


def test_a_card_and_its_evidence_are_written_while_the_lock_is_held(home):
    started, release = threading.Event(), threading.Event()
    holder = threading.Thread(target=_hold_lock, args=(paths.db_path(), started, release))
    holder.start()
    try:
        assert started.wait(5)
        took = _timed(lambda: (paths.write_json_atomic(jobs.card_path("j-card-lock"), {"id": "x"}),
                               paths.write_json_atomic(jobs.evidence_path("j-card-lock"), {"x": 1})))
        assert took < HELD, f"a card write waited {took:.2f}s for the writer lock"
    finally:
        release.set()
        holder.join(5)


def test_a_proposal_file_still_waits_for_the_writer_lock(home):
    """The narrowing must not open the authority files: a proposal written by
    another thread lands only after the holder lets go."""
    started, release = threading.Event(), threading.Event()
    holder = threading.Thread(target=_hold_lock, args=(paths.db_path(), started, release))
    holder.start()
    assert started.wait(5)
    target = paths.proposals_dir() / "p-20260101-000000-lock.json"
    done = threading.Event()

    def write():
        paths.write_authority_json(target, {"id": "p-20260101-000000-lock"})
        done.set()

    writer = threading.Thread(target=write)
    writer.start()
    try:
        assert not done.wait(HELD), "a proposal was written while the writer lock was held"
        assert not target.exists()
    finally:
        release.set()
        holder.join(5)
    assert done.wait(5)
    writer.join(5)
    assert json.loads(target.read_text(encoding="utf-8"))["id"] == "p-20260101-000000-lock"


def test_the_profile_waits_for_the_writer_lock(home):
    """The profile is part of the evidence fingerprint an approval is bound to."""
    from runspector import profile

    started, release = threading.Event(), threading.Event()
    holder = threading.Thread(target=_hold_lock, args=(paths.db_path(), started, release))
    holder.start()
    assert started.wait(5)
    done = threading.Event()
    writer = threading.Thread(target=lambda: (profile.write({"note": "x"}), done.set()))
    writer.start()
    try:
        assert not done.wait(HELD), "the profile changed while the writer lock was held"
    finally:
        release.set()
        holder.join(5)
    assert done.wait(5)
    writer.join(5)


def test_an_authority_write_inside_the_lock_does_not_deadlock(home):
    """Re-entrant within one thread: an apply writes its proposal while it
    holds the lock."""
    target = paths.proposals_dir() / "p-20260101-000000-reen.json"
    result: list[bool] = []

    def run():
        with write_guard.lock_for(paths.db_path()):
            paths.write_authority_json(target, {"id": "p-20260101-000000-reen"})
            result.append(True)

    t = threading.Thread(target=run)
    t.start()
    t.join(5)
    assert result == [True], "the same thread deadlocked on its own writer lock"


def test_a_writer_killed_while_holding_the_lock_does_not_block_the_next(home, tmp_path):
    """Crash recovery: the lock is an flock, released by the kernel when the
    holder dies - no stale lock file blocks the restarted app."""
    db = paths.db_path()
    db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    ready = tmp_path / "ready"
    code = (
        "import sys, time, pathlib\n"
        "from runspector import write_guard\n"
        "with write_guard.lock_for(sys.argv[1]):\n"
        "    pathlib.Path(sys.argv[2]).write_text('held')\n"
        "    time.sleep(60)\n"
    )
    env = {k: v for k, v in os.environ.items()}
    env["PYTHONPATH"] = os.pathsep.join([str(paths.__file__).rsplit("runspector", 1)[0].rstrip("/"),
                                         env.get("PYTHONPATH", "")])
    proc = subprocess.Popen([sys.executable, "-c", code, str(db), str(ready)], env=env)
    try:
        deadline = time.monotonic() + 15
        while not ready.exists():
            assert time.monotonic() < deadline, "the holder never took the lock"
            assert proc.poll() is None, "the holder exited early"
            time.sleep(0.05)
        target = paths.proposals_dir() / "p-20260101-000000-kill.json"
        done = threading.Event()
        writer = threading.Thread(target=lambda: (paths.write_authority_json(target, {"id": 1}),
                                                  done.set()))
        writer.start()
        assert not done.wait(HELD), "the lock did not hold across processes"
        proc.kill()
        proc.wait(5)
        assert done.wait(5), "the lock stayed held after its holder was killed"
        writer.join(5)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(5)
