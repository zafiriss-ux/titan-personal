"""R1-01A, final independent audit of 9cff22b (2026-11-20): AG-01 .. AG-04.
The auditor's probes kept as tests that require the SAFE behaviour, plus
controls. (Real SIGKILL for AG-01: `test_r4_ag_sigkill.py`.)

- AG-01: undo's "a later change moved it on" guard is decided from the
  writer ledger (`plan._moved_on`), not only from the `taken_off_by` file
  mark, which a crash, an I/O error or the placing proposal's own stale
  file can lose. Loss of evidence refuses the put-back.
- AG-02: a calendar entry moved to another day (same calendar id, same
  workout) is a changed target: never cancelled, and the text says so.
- AG-03: a scheduling refused at connect is retried by the apply (class-name
  hint) but stays an unconfirmed event for every undo. Documented asymmetry,
  pinned here; the apply's text no longer contradicts the undo's.
- AG-04: the AF-02 preflight's day and gone checks are pinned.

Garmin is always a FakeGarmin-derived double; no network, no sleeps.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from conftest import owner_apply, owner_undo, seed_current_evidence
from reproduce_dependencies import _sync_mirror
from runspector import garmin, plan
from runspector.web import server
from test_cancellation_contract import _calls, _Cancel, _Crash, _events, _on_day, _place


def _move(store, today, sid, day):
    return plan.propose_change(store, [{"schedule_id": sid, "action": "move",
                                        "day": day.isoformat()}], today=today)


def _chain(store, today, fake):
    """Z on D1; Y moves Z D1->D2 (session W)."""
    d1, wz, sidz = _place(store, today, fake, 2)
    d2, d3 = today + timedelta(days=3), today + timedelta(days=4)
    y = _move(store, today, sidz, d2)
    oy = owner_apply(store, fake, y["id"], today=today)
    assert oy["status"] == "applied" and not oy.get("error"), oy
    w, sidw = oy["items"][0]["workout_id"], oy["items"][0]["schedule_id"]
    assert _on_day(fake, d1) == [] and _on_day(fake, d2) == [w]
    return d1, d2, d3, wz, sidz, y["id"], w, sidw


def _refused_undo(store, fake, y, d1, d3, n, today):
    fake.data["calls"] = {}
    out = owner_undo(store, fake, y, today=today)
    observed = {"restores": _calls(fake, "restore"), "d1": _on_day(fake, d1),
                "d3": _on_day(fake, d3), "y_status": plan.read(y, store)["status"]}
    assert observed == {"restores": 0, "d1": [], "d3": [n], "y_status": "applied"}, (
        observed, out.get("error"), out.get("warnings"))
    # R1-01A R4-AH-01: refused WHOLE before anything is written - an error
    # (was a warning after the take-off loop).
    assert "a later change moved it on" in (out.get("error") or ""), out
    return out


# ── AG-01 ────────────────────────────────────────────────────────────────────

def test_ag01_control_moved_on_change_refuses_undo_of_the_earlier_change(store, today):
    fake = _Cancel()
    d1, d2, d3, wz, sidz, y, w, sidw = _chain(store, today, fake)
    oa = owner_apply(store, fake, _move(store, today, sidw, d3)["id"], today=today)
    n = oa["items"][0]["workout_id"]
    assert _on_day(fake, d2) == [] and _on_day(fake, d3) == [n], oa
    _refused_undo(store, fake, y, d1, d3, n, today)


@pytest.mark.parametrize("how", ["crash", "oserror"])
def test_ag01_moved_on_guard_survives_a_lost_taken_off_marker(store, today, monkeypatch, how):
    """The auditor's probe: the later change A's `_mark_taken_off` is lost -
    the process dies right after the confirmed cancellation, or an ordinary
    OSError is caught and warned. The guard holds from the ledger."""
    fake = _Cancel()
    d1, d2, d3, wz, sidz, y, w, sidw = _chain(store, today, fake)
    a = _move(store, today, sidw, d3)
    real = plan._mark_taken_off

    def lost(*args, **kw):
        if how == "crash":
            raise _Crash()
        raise OSError("disk full")
    monkeypatch.setattr(plan, "_mark_taken_off", lost)
    if how == "crash":
        with pytest.raises(_Crash):
            owner_apply(store, fake, a["id"], today=today)
    else:
        owner_apply(store, fake, a["id"], today=today)
    monkeypatch.setattr(plan, "_mark_taken_off", real)
    assert _on_day(fake, d2) == []
    plan.read(a["id"], store)
    owner_apply(store, fake, a["id"], today=today)
    n = plan.read(a["id"], store)["items"][0]["workout_id"]
    assert _on_day(fake, d3) == [n]
    assert not plan.read(y, store)["items"][0].get("taken_off_by")      # the mark is lost
    _refused_undo(store, fake, y, d1, d3, n, today)


def test_ag01_moved_on_guard_survives_a_crash_after_scheduling_in_the_earlier_apply(
        store, today, monkeypatch):
    """Y's own apply dies after its session was scheduled and before its file
    was saved; the later change's mark matches nothing in Y's stale file."""
    fake = _Cancel()
    d1, wz, sidz = _place(store, today, fake, 2)
    d2, d3 = today + timedelta(days=3), today + timedelta(days=4)
    y = _move(store, today, sidz, d2)
    real_push = garmin.push_to_device

    def die(*a, **k):
        raise _Crash()
    monkeypatch.setattr(garmin, "push_to_device", die)
    with pytest.raises(_Crash):
        owner_apply(store, fake, y["id"], today=today)
    monkeypatch.setattr(garmin, "push_to_device", real_push)
    ry = plan.read(y["id"], store)
    w, sidw = ry["items"][0]["workout_id"], ry["items"][0]["schedule_id"]
    assert sidw and _on_day(fake, d2) == [w] and _on_day(fake, d1) == [], ry
    _sync_mirror(store, fake, today)
    oa = owner_apply(store, fake, _move(store, today, sidw, d3)["id"], today=today)
    n = oa["items"][0]["workout_id"]
    assert _on_day(fake, d2) == [] and _on_day(fake, d3) == [n], oa
    _refused_undo(store, fake, y["id"], d1, d3, n, today)


def test_ag01_after_the_later_change_is_undone_the_earlier_undo_works(store, today):
    """Control (no over-blocking): A's undo put W back where the app's record
    says it is (a confirmed scheduling after A's cancellation); Y's undo then
    takes W off and puts Z back, and closes."""
    fake = _Cancel()
    d1, d2, d3, wz, sidz, y, w, sidw = _chain(store, today, fake)
    a = _move(store, today, sidw, d3)
    owner_apply(store, fake, a["id"], today=today)
    ua = owner_undo(store, fake, a["id"], today=today)
    assert not ua.get("error") and _on_day(fake, d2) == [w] and _on_day(fake, d3) == [], ua
    assert not plan._moved_on(store, y, plan.read(y, store)["items"][0])
    fake.data["calls"] = {}
    uy = owner_undo(store, fake, y, today=today)
    assert not uy.get("error"), uy
    assert _on_day(fake, d1) == [wz] and _on_day(fake, d2) == [] and _calls(fake, "restore") == 1
    assert plan.read(y, store)["status"] == "undone"


def test_ag01_a_rerun_of_the_earlier_undo_after_it_died_mid_way_still_puts_back(
        store, today, monkeypatch):
    """Y's own crash window: Y's undo dies after it took W off (confirmed)
    and before its file was saved. The re-run sees the record empty and its
    own confirmed undo-side cancellation of W's last placement - not moved
    on - and puts Z back."""
    fake = _Cancel()
    d1, d2, d3, wz, sidz, y, w, sidw = _chain(store, today, fake)
    a = _move(store, today, sidw, d3)
    owner_apply(store, fake, a["id"], today=today)
    owner_undo(store, fake, a["id"], today=today)
    real = type(store).release_schedule_claim

    def die(*args, **kw):
        raise _Crash()
    monkeypatch.setattr(type(store), "release_schedule_claim", die)
    with pytest.raises(_Crash):
        owner_undo(store, fake, y, today=today)
    monkeypatch.setattr(type(store), "release_schedule_claim", real)
    assert [_on_day(fake, d) for d in (d1, d2, d3)] == [[], [], []]
    assert not plan._moved_on(store, y, plan.read(y, store)["items"][0])
    fake.data["calls"] = {}
    uy = owner_undo(store, fake, y, today=today)
    assert not uy.get("error") and not uy.get("warnings"), uy
    assert _on_day(fake, d1) == [wz] and _calls(fake, "restore") == 1
    assert plan.read(y, store)["status"] == "undone"


def test_ag01_put_back_then_moved_on_again_by_a_third_change_still_refuses(store, today):
    """A put W back (its undo), then B moved it on again: the record for W is
    empty and no undo of Y took that placement off - moved on, refused."""
    fake = _Cancel()
    d1, d2, d3, wz, sidz, y, w, sidw = _chain(store, today, fake)
    a = _move(store, today, sidw, d3)
    owner_apply(store, fake, a["id"], today=today)
    owner_undo(store, fake, a["id"], today=today)
    back = plan.read(y, store)["items"][0]["schedule_id"]
    assert back and _on_day(fake, d2) == [w]
    _sync_mirror(store, fake, today)
    ob = owner_apply(store, fake, _move(store, today, back, d3)["id"], today=today)
    n = ob["items"][0]["workout_id"]
    assert _on_day(fake, d2) == [] and _on_day(fake, d3) == [n], ob
    assert plan._moved_on(store, y, plan.read(y, store)["items"][0])
    _refused_undo(store, fake, y, d1, d3, n, today)


def test_ag01_a_declined_cancellation_by_the_later_change_does_not_hold(store, today):
    """Control: A's conditional cancellation of W was declined exactly
    (False: it stayed). W is still Y's to take off; Y's undo works."""
    fake = _Cancel()
    d1, d2, d3, wz, sidz, y, w, sidw = _chain(store, today, fake)
    a = _move(store, today, sidw, d3)
    fake.data["answers"] = {sidw: False}
    owner_apply(store, fake, a["id"], today=today)
    fake.data["answers"] = {}
    ev = _events(store, a["id"])
    assert [e["outcome"] for e in ev] == ["unknown"]
    assert ev[0]["evidence"]["failure"] == {"class": "Denied", "nothing_sent": True}
    assert _on_day(fake, d2) == [w] and _on_day(fake, d3) == []
    assert not plan._moved_on(store, y, plan.read(y, store)["items"][0])
    uy = owner_undo(store, fake, y, today=today)
    assert not uy.get("error") and _on_day(fake, d1) == [wz] and _on_day(fake, d2) == [], uy


def test_ag01_an_unknown_cancellation_by_the_later_change_counts_as_moved_on(store, today):
    """Loss of evidence never permits: A's cancellation of W has an
    ambiguous answer (unknown, it may have come off) - Y's session counts as
    moved on."""
    fake = _Cancel()
    d1, d2, d3, wz, sidz, y, w, sidw = _chain(store, today, fake)
    a = _move(store, today, sidw, d3)
    fake.data["answers"] = {sidw: {"status": "maybe"}}
    owner_apply(store, fake, a["id"], today=today)
    fake.data["answers"] = {}
    assert [e["outcome"] for e in _events(store, a["id"])] == ["unknown"]
    assert plan._moved_on(store, y, plan.read(y, store)["items"][0])
    fake.data["calls"] = {}
    uy = owner_undo(store, fake, y, today=today)
    assert _calls(fake, "restore") == 0 and _on_day(fake, d1) == [], uy
    assert plan.read(y, store)["status"] != "undone"


# ── AG-02 ────────────────────────────────────────────────────────────────────

def test_ag02_swap_does_not_cancel_its_target_after_it_moved_to_another_day(store, today):
    """The auditor's probe: the target moved from D to D+2 in Connect (same
    calendar id, same workout), the mirror synced."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    swap = plan.propose(store, "easy", duration_min=30, day=day, today=today, replaces=[sid1])
    other_day = day + timedelta(days=2)
    fake.data["schedule"][sid1]["date"] = other_day.isoformat()
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    out = owner_apply(store, fake, swap["id"], today=today)
    observed = {"cancels": _calls(fake, "cancel"), "other_day": _on_day(fake, other_day),
                "schedules": _calls(fake, "schedule")}
    assert observed == {"cancels": 0, "other_day": [w1], "schedules": 0}, (observed, out)
    text = " ".join(out.get("warnings") or [])
    assert f"no longer on {day.isoformat()}: moved to {other_day.isoformat()}" in text, text
    after = plan.read(swap["id"], store)
    assert after["replaces"][0]["removed"] is False and not after["replaces"][0].get("target_gone")
    assert plan.refused_items(after) == 1
    assert "Removed from the calendar" not in plan.describe_result(after)
    assert server._proposal_view(after, after["id"])["taken_off_list"] == []


