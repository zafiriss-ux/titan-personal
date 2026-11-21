"""R1-01A, final independent audit of ce7c840 (2026-11-20): AF-01 .. AF-07.
The auditor's probes kept as tests that require the SAFE and HONEST
behaviour, plus the controls that pin what must not change.

- AF-01: a crash between the undo's record write and its claim release (or
  inside the read-side replay between its two writes) leaves a 'done' claim
  for a session that is off Garmin. The next locked recovery releases that
  provably orphaned claim (same compare-and-delete), never a newer one, never
  on a stale decision. (Real SIGKILL: `test_r4_af_sigkill.py`.)
- AF-02: a replacement is taken off only WHOLE. A target that is not as
  approved refuses its whole group before anything is cancelled; a target
  that changes after that check is disclosed on the card, with an undo.
- AF-03: a change that wrote nothing and asked nothing for an entry (its
  target was gone at the first look, or AF-02 withheld it) holds no OTHER
  change's day. A removal that was refused, failed or found changed still
  does (N-3).
- AF-04: a declined conditional put-back is recorded as `nothing_sent`; it
  holds no other change's day and is no placement for another undo. A
  scheduling failure known only by a class-name hint stays an open question
  (documented limitation). The hold text no longer says "has not come off".
- AF-05: the read-side replay does not run while the writer is locked for
  operator recovery.
- AF-06: the replay's compare-and-delete keeps a newer operation's claim
  (kills mutant RP-cad).

Garmin is always a FakeGarmin-derived double; no network, no sleeps.
"""
from __future__ import annotations

import json
import threading
from datetime import timedelta
from pathlib import Path

import pytest

from conftest import owner_apply, owner_undo, seed_current_evidence
from reproduce_dependencies import _sync_mirror
from reproduce_replay_race import _assoc, _crashed_undo
from runspector import garmin, plan, write_guard
from runspector.web import server
from test_cancellation_contract import _calls, _Cancel, _claims, _Crash, _events, _on_day, _place

T = 20  # seconds per wait; a timeout is a failure


def _remove(store, today, sid):
    return plan.propose_change(store, [{"schedule_id": sid, "action": "remove"}], today=today)


def _add(store, today, day, minutes=30):
    return plan.propose(store, "easy", duration_min=minutes, day=day, today=today)


# ── AF-01: an orphaned 'done' claim is recovered under the lock ──────────────

def _undo_crash_before_release(store, today, fake, monkeypatch):
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    wid, sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    real = store.release_schedule_claim

    def die(*a, **k):
        raise _Crash()
    monkeypatch.setattr(store, "release_schedule_claim", die)
    with pytest.raises(_Crash):
        owner_undo(store, fake, p["id"], today=today)
    monkeypatch.setattr(store, "release_schedule_claim", real)
    assert _on_day(fake, day) == [] and _assoc(store, wid) is None
    assert _claims(store, p["id"])[plan.SCHEDULE_CLAIM_BASE] == "done"
    return p["id"], day, wid, sid


def test_af01_exception_between_record_and_claim_release_in_undo_recovers_once(
        store, today, monkeypatch):
    """The auditor's af03 (injected BaseException at the K4 point)."""
    fake = _Cancel()
    pid, day, wid, sid = _undo_crash_before_release(store, today, fake, monkeypatch)
    for _ in range(3):
        r = plan.read(pid, store)
    assert plan.SCHEDULE_CLAIM_BASE not in _claims(store, pid)
    assert r["items"][0]["schedule_id"] is None and plan.pending_of(r) == 1
    fake.data["calls"] = {}
    again = owner_apply(store, fake, pid, today=today)
    assert not any("another apply is scheduling it" in w for w in again.get("warnings") or []), again
    assert _calls(fake, "schedule") == 1 and _calls(fake, "upload") == 0 and _on_day(fake, day) == [wid]
    fake.data["calls"] = {}
    third = owner_apply(store, fake, pid, today=today)
    assert _calls(fake, "schedule") == 0 and _on_day(fake, day) == [wid], third


