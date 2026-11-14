"""Re-review probes for 7455426 (R3 re-review N-1 to N-5).

REVIEWER-AUTHORED, CTO-INTEGRATED. Written by the independent re-reviewer,
not the builder, and integrated by the CTO round that fixed N-1, N-3 and
N-4. The three defect probes (N-1 scanner blind spots, N-3 refused foreign
removal lapsing with the TTL, N-4 kept file on no surface) were inverted to
assert the SAFE behaviour; every other probe is kept exactly as the
reviewer wrote it (N-2: mutation G is not equivalent; F-2; the deliberately
conservative F-4 undo preflight). Garmin is always the FakeGarmin double; no
network.
"""
from __future__ import annotations

import textwrap
from datetime import timedelta

from conftest import owner_apply, owner_undo
from runspector import paths, plan, write_guard
from test_cancellation_contract import _calls, _Cancel, _events, _on_day, _place
from test_writer_contract_completeness import Scan, provider_write_methods, scan_source


def _remove(store, today, sid):
    return plan.propose_change(store, [{"schedule_id": sid, "action": "remove"}], today=today)


def _add(store, today, day, minutes=30):
    return plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                        "minutes": minutes}], today=today)


# ── mutation G is not equivalent: a hold that only the FILE source carries ──

def test_rr_unclear_file_entry_without_ledger_event_holds_from_the_file_only(store, today):
    """A's removal fails with a TimeoutError in owner_target's calendar READ,
    before the effect: no writer event, so the ledger source has nothing, but
    the file entry is `unclear` (rev > 0). B's same-day add is held 'unsettled'
    by the file source alone - which mutation G removes."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    fake.data.update(calendar_timeout_once=True, calls={})
    owner_apply(store, fake, a["id"], today=today)
    assert _calls(fake, "cancel") == 0 and _events(store, a["id"]) == []
    r = plan.read(a["id"], store)["replaces"][0]
    assert r.get("unclear") is True and not r.get("cancel_unresolved")
    assert plan._unsettled_removals(store) == []
    b = _add(store, today, day)
    out = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "upload") == 0 and _on_day(fake, day) == [w1], out
    held = plan.read(b["id"], store)["items"][0]["held_by"]
    assert [h["state"] for h in held] == ["unsettled"], held


# ── F-2 narrowed: a never-attempted foreign removal holds nothing ──

def test_rr_unapproved_foreign_removal_no_longer_holds_a_double(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    _remove(store, today, sid1)
    b = _add(store, today, day)
    assert "depends:" not in plan.read(b["id"], store)["preview"]
    out = owner_apply(store, fake, b["id"], today=today)
    assert sorted(_on_day(fake, day)) == sorted([w1, out["items"][0]["workout_id"]]), out
    assert not out.get("error")


# ── F-4 undo preflight: refuses also when the later session was independent ──

def test_rr_undo_refused_by_any_later_session_of_another_proposal(store, today):
    """A removes W1 (confirmed). Afterwards B adds a session on D - not held,
    nothing depended on anything. Undo of A is refused whole while B's
    session stands, although nothing proves B replaced W1."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    owner_apply(store, fake, a["id"], today=today)
    b = _add(store, today, day, minutes=20)
    ob = owner_apply(store, fake, b["id"], today=today)
    assert not ob["items"][0].get("held_by")
    fake.data["calls"] = {}
    out = owner_undo(store, fake, a["id"], today=today)
    assert _calls(fake, "restore") == 0 and _calls(fake, "cancel") == 0, out
    assert "undo refused, nothing was changed" in out["error"] and b["id"] in out["error"]
    assert plan.read(a["id"], store)["status"] != "undone"


# ── cleanup keeps an unsettled file, and a surface lists it after TTL ──

def test_rr_kept_unsettled_file_is_on_no_surface_after_ttl(store, today, monkeypatch):
    """INVERTED (N-4): the file `cleanup` keeps past the TTL is listed by
    `changes_on_calendar`, its day named in `kept_days`."""
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    fake.data.update(mode="keep", answer="OK")
    owner_apply(store, fake, a["id"], today=today)
    later = plan._now() + timedelta(days=plan.TTL_DAYS + 1)
    monkeypatch.setattr(plan, "_now", lambda: later)
    plan.cleanup(store)
    assert (paths.proposals_dir() / f"{a['id']}.json").exists()       # kept
    shown = {d["id"]: d for d in plan.changes_on_calendar(store)}
    assert a["id"] in shown, "a kept file is on a surface"
    assert day.isoformat() in shown[a["id"]]["kept_days"], shown[a["id"]]
    # ...the ledger source still holds a same-day add and names A at apply time.
    fake.data.update(mode=None)
    b = _add(store, today, day)
    out = owner_apply(store, fake, b["id"], today=today)
    assert _on_day(fake, day) == [w1] and any(a["id"] in w for w in out["warnings"]), out


# ── refused foreign removal: holds until ITS day has passed (CTO, N-3) ──

def test_rr_refused_foreign_removal_hold_lapses_after_ttl(store, today, monkeypatch):
    """A's removal was decisively refused (exact False): W1 stays, A is open.
    INVERTED (N-3): after TTL_DAYS A still holds B's same-day add - the TTL
    no longer matters, the removal's day has not passed - and the checker in
    `tests/dependency_check.py` agrees with the code."""
    from dependency_check import violations
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    fake.data.update(mode="keep", answer=False)
    owner_apply(store, fake, a["id"], today=today)
    assert not write_guard.cancellation_unresolved(store, sid1)
    fake.data.update(mode=None, calls={})
    later = plan._now() + timedelta(days=plan.TTL_DAYS + 1)
    monkeypatch.setattr(plan, "_now", lambda: later)
    b = _add(store, today, day)
    assert plan.read(a["id"], store) is not None, "cleanup keeps A until its day has passed"
    out = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "upload") == 0 and _on_day(fake, day) == [w1], out
    assert plan.read(b["id"], store)["items"][0]["held_by"] == [
        {"proposal": a["id"], "schedule_id": sid1, "day": day.isoformat(),
         "state": "not confirmed off"}]
    # The oracle flags the double the code now refuses to make...
    pa = {"id": a["id"], "replaces": [{"workout_id": w1, "day": day.isoformat()}], "items": []}
    pb = {"id": b["id"], "items": [{"workout_id": 990001}], "replaces": []}
    log = [("cancel", sid1, w1, "false", False), ("schedule", 990001, day.isoformat())]
    assert violations(log, [pa, pb], set(), today=today.isoformat())
    # ...and no longer counts the refused removal once its day has passed.
    assert violations(log, [pa, pb], set(),
                      today=(day + timedelta(days=1)).isoformat()) == []


# ── completeness scanner blind spots ──

_MISSED = {
    "raw-connectapi": """
        def place(client):
            client.connectapi("/workout-service/schedule/1", method="POST", json={})
    """,
    "garth-post": """
        def place(client):
            client.garth.post("connectapi", "/workout-service/schedule/1", json={})
    """,
    "attribute-alias": """
        def place(client):
            send = client.schedule_workout
            return send(1, "2026-01-01")
    """,
    "wrong-operation": """
        def place(client):
            with effect("device_push_request", {}):
                client.schedule_workout(1, "2026-01-01")
    """,
}


def test_rr_scanner_misses_these_bypasses():
    """INVERTED (N-1): the fail-closed scanner flags all four shapes."""
    writes = provider_write_methods()
    missed = []
    for name, src in _MISSED.items():
        out = Scan()
        scan_source(textwrap.dedent(src), f"<{name}>", writes, out)
        if not out.bypasses:
            missed.append(name)
    assert missed == [], missed