def test_ag02_the_last_moment_check_refuses_a_move_the_mirror_does_not_show(store, today):
    """The mirror still shows the approved day; Garmin's row is on another
    day. `owner_target` refuses before the conditional cancellation."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    other_day = day + timedelta(days=1)
    fake.data["schedule"][sid1]["date"] = other_day.isoformat()     # not synced
    fake.data["calls"] = {}
    out = owner_apply(store, fake, a["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _on_day(fake, other_day) == [w1], out
    assert plan.read(a["id"], store)["replaces"][0]["removed"] is not True
    assert not any("Removed from the calendar" in x for x in [plan.describe_result(out)])


def test_ag02_a_removal_of_a_moved_entry_leaves_it(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    other_day = day + timedelta(days=3)
    fake.data["schedule"][sid1]["date"] = other_day.isoformat()
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    out = owner_apply(store, fake, a["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _on_day(fake, other_day) == [w1], out
    assert plan.read(a["id"], store)["replaces"][0]["removed"] is False
    assert out.get("error") and "nothing was taken off" in out["error"], out


@pytest.mark.parametrize("synced", [True, False], ids=["mirror-synced", "mirror-stale"])
def test_ag02_an_undo_leaves_its_own_session_after_it_moved_to_another_day(store, today, synced):
    """The undo's target check compares the day too: a session this change
    placed and the athlete then moved in Connect is left where it is - by the
    loop when the mirror shows the move, by `owner_target` when it does not.
    The undo is not complete."""
    fake = _Cancel()
    d0 = today + timedelta(days=2)
    seed_current_evidence(store, today)
    p = plan.propose(store, "easy", duration_min=40, day=d0, today=today)
    out = owner_apply(store, fake, p["id"], today=today)
    w, sid = out["items"][0]["workout_id"], out["items"][0]["schedule_id"]
    other_day = d0 + timedelta(days=1)
    fake.data["schedule"][sid]["date"] = other_day.isoformat()
    if synced:
        _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    u = owner_undo(store, fake, p["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _on_day(fake, other_day) == [w], u
    assert plan.read(p["id"], store)["status"] != "undone", u
    text = " ".join(u.get("warnings") or []) + " " + str(u.get("error") or "")
    want = f"moved to {other_day.isoformat()}" if synced else "moved to another day"
    assert want in text, text


# ── AG-03 (documented asymmetry, pinned) ─────────────────────────────────────

class _RefuseOnce(_Cancel):
    def schedule_workout(self, workout_id, date_str):
        if self.data.pop("refuse_next_schedule", False):
            raise ConnectionRefusedError("refused")
        return super().schedule_workout(workout_id, date_str)


def test_ag03_ah04_a_refused_connection_scheduling_is_never_sent_again(store, today):
    """R1-01A R4-AH-04 (supersedes the AG-03 pin, which asserted the retry):
    a scheduling refused at connect is only a class-name hint, never proof
    that nothing was filed. The claim stays `unknown`, the session is not
    pending, a second apply sends NO scheduling, and every reading agrees -
    the apply's text, the summary, the card and both undos."""
    fake = _RefuseOnce()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = plan.propose_change(store, [{"schedule_id": sid1, "action": "remove"}], today=today)
    b = plan.propose(store, "easy", duration_min=30, day=day, today=today)
    owner_apply(store, fake, a["id"], today=today)
    fake.data["refuse_next_schedule"] = True
    ob = owner_apply(store, fake, b["id"], today=today)
    assert ob["items"][0]["schedule_id"] is None and _on_day(fake, day) == []
    text = " ".join(ob.get("warnings") or [])
    assert "NOT scheduled" not in text and "apply the proposal again" not in text, text
    assert f"whether it is on {day.isoformat()} is unclear" in text and "not sent again" in text
    rb = plan.read(b["id"], store)
    assert plan.pending_of(rb, today) == 0 and rb["items"][0].get("schedule_unknown") is True
    summary = plan.describe_result(rb)
    assert "NOT scheduled for" not in summary and "Still NOT on Garmin" not in summary, summary
    view = server._proposal_view(rb, b["id"])
    assert view["uncertain_days"] == [day.isoformat()]
    ev = _events(store, b["id"], "schedule")
    assert ev[0]["evidence"]["failure"] == {"class": "ConnectionRefusedError", "nothing_sent": False}
    fake.data["calls"] = {}
    ob = owner_apply(store, fake, b["id"], today=today)             # NOT retried
    assert _calls(fake, "schedule") == 0 and _on_day(fake, day) == [], ob
    assert [e["outcome"] for e in _events(store, b["id"], "schedule")] == ["unknown"]
    ub = owner_undo(store, fake, b["id"], today=today)
    assert plan.read(b["id"], store)["status"] != "undone"            # never terminal
    assert "may still hold a session" in (ub.get("error") or ""), ub
    fake.data["calls"] = {}
    ua = owner_undo(store, fake, a["id"], today=today)
    assert ua.get("error") and "(outcome unknown)" in ua["error"] and _calls(fake, "restore") == 0