def test_af01_orphan_rule_reads_the_store_and_accepts_only_a_done_claim_for_the_workout(
        store, today):
    fake = _Cancel()
    seed_current_evidence(store, today)
    day = today + timedelta(days=2)
    p = plan.propose(store, "easy", duration_min=40, day=day, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    wid, sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    assert store.schedule_claim_holder(p["id"], 0) == ("done", wid)
    # The record still names the calendar id: not orphaned.
    assert plan._orphaned_schedule_claim(store, p["id"], 0, wid) is False
    store.set_workout_schedule(wid, None, None, only_if=sid)
    assert plan._orphaned_schedule_claim(store, p["id"], 0, wid) is True
    assert plan._orphaned_schedule_claim(store, p["id"], 0, wid + 1) is False      # another workout
    # Another workout of this app, also without a calendar id: the claim is
    # 'done' for `wid`, not for it (contract level: the API never pairs them).
    store.record_workout(wid + 7, name="other", kind="easy", spec_json="{}")
    assert plan._orphaned_schedule_claim(store, p["id"], 0, wid + 7) is False
    for state in ("sending", "unknown", "in_flight"):
        with store._conn() as c:
            c.execute("UPDATE proposal_items SET state=? WHERE proposal_id=? AND item_index=?",
                      (state, p["id"], plan.SCHEDULE_CLAIM_BASE))
        assert plan._orphaned_schedule_claim(store, p["id"], 0, wid) is False, state
    store.release_schedule_claim(p["id"], 0)
    assert store.schedule_claim_holder(p["id"], 0) is None
    assert plan._orphaned_schedule_claim(store, p["id"], 0, wid) is False


def test_af01_a_stale_reader_never_releases_a_newer_done_claim_of_the_same_workout(
        store, today, monkeypatch):
    """Invariants D and F for the orphan path: a reader decides (outside the
    lock) that the claim is orphaned and pauses; an apply recovers it itself,
    schedules the session again (a NEW 'done' claim for the SAME workout,
    a later `schedule` event). The reader's in-lock decision must see that
    and release nothing - the compare-and-delete alone would not stop it."""
    fake = _Cancel()
    pid, day, wid, sid = _undo_crash_before_release(store, today, fake, monkeypatch)
    paused, resume = threading.Event(), threading.Event()
    real_plan = plan._replay_plan
    decided = []

    def hooked(st, p):
        steps = real_plan(st, p)
        if threading.current_thread().name == "af01-reader":
            decided.append(steps)
            if len(decided) == 1:
                paused.set()
                assert resume.wait(T)
        return steps
    monkeypatch.setattr(plan, "_replay_plan", hooked)
    errors = []

    def reader():
        try:
            plan.read(pid, store)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
    t = threading.Thread(target=reader, name="af01-reader", daemon=True)
    t.start()
    assert paused.wait(T)
    assert decided[0] == [("undo", 0, sid, wid)]                 # the stale decision
    fake.data["next_schedule_ids"] = [700_001]
    out = owner_apply(store, fake, pid, today=today)
    assert out["items"][0]["schedule_id"] == 700_001 and _on_day(fake, day) == [wid], out
    resume.set()
    t.join(T)
    assert not t.is_alive() and not errors, errors
    assert decided[1] == []                                      # re-decided under the lock
    assert _claims(store, pid)[plan.SCHEDULE_CLAIM_BASE] == "done"
    assert _assoc(store, wid) == 700_001
    fake.data["calls"] = {}
    again = owner_apply(store, fake, pid, today=today)
    assert _calls(fake, "schedule") == 0 and _on_day(fake, day) == [wid], again


# ── AF-06: the replay's compare-and-delete (kills RP-cad) ───────────────────

def test_af06_stale_replay_never_releases_a_newer_eventless_claim(store, today, monkeypatch):
    """The auditor's af11. A stale reader decides before the lock; a newer
    apply recovers, claims the scheduling ('sending') and dies before its
    `schedule` event exists. The reader's in-lock re-plan still has the step
    (no later event); only the compare-and-delete keeps the newer claim."""
    fake = _Cancel()
    pid, day, wid, sid = _crashed_undo(store, today, fake, monkeypatch)
    paused, resume = threading.Event(), threading.Event()
    real_plan = plan._replay_plan
    calls = []

    def hooked(st, p):
        steps = real_plan(st, p)
        if threading.current_thread().name == "af06-reader":
            calls.append(steps)
            if len(calls) == 1:
                paused.set()
                assert resume.wait(T)
        return steps
    monkeypatch.setattr(plan, "_replay_plan", hooked)
    errors = []

    def reader():
        try:
            plan.read(pid, store)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
    t = threading.Thread(target=reader, name="af06-reader", daemon=True)
    t.start()
    assert paused.wait(T)

    def die(*a, **k):
        raise _Crash()
    monkeypatch.setattr(garmin, "schedule", die)
    with pytest.raises(_Crash):
        owner_apply(store, fake, pid, today=today)
    claim_before = _claims(store, pid).get(plan.SCHEDULE_CLAIM_BASE)
    resume.set()
    t.join(T)
    assert not t.is_alive() and not errors, errors
    assert claim_before == "sending", claim_before
    assert len(calls) == 2 and calls[1], calls
    assert _claims(store, pid).get(plan.SCHEDULE_CLAIM_BASE) == "sending"


# ── AF-02: a replacement is taken off only whole ─────────────────────────────

def _two_entry_swap(store, today, fake):
    day, w1, sid1 = _place(store, today, fake, 2)
    day2, w2, sid2 = _place(store, today, fake, 3)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1, sid2])
    return day, w1, sid1, day2, w2, sid2, swap


