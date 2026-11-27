"""R3 final review F-1 to F-5: the builder's own tests for the fixes (the
reviewer's probes are in `test_r3_final_review_probes.py`). Garmin is always
the `_Cancel` double; no network.

- F-2: only an ATTEMPTED removal elsewhere holds a same-day addition; one
  that exists when the addition is filed is disclosed before the approval;
  one that arises later is reported at apply time (warning plus `held_by`).
- F-3: the unsettled part of the hold comes from the writer ledger, whatever
  became of the other proposal's file; `cleanup()` keeps a file that still
  carries an unsettled cancellation.
- F-4: undo is refused whole when another proposal placed a session on the
  day AFTER the entry came off; one placed before does not block.
- F-5: a split replacement whose foreign removal is unsettled.
"""
from __future__ import annotations

import json
from datetime import timedelta

from conftest import owner_apply, owner_undo
from runspector import paths, plan
from test_cancellation_contract import _calls, _Cancel, _events, _on_day, _place


def _remove(store, today, sid):
    return plan.propose_change(store, [{"schedule_id": sid, "action": "remove"}], today=today)


def _add(store, today, day, minutes=30):
    return plan.propose_change(store, [{"action": "add", "day": day.isoformat(), "kind": "easy",
                                        "minutes": minutes}], today=today)


def _wait_words(title, day):
    return f"waits until \"{title}\" ({day}, other proposal) is confirmed off - not added otherwise"


# ── F-5 / F-2 disclosure: a split replacement, the removal unsettled ────────

def test_a_split_replacement_filed_after_an_unsettled_removal_says_so_and_waits(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    fake.data.update(mode="timeout")                 # the answer is lost: unsettled
    owner_apply(store, fake, a["id"], today=today)
    fake.data.update(mode=None, calls={})
    b = _add(store, today, day)
    words = _wait_words("Easy run 40 min", day.isoformat())
    # Said before the approval, in the preview and in the change lines.
    assert words in b["preview"] and "  depends: " in b["preview"], b["preview"]
    assert any(words in x for x in plan.change_lines(b)), plan.change_lines(b)
    assert b["items"][0]["foreign_deps"][0]["state"] == "unsettled"
    out = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "upload") == 0 and _calls(fake, "cancel") == 0, out
    assert plan.read(b["id"], store)["items"][0]["held_by"] == [
        {"proposal": a["id"], "schedule_id": sid1, "day": day.isoformat(), "state": "unsettled"}]
    assert out["error"].startswith("not complete"), out
    assert plan.read(b["id"], store)["status"] == "open"


def test_a_refused_removal_is_disclosed_at_filing_and_holds(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    fake.data.update(mode="keep", answer=False)
    owner_apply(store, fake, a["id"], today=today)
    fake.data.update(mode=None, calls={})
    b = _add(store, today, day)
    assert _wait_words("Easy run 40 min", day.isoformat()) in b["preview"]
    out = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "upload") == 0 and _on_day(fake, day) == [w1], out
    assert plan.read(b["id"], store)["items"][0]["held_by"][0]["state"] == "not confirmed off"


def test_a_hold_that_arises_after_approval_is_reported_at_apply_time(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    b = _add(store, today, day)
    assert "depends:" not in b["preview"]            # nothing attempted yet: nothing to say
    fake.data.update(mode="keep", answer=False)
    owner_apply(store, fake, a["id"], today=today)   # now refused, after B's approval text
    fake.data.update(mode=None, calls={})
    out = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "upload") == 0 and _on_day(fake, day) == [w1], out
    assert plan.read(b["id"], store)["items"][0]["held_by"] == [
        {"proposal": a["id"], "schedule_id": sid1, "day": day.isoformat(),
         "state": "not confirmed off"}]
    assert any(a["id"] in w and "is not put on Garmin" in w for w in out["warnings"]), out


# ── F-3: the hold comes from the ledger ─────────────────────────────────────

def test_the_unsettled_hold_survives_the_loss_of_the_other_file(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    fake.data.update(mode="keep", answer="OK")
    owner_apply(store, fake, a["id"], today=today)
    paths.contained(paths.proposals_dir(), f"{a['id']}.json").unlink()
    fake.data.update(mode=None, calls={})
    b = _add(store, today, day)
    out = owner_apply(store, fake, b["id"], today=today)
    assert _calls(fake, "upload") == 0 and _on_day(fake, day) == [w1], out
    assert plan.read(b["id"], store)["items"][0]["held_by"] == [
        {"proposal": a["id"], "schedule_id": sid1, "day": day.isoformat(), "state": "unsettled"}]


def test_without_the_provider_row_the_day_comes_from_the_schedule_receipt(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    fake.data.update(mode="keep", answer="OK")
    owner_apply(store, fake, a["id"], today=today)
    ev = _events(store, a["id"])[-1]
    ev["evidence"].pop("remote", None)
    with store._conn() as c:
        c.execute("UPDATE writer_events SET evidence=? WHERE seq=?",
                  (json.dumps(ev["evidence"]), ev["seq"]))
    got = plan._unsettled_removals(store)
    assert [(e["day"], e["day_source"]) for e in got] == [(day.isoformat(), "the schedule receipt")]


def test_cleanup_keeps_a_file_with_an_unsettled_cancellation(store, today, monkeypatch):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    a = _remove(store, today, sid1)
    fake.data.update(mode="keep", answer="OK")
    owner_apply(store, fake, a["id"], today=today)
    settled = _add(store, today, day + timedelta(days=1))
    later = plan._now() + timedelta(days=plan.TTL_DAYS + 1)
    monkeypatch.setattr(plan, "_now", lambda: later)
    assert plan.cleanup(store) == 1                  # the settled one goes
    assert plan.read(settled["id"]) is None and plan.read(a["id"], store) is not None


# ── F-4: undo across proposals ──────────────────────────────────────────────

def test_a_session_placed_before_the_removal_does_not_block_the_undo(store, today):
    fake = _Cancel()
    day, w1, sid1 = _place(store, today, fake, 2)
    b = _add(store, today, day)                      # a deliberate double, placed first
    wb = owner_apply(store, fake, b["id"], today=today)["items"][0]["workout_id"]
    a = _remove(store, today, sid1)
    owner_apply(store, fake, a["id"], today=today)
    assert _on_day(fake, day) == [wb]
    out = owner_undo(store, fake, a["id"], today=today)
    assert sorted(_on_day(fake, day)) == sorted([w1, wb]) and out["status"] == "undone", out