# ── AG-04: the AF-02 preflight's gone and day checks ─────────────────────────

def test_ag04_gone_target_withholds_its_group_mate(store, today):
    fake = _Cancel()
    d1, w1, sid1 = _place(store, today, fake, 2)
    d2, w2, sid2 = _place(store, today, fake, 3)
    swap = plan.propose(store, "easy", duration_min=30, day=d1, today=today, replaces=[sid1, sid2])
    del fake.data["schedule"][sid2]
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    owner_apply(store, fake, swap["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _on_day(fake, d1) == [w1]


def test_ag04_past_day_target_withholds_its_group_mate(store, today, monkeypatch):
    from runspector import paths
    fake = _Cancel()
    d1, w1, sid1 = _place(store, today, fake, 1)
    d3, w3, sid3 = _place(store, today, fake, 3)
    later = today + timedelta(days=2)
    monkeypatch.setattr(paths, "today", lambda: later)
    seed_current_evidence(store, later)
    _sync_mirror(store, fake, later)
    swap = plan.propose(store, "easy", duration_min=30, day=d3, today=later, replaces=[sid1, sid3])
    fake.data["calls"] = {}
    out = owner_apply(store, fake, swap["id"], today=later)
    assert _calls(fake, "cancel") == 0 and _on_day(fake, d3) == [w3], (out.get("error"),
                                                                    out.get("warnings"))


def test_ag04_past_day_target_listed_last_withholds_its_group_mate(store, today, monkeypatch):
    """R1-01A R4-AI-07: the same swap with the past-day entry LAST in
    `replaces`. AH-03 holds back only the members after one that did not
    come off, so here the group preflight's past-day check is the one guard:
    the future entry is never sent a cancellation and stays."""
    from runspector import paths
    fake = _Cancel()
    d1, w1, sid1 = _place(store, today, fake, 1)
    d3, w3, sid3 = _place(store, today, fake, 3)
    later = today + timedelta(days=2)
    monkeypatch.setattr(paths, "today", lambda: later)
    seed_current_evidence(store, later)
    _sync_mirror(store, fake, later)
    swap = plan.propose(store, "easy", duration_min=30, day=d3, today=later, replaces=[sid3, sid1])
    fake.data["calls"] = {}
    out = owner_apply(store, fake, swap["id"], today=later)
    assert _calls(fake, "cancel") == 0 and _on_day(fake, d3) == [w3], (out.get("error"),
                                                                    out.get("warnings"))


def test_ag02_moved_target_withholds_its_group_mate(store, today):
    """The AF-02 preflight compares the day too: a swap replacing two entries,
    the second moved to another day in Connect (mirror synced). The first is
    never sent a cancellation; the moved one stays where the athlete put it."""
    fake = _Cancel()
    d1, w1, sid1 = _place(store, today, fake, 2)
    d2, w2, sid2 = _place(store, today, fake, 3)
    swap = plan.propose(store, "easy", duration_min=30, day=d1, today=today, replaces=[sid1, sid2])
    moved_to = d2 + timedelta(days=2)
    fake.data["schedule"][sid2]["date"] = moved_to.isoformat()
    _sync_mirror(store, fake, today)
    fake.data["calls"] = {}
    out = owner_apply(store, fake, swap["id"], today=today)
    observed = {"cancels": _calls(fake, "cancel"), "d1": _on_day(fake, d1),
                "moved": _on_day(fake, moved_to)}
    assert observed == {"cancels": 0, "d1": [w1], "moved": [w2]}, (observed, out.get("warnings"))
    after = plan.read(swap["id"], store)
    assert [r.get("withheld") for r in after["replaces"]] == [True, None], after["replaces"]


def test_ag01_a_record_that_disagrees_with_the_last_put_back_counts_as_moved_on(store, today):
    """Loss of evidence refuses: A put W back (confirmed receipt S2), but the
    app's record for W names another calendar id (a skewed or stale record).
    Nothing proves W is where the undo would take it off - moved on."""
    fake = _Cancel()
    d1, d2, d3, wz, sidz, y, w, sidw = _chain(store, today, fake)
    a = _move(store, today, sidw, d3)
    owner_apply(store, fake, a["id"], today=today)
    owner_undo(store, fake, a["id"], today=today)
    item = plan.read(y, store)["items"][0]
    assert not plan._moved_on(store, y, item)                    # control
    with store._conn() as c:
        c.execute("UPDATE runcoach_workouts SET schedule_id=? WHERE workout_id=?",
                  (int(item["schedule_id"]) + 977, w))
    assert plan._moved_on(store, y, item)