@pytest.mark.parametrize("changed", ["first", "second"])
def test_af02_swap_with_one_changed_target_takes_nothing_off(store, today, changed):
    """The auditor's af01 (and its mirror image): either target changed in
    Connect and seen by the app. Nothing of the approved replacement is
    taken off; its session is refused for good; the card offers no undo."""
    fake = _Cancel()
    day, w1, sid1, day2, w2, sid2, swap = _two_entry_swap(store, today, fake)
    bad = sid1 if changed == "first" else sid2
    fake.data["schedule"][bad]["workoutId"] = 777_001
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    out = owner_apply(store, fake, swap["id"], today=today)
    after = plan.read(swap["id"], store)
    assert _calls(fake, "cancel") == 0 and _calls(fake, "upload") == 0, out
    assert _on_day(fake, day) == ([777_001] if bad == sid1 else [w1])
    assert _on_day(fake, day2) == ([w2] if bad == sid1 else [777_001])
    assert [r.get("removed") for r in after["replaces"]] == [False, False]
    assert [bool(r.get("withheld")) for r in after["replaces"]] == [bad != sid1, bad == sid1]
    assert plan.refused_items(after) == 1 and plan.pending_of(after) == 0
    assert not plan.can_be_undone(store, after)
    assert out.get("error") and "file a new change" in out["error"], out
    assert any("part of a replacement that can no longer be made as approved" in w
               for w in out.get("warnings") or []), out
    view = server._proposal_view(after, after["id"])
    assert view["taken_off_list"] == [] and view["refused"] == 1
    # A repeat apply writes nothing either.
    fake.data["calls"] = {}
    owner_apply(store, fake, swap["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _calls(fake, "upload") == 0


def test_af02_two_moves_one_changed_target_moves_nothing(store, today):
    """The auditor's af02: move W1 D->D+3 and W2 D+1->D; W1's target changed.
    W2 is not taken off D+1 (it stays where it was), nothing is placed."""
    fake = _Cancel()
    d, w1, sid1 = _place(store, today, fake, 2)
    d1, w2, sid2 = _place(store, today, fake, 3)
    ch = plan.propose_change(store, [
        {"schedule_id": sid1, "action": "move", "day": (d + timedelta(days=3)).isoformat()},
        {"schedule_id": sid2, "action": "move", "day": d.isoformat()}], today=today)
    fake.data["schedule"][sid1]["workoutId"] = 777_003
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    owner_apply(store, fake, ch["id"], today=today)
    after = plan.read(ch["id"], store)
    assert _calls(fake, "cancel") == 0 and _calls(fake, "schedule") == 0
    assert _on_day(fake, d1) == [w2] and _on_day(fake, d) == [777_003]
    assert [r.get("removed") for r in after["replaces"]] == [False, False]
    assert plan.pending_of(after) == 0 and plan.refused_items(after) == 2


def test_af02_independent_removal_in_the_same_change_still_goes(store, today):
    """Grouping is by dependency: a plain removal in the same change that no
    session depends on is its own group and still comes off."""
    fake = _Cancel()
    d, w1, sid1 = _place(store, today, fake, 2)
    d4, w4, sid4 = _place(store, today, fake, 5)
    ch = plan.propose_change(store, [
        {"schedule_id": sid1, "action": "move", "day": (d + timedelta(days=1)).isoformat()},
        {"schedule_id": sid4, "action": "remove"}], today=today)
    fake.data["schedule"][sid1]["workoutId"] = 777_004
    _sync_mirror(store, fake, today)
    owner_apply(store, fake, ch["id"], today=today)
    after = plan.read(ch["id"], store)
    by_sid = {r["schedule_id"]: r.get("removed") for r in after["replaces"]}
    assert by_sid == {sid1: False, sid4: True}
    assert _on_day(fake, d4) == [] and _on_day(fake, d) == [777_004]


def test_af02_target_changed_after_the_check_is_disclosed_with_an_undo(store, today):
    """The race the preflight cannot see: the mirror still shows both
    targets as approved, Garmin's second target changed. The conditional
    cancellation (the last-moment check) refuses it; the first is already
    off. The card names it and offers the undo, which puts it back."""
    fake = _Cancel()
    day, w1, sid1, day2, w2, sid2, swap = _two_entry_swap(store, today, fake)
    fake.data["schedule"][sid2]["workoutId"] = 777_002          # not in the mirror yet
    fake.data["calls"] = {}
    owner_apply(store, fake, swap["id"], today=today)
    after = plan.read(swap["id"], store)
    assert _calls(fake, "cancel") == 1 and _calls(fake, "upload") == 0
    assert _on_day(fake, day) == [] and _on_day(fake, day2) == [777_002]
    assert [r.get("removed") for r in after["replaces"]] == [True, None]
    view = server._proposal_view(after, after["id"])
    taken = [{"title": after["replaces"][0]["title"], "day": day.isoformat()}]
    assert view["taken_off_list"] == taken and view["can_undo"] is True
    assert plan.can_be_undone(store, after)
    # The next apply sees the changed target: the session is refused for
    # good; what came off is still named, and still undoable.
    fake.data["calls"] = {}
    owner_apply(store, fake, swap["id"], today=today)
    after = plan.read(swap["id"], store)
    assert _calls(fake, "cancel") == 0 and _calls(fake, "upload") == 0
    assert [r.get("removed") for r in after["replaces"]] == [True, False]
    assert plan.refused_items(after) == 1 and plan.pending_of(after) == 0
    view = server._proposal_view(after, after["id"])
    assert view["taken_off_list"] == taken and plan.can_be_undone(store, after)
    assert "removed" in plan.describe_result(after).lower() or "taken off" in \
        plan.describe_result(after).lower()
    fake.data["calls"] = {}
    u = owner_undo(store, fake, swap["id"], today=today)
    assert not u.get("error"), u
    assert _calls(fake, "restore") == 1 and _on_day(fake, day) == [w1]
    assert _on_day(fake, day2) == [777_002]
    assert plan.read(swap["id"], store)["status"] == "undone"


def test_af02_an_entry_found_gone_earlier_in_the_same_apply_withholds_its_group(store, today):
    """Apply 1: W1's cancellation is unclear (the provider's calendar read
    timed out before any request), W2's is refused (nothing sent). W1 is
    then deleted in Connect. Apply 2 finds W1 gone (removed=False before
    the group check) - W2, still as approved, is not taken off."""
    fake = _Cancel()
    day, w1, sid1, day2, w2, sid2, swap = _two_entry_swap(store, today, fake)
    fake.data.update(mode="refuse_conn", calendar_timeout_once=True)
    owner_apply(store, fake, swap["id"], today=today)
    fake.data["mode"] = None
    r = plan.read(swap["id"], store)["replaces"]
    assert [x.get("removed") for x in r] == [None, None] and r[0].get("unclear") is True, r
    fake.data["schedule"].pop(sid1)                      # gone in Connect
    fake.data["calls"] = {}
    out = owner_apply(store, fake, swap["id"], today=today)
    after = plan.read(swap["id"], store)
    assert _calls(fake, "cancel") == 0 and _calls(fake, "upload") == 0, out
    assert _on_day(fake, day2) == [w2]
    assert [x.get("removed") for x in after["replaces"]] == [False, False]
    assert after["replaces"][1].get("withheld") is True


def test_af02_a_withheld_entry_that_was_refused_before_still_holds_its_day(store, today):
    """Control (N-3): W2's cancellation was attempted and refused in an
    earlier apply; a later apply withholds it (W1's target changed). It was
    attempted, so it holds another change's session on its day.

    R1-01A R4-AH-03: W2 is listed FIRST, so it is the entry tried and
    refused. Listed second (as before), it is no longer sent at all once W1
    was refused in the same apply (AH-03) - the premise "attempted" needs it
    first. The assertions are unchanged."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    day2, w2, sid2 = _place(store, today, fake, 3)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today,
                        replaces=[sid2, sid1])                      # R1-01A R4-AH-03
    assert [r["schedule_id"] for r in swap["replaces"]] == [sid2, sid1]
    fake.data["mode"] = "refuse_conn"
    owner_apply(store, fake, swap["id"], today=today)
    fake.data["mode"] = None
    fake.data["schedule"][sid1]["workoutId"] = 777_001
    _sync_mirror(store, fake, today)
    owner_apply(store, fake, swap["id"], today=today)
    r = plan.read(swap["id"], store)["replaces"]
    assert r[0].get("withheld") is True and _on_day(fake, day2) == [w2]    # R1-01A R4-AH-03
    b = _add(store, today, day2)
    fake.data["calls"] = {}
    ob = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "schedule") == 0 and _calls(fake, "upload") == 0 and ob.get("error"), ob


def test_af02_a_withheld_entry_holds_no_other_change(store, today):
    """W2, withheld (never sent), stays on its day; another change's
    session on that day is not held by it (F-2: never attempted)."""
    fake = _Cancel()
    day, w1, sid1, day2, w2, sid2, swap = _two_entry_swap(store, today, fake)
    fake.data["schedule"][sid1]["workoutId"] = 777_001
    _sync_mirror(store, fake, today)
    owner_apply(store, fake, swap["id"], today=today)
    b = _add(store, today, day2)
    fake.data["calls"] = {}
    ob = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "schedule") == 1 and not ob.get("error"), ob
    assert sorted(_on_day(fake, day2)) == sorted([w2, ob["items"][0]["workout_id"]])


# ── AF-03: which NOT_REMOVED change holds another change's day ───────────────

def test_af03_a_removal_whose_target_was_already_gone_holds_no_other_change(store, today):
    """The auditor's af08: A and A2 both remove W1; A takes it off; A2 finds
    it gone (NOT_REMOVED, nothing sent, nothing to undo). An independent
    session B on that day goes on (as on be07cfd)."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a, a2 = _remove(store, today, sid1), _remove(store, today, sid1)
    owner_apply(store, fake, a["id"], today=today)
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    owner_apply(store, fake, a2["id"], today=today)
    r2 = plan.read(a2["id"], store)
    assert _calls(fake, "cancel") == 0
    assert r2["replaces"][0]["removed"] is False and r2["replaces"][0]["target_gone"] is True
    assert not plan.can_be_undone(store, r2)
    b = _add(store, today, day)
    fake.data["calls"] = {}
    ob = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "schedule") == 1 and not ob.get("error"), ob
    assert _on_day(fake, day) == [ob["items"][0]["workout_id"]]


def test_af03_a_changed_target_still_holds_another_changes_day(store, today):
    """Control (R4-01 risk, N-3): A2's target is still on the calendar under
    the approved id, holding another workout. B on that day stays refused."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a2 = _remove(store, today, sid1)
    fake.data["schedule"][sid1]["workoutId"] = 777_005
    _sync_mirror(store, fake, today)
    owner_apply(store, fake, a2["id"], today=today)
    r2 = plan.read(a2["id"], store)
    assert r2["replaces"][0]["removed"] is False and not r2["replaces"][0].get("target_gone")
    b = _add(store, today, day)
    fake.data["calls"] = {}
    ob = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "schedule") == 0 and _calls(fake, "upload") == 0 and ob.get("error"), ob
    assert [h["state"] for h in plan.read(b["id"], store)["items"][0]["held_by"]] == [plan.NOT_REMOVED]


def test_af03_a_refused_removal_later_found_gone_still_holds_its_day(store, today):
    """Control (N-3): A2's cancellation was attempted and refused (nothing
    sent: a refused connection); the entry then went by another change.
    A2's later look finds it gone - but its removal WAS attempted, so it
    holds its day until the day has passed."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a2, a = _remove(store, today, sid1), _remove(store, today, sid1)
    fake.data["mode"] = "refuse_conn"
    owner_apply(store, fake, a2["id"], today=today)
    fake.data["mode"] = None
    assert plan.read(a2["id"], store)["replaces"][0]["removed"] is None
    owner_apply(store, fake, a["id"], today=today)
    _sync_mirror(store, fake, today)
    owner_apply(store, fake, a2["id"], today=today)
    r2 = plan.read(a2["id"], store)
    assert r2["replaces"][0]["removed"] is False and not r2["replaces"][0].get("target_gone")
    b = _add(store, today, day)
    fake.data["calls"] = {}
    ob = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "schedule") == 0 and _calls(fake, "upload") == 0 and ob.get("error"), ob


