"""An execution context never inherits the writer lock or an effect approval
(R1-01A, D6).

`write_guard.lock_for` is re-entrant, and `write_guard.controlled` hands the
effect approval to the code it runs. Both used to live only in ContextVars, so
any context COPIED from a holder - a thread started with an inherited context
(`-X thread_inherit_context=1`, or `contextvars.copy_context().run`), an asyncio
task created inside the lock - believed it held the lock, or carried the
approval into a separate logical operation. Ownership is now checked against
the actual holder: process, thread and asyncio task.
"""
from __future__ import annotations

import asyncio
import contextvars
import os
import threading

import pytest

from runspector import paths, write_guard

HELD = 0.5


@pytest.fixture
def db():
    home = paths.home()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    return paths.db_path()


def _enters_while_held(db, start_child) -> bool:
    """True if a child context got the lock while this thread still held it."""
    entered = threading.Event()

    def child():
        with write_guard.lock_for(db):
            entered.set()

    with write_guard.lock_for(db):
        waiter = start_child(child)
        got_in = entered.wait(HELD)
    waiter()
    return got_in


def test_a_thread_running_in_a_copied_context_waits_for_the_lock(db):
    def start(fn):
        ctx = contextvars.copy_context()           # what thread_inherit_context does
        t = threading.Thread(target=ctx.run, args=(fn,))
        t.start()
        return lambda: t.join(5)

    assert not _enters_while_held(db, start), "a copied context skipped the writer lock"


def test_a_plain_thread_waits_for_the_lock(db):
    def start(fn):
        t = threading.Thread(target=fn)
        t.start()
        return lambda: t.join(5)

    assert not _enters_while_held(db, start)


def test_an_asyncio_task_created_inside_the_lock_does_not_share_it(db):
    """Two tasks on ONE thread: the task created while the lock is held copies
    the context, but it is a separate logical operation."""
    order = []

    async def other():
        # Ownership is refused to this task; it must not get in while main holds.
        with pytest.raises(write_guard.Denied, match="another task"):
            with write_guard.lock_for(db):
                order.append("other inside")
        order.append("other refused")

    async def main():
        with write_guard.lock_for(db):
            task = asyncio.get_running_loop().create_task(other())
            await asyncio.sleep(0)
            await task
            order.append("main still inside")

    asyncio.run(main())
    assert order == ["other refused", "main still inside"], order


def test_the_same_thread_still_re_enters(db):
    with write_guard.lock_for(db):
        with write_guard.lock_for(db):
            pass


def test_the_lock_is_free_again_after_an_exception(db):
    with pytest.raises(RuntimeError):
        with write_guard.lock_for(db):
            raise RuntimeError("boom")

    def acquire(done: threading.Event) -> None:
        # Entered AND left: the thread never keeps the lock past its block.
        with write_guard.lock_for(db):
            done.set()

    for attempt in ("after the exception", "after that thread released it"):
        done = threading.Event()
        t = threading.Thread(target=acquire, args=(done,), daemon=True)
        t.start()
        t.join(5)
        assert not t.is_alive(), f"another thread could not take the lock {attempt}"
        assert done.is_set(), f"the lock stayed held {attempt}"


def test_an_effect_approval_does_not_travel_to_a_copied_context():
    """`controlled` sets the approval for the code it runs. A thread started from
    a copy of that context is another operation and must not use it."""
    seen = []
    token = write_guard._permit.set(write_guard._Permit(None, "p-x", "apply", {}, None))
    try:
        ctx = contextvars.copy_context()
    finally:
        write_guard._permit.reset(token)

    def child():
        try:
            write_guard._current_permit()
        except write_guard.Denied as exc:
            seen.append(str(exc))

    t = threading.Thread(target=ctx.run, args=(child,))
    t.start()
    t.join(5)
    assert seen and "another thread or task" in seen[0], seen


def test_an_effect_approval_does_not_cross_a_fork():
    token = write_guard._permit.set(write_guard._Permit(None, "p-x", "apply", {}, None))
    try:
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:                                # child: report and exit at once
            try:
                write_guard._current_permit()
                os.write(w, b"used")
            except write_guard.Denied:
                os.write(w, b"refused")
            os._exit(0)
        os.close(w)
        os.waitpid(pid, 0)
        assert os.read(r, 16) == b"refused"
    finally:
        write_guard._permit.reset(token)