def test_af03_own_session_is_still_refused_when_its_target_was_gone(store, today):
    """R4-01 unchanged for the change's OWN session: a swap whose target is
    gone is refused (never turned into an addition)."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    a = _remove(store, today, sid1)
    owner_apply(store, fake, a["id"], today=today)
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    out = owner_apply(store, fake, swap["id"], today=today)
    after = plan.read(swap["id"], store)
    assert after["replaces"][0]["target_gone"] is True
    assert _calls(fake, "upload") == 0 and _calls(fake, "schedule") == 0, out
    assert plan.refused_items(after) == 1


# ── AF-04: provably-nothing scheduling ───────────────────────────────────────

def _declined_put_back(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    owner_apply(store, fake, a["id"], today=today)
    fake.conditional_schedule_workout = lambda *x, **k: False
    owner_undo(store, fake, a["id"], today=today)
    del fake.conditional_schedule_workout
    assert _on_day(fake, day) == []
    return fake, day, w1, a


def test_af04_a_declined_put_back_is_recorded_as_nothing_sent(store, today):
    fake, day, w1, a = _declined_put_back(store, today)
    ev = [e for e in _events(store, a["id"], "schedule") if e["action"] == "undo"]
    assert [e["outcome"] for e in ev] == ["unknown"]
    assert ev[0]["evidence"]["failure"] == {"class": "Denied", "nothing_sent": True}


def test_af04_a_declined_put_back_holds_no_other_changes_day(store, today):
    """The auditor's af09: B on D goes on; A's undo is then refused beside B."""
    fake, day, w1, a = _declined_put_back(store, today)
    b = _add(store, today, day)
    fake.data["calls"] = {}
    ob = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "schedule") == 1 and not ob.get("error"), ob
    fake.data["calls"] = {}
    u2 = owner_undo(store, fake, a["id"], today=today)
    assert u2.get("error") and _calls(fake, "restore") == 0, u2
    assert _on_day(fake, day) == [ob["items"][0]["workout_id"]]
    assert plan.read(a["id"], store)["status"] != "undone"


def test_af04_a_declined_foreign_put_back_is_no_placement_for_another_undo(store, today):
    """C took W2 off D and C's put-back was declined (nothing scheduled);
    A's later-recorded removal of W1 on D can still be undone."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    _d, w2, sid2 = _place(store, today, fake, 2, minutes=35)
    a, c = _remove(store, today, sid1), _remove(store, today, sid2)
    owner_apply(store, fake, a["id"], today=today)
    owner_apply(store, fake, c["id"], today=today)
    fake.conditional_schedule_workout = lambda *x, **k: False
    owner_undo(store, fake, c["id"], today=today)
    del fake.conditional_schedule_workout
    assert _on_day(fake, day) == []
    fake.data["calls"] = {}
    u = owner_undo(store, fake, a["id"], today=today)
    assert not u.get("error") and _calls(fake, "restore") == 1 and _on_day(fake, day) == [w1], u


def test_af04_a_refused_connection_scheduling_stays_an_open_question(store, today):
    """Documented limitation (fail closed): a refused connection is known as
    "nothing sent" only by a class-name hint, which has no contract basis.
    The event is recorded with `nothing_sent: False` and still holds A's
    undo (the auditor's af04 asked for the opposite)."""
    class Refuse(_Cancel):
        def schedule_workout(self, workout_id, date_str):
            if self.data.get("refuse_schedule"):
                raise ConnectionRefusedError("refused")
            return super().schedule_workout(workout_id, date_str)
    fake = Refuse()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    b = _add(store, today, day)
    owner_apply(store, fake, a["id"], today=today)
    fake.data["refuse_schedule"] = True
    owner_apply(store, fake, b["id"], today=today)
    fake.data["refuse_schedule"] = False
    ev = _events(store, b["id"], "schedule")
    assert [e["outcome"] for e in ev] == ["unknown"]
    assert ev[0]["evidence"]["failure"] == {"class": "ConnectionRefusedError", "nothing_sent": False}
    fake.data["calls"] = {}
    u = owner_undo(store, fake, a["id"], today=today)
    assert u.get("error") and _calls(fake, "restore") == 0 and _on_day(fake, day) == [], u


def test_af04_the_hold_text_never_says_has_not_come_off(store, today):
    """A removal attempted and refused (nothing sent) by A holds B's
    session on its day; the warning says what the app knows."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    fake.data["mode"] = "refuse_conn"
    owner_apply(store, fake, a["id"], today=today)
    fake.data["mode"] = None
    b = _add(store, today, day)
    ob = owner_apply(store, fake, b["id"], today=today)
    text = " ".join(ob.get("warnings") or [])
    assert "is not put on Garmin" in text and "only once that is confirmed off" in text, text
    assert "has not come off" not in text and "not confirmed off as far as this app can tell" in text


# ── AF-05: no read-side replay while the writer is locked for recovery ───────

def test_af05_read_does_not_replay_while_the_writer_is_recovery_locked(store, today, monkeypatch):
    """The auditor's af10, and the control: once the anchor agrees again the
    same read replays."""
    fake = _Cancel()
    pid, day, wid, sid = _crashed_undo(store, today, fake, monkeypatch)
    anchor = Path(write_guard._anchor(store.path))
    good = anchor.read_text()
    data = json.loads(good)
    data["effect_highwater"] = 0                     # rolled back / mismatched
    anchor.write_text(json.dumps(data))
    with pytest.raises(write_guard.Denied):
        write_guard.current(store)
    before = (_assoc(store, wid), _claims(store, pid).get(plan.SCHEDULE_CLAIM_BASE))
    assert before == (sid, "done")
    for _ in range(2):
        plan.read(pid, store)
    assert (_assoc(store, wid), _claims(store, pid).get(plan.SCHEDULE_CLAIM_BASE)) == before
    anchor.write_text(good)
    write_guard.current(store)
    plan.read(pid, store)
    assert _assoc(store, wid) is None and plan.SCHEDULE_CLAIM_BASE not in _claims(store, pid)


# ── AF-07: documented limitation, pinned fail closed ─────────────────────────

def test_af07_confirmed_restore_then_crash_never_restores_twice(store, today, monkeypatch):
    """The auditor's af07: the put-back is confirmed in the ledger, the
    process dies before the file follows. Not recovered (documented), but
    never a second put-back, never 'undone', nothing placed beside it."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    owner_apply(store, fake, swap["id"], today=today)

    def die(*a, **k):
        raise _Crash()
    real = plan._untake
    monkeypatch.setattr(plan, "_untake", die)
    with pytest.raises(_Crash):
        owner_undo(store, fake, swap["id"], today=today)
    monkeypatch.setattr(plan, "_untake", real)
    assert _on_day(fake, day) == [w1]
    fake.data["calls"] = {}
    u2 = owner_undo(store, fake, swap["id"], today=today)
    assert u2.get("error") and _calls(fake, "restore") == 0, u2
    assert plan.read(swap["id"], store)["status"] != "undone"
    owner_apply(store, fake, swap["id"], today=today)
    assert _calls(fake, "schedule") == 0 and _calls(fake, "upload") == 0
    assert _on_day(fake, day) == [w1]
