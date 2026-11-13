"""Shared fixtures and builders.

Everything runs against a real SQLite file in a tmp dir: no server, no Docker,
no network, no Garmin account. Garmin is replaced by small fake client classes.
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

# Make the tests runnable from a plain checkout (no editable install needed).
_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from runspector import paths  # noqa: E402
from runspector.models import Activity, ActivitySplit, DailyMetrics  # noqa: E402
from runspector.store import Store  # noqa: E402

#: A fixed "today" for tests that need one. A Wednesday; its week starts Monday 2026-06-08.
TODAY = date(2026, 6, 10)

#: A complete detail payload as `garmin.fetch_activity_detail` delivers it (minus splits).
DETAIL = {"hr_z1_s": 18, "hr_z2_s": 361, "hr_z3_s": 687, "hr_z4_s": 1276,
          "hr_z5_s": 31, "hr_z4_low": 156, "hr_z5_low": 176, "avg_cadence": 170,
          "temperature_c": 15, "humidity_pct": 72, "performance_condition": -3}


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path, monkeypatch):
    """Deterministic timezone on any machine, and nothing touches the real home."""
    monkeypatch.setenv("RUNSPECTOR_TZ", "Europe/Berlin")
    monkeypatch.setenv("RUNSPECTOR_HOME", str(tmp_path / "home"))
    for name in ("RUNSPECTOR_DB", "RUNSPECTOR_ACTIVITY_BACKFILL_DAYS", "RUNSPECTOR_LT_HISTORY_DAYS",
                 "RUNSPECTOR_GARMIN_TOKENS", "RUNSPECTOR_DEMO", "RUNSPECTOR_TOKEN",
                 "RUNSPECTOR_CLAUDE_CMD", "RUNSPECTOR_MODEL", "RUNSPECTOR_LOG", "RUNSPECTOR_EFFORT"):
        monkeypatch.delenv(name, raising=False)
    # `cli.main` names every old `RUNCOACH_X` and stops on RUNCOACH_HOME: one in
    # the developer's shell would change what a test prints or whether it runs.
    for name in [n for n in os.environ if n.startswith(paths.LEGACY_ENV_PREFIX)]:
        monkeypatch.delenv(name)
    # The developer's own Claude billing setup: an exported ANTHROPIC_API_KEY
    # changes what doctor says and what a card run would be handed.
    from runspector.onboarding import strips_billing
    for name in [n for n in os.environ if strips_billing(n)]:
        monkeypatch.delenv(name)
    monkeypatch.delenv("RUNSPECTOR_ALLOW_API_KEY", raising=False)
    # A card's command asks `claude auth status` whether it may leave the
    # settings unread - the tests' stub CLIs would be asked too. Yes, unless a
    # test says otherwise; and not the developer's own config folder.
    from runspector.web import agent
    monkeypatch.setattr(agent, "settings_can_stay_unread", lambda **_: True)
    # R1-01A D2: the write path is exercised through FakeGarmin, which offers
    # the conditional cancellation the pinned garminconnect lacks, so filing a
    # removal is checked against THAT adapter's capability contract. Tests of
    # the real adapter's refusal put the real class back (`real_adapter`).
    from runspector import garmin as _garmin
    monkeypatch.setattr(_garmin, "adapter_class", lambda: FakeGarmin)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    # Not whatever `runcoach` the developer's own PATH holds: it would make the
    # move from runcoach-ai refuse in one test run and not in the next.
    monkeypatch.setattr(paths, "legacy_program", lambda: None)
    # The writer's recovery anchor lives OUTSIDE the athlete home, owner-only
    # (write_guard._anchor): one per test, so no test inherits another's epoch,
    # and a SIBLING of tmp_path, because tests point RUNSPECTOR_HOME at tmp_path.
    anchors = tmp_path.parent / f"{tmp_path.name}-anchors"
    anchors.mkdir(mode=0o700, exist_ok=True)
    monkeypatch.setenv("RUNSPECTOR_RECOVERY_ANCHOR_DIR", str(anchors))
    # One Garmin account per test (see `place_through_the_app`).
    ACCOUNT_LIBRARY.clear()

@pytest.fixture(autouse=True)
def _no_worker_outlives_its_test():
    """A job worker started by one test and left running is invisible to that
    test and lethal to a later one: it keeps polling `paths.jobs_dir()`, which
    reads RUNSPECTOR_HOME on every call, so it consumes the jobs of whichever
    home the next test sets up - with the real `agent.run`, which fails a job
    in milliseconds and frees a queue slot that test was counting on. This is
    what "queue_full expected, got 200" in test_web was, once in many CI runs
    and never in isolation.

    The worker names its own thread, whoever started it, so the check needs
    no cooperation from the test: after every test, no `runspector-worker` may
    still be alive. A test that starts one has to stop it (`app.worker_stop`)."""
    import threading
    yield
    leaked = [t for t in threading.enumerate() if t.name == "runspector-worker" and t.is_alive()]
    assert not leaked, ("a job worker thread outlived this test - set app.worker_stop "
                        "and join it, or every later test's queue is at its mercy")


@pytest.fixture()
def store(tmp_path) -> Store:
    """A store whose writer the owner has initialised under the current policy,
    as every install that may write is (write_guard.initialize). Proposals filed
    on it are sealed; nothing can be applied without a per-proposal approval."""
    s = Store(tmp_path / "t.db")
    init_writer(s)
    return s


# ── the owner's approval, test-scoped ───────────────────────────────────────
# The ONLY way these helpers obtain an effect approval is the production one:
# `write_guard.authorize` as principal "owner", bound to the proposal's sealed
# revision/epoch/digest and validated against the store's CURRENT evidence. A
# stale, changed or vetoed proposal is refused here exactly as in the app.

def init_writer(store: Store) -> None:
    from runspector import write_guard
    write_guard.initialize(store, principal="owner", accepted_policy=write_guard.policy_digest())


def owner_token(store: Store, proposal_id: str, action: str, *, today: date | None = None):
    """An owner approval for `action` on `proposal_id`, decided on `today` (the
    day the owner presses the button), or None when the guard refuses one."""
    from runspector import plan, write_guard

    p = plan.read(proposal_id, store)
    if p is None:
        return None
    a = p.get("authority") or {}
    real_today = paths.today
    if today is not None:
        paths.today = lambda: today
    try:
        return write_guard.authorize(store, proposal_id, principal="owner", action=action,
                                     revision=a.get("revision"), epoch=a.get("epoch"),
                                     digest=a.get("digest"))
    except write_guard.Denied:
        return None
    finally:
        paths.today = real_today


@pytest.fixture
def real_adapter(monkeypatch):
    """The capability contract of the pinned garminconnect client, the one
    `garmin.login` builds - not the test double's."""
    from runspector import garmin
    import garminconnect

    monkeypatch.setattr(garmin, "adapter_class", lambda: garminconnect.Garmin)
    assert not garmin.can_cancel_safely()
    return garminconnect.Garmin


def owner_refusal(store: Store, proposal_id: str, action: str, *, today: date) -> str | None:
    """Why the guard refuses the owner's approval for `action` on `today`, or
    None if it grants one. For tests that must pin the exact refusal, not just
    "blocked" (R1-01A review: a generic refusal could come from anything).
    If the guard grants one, that approval is left unused."""
    from runspector import plan, write_guard

    a = (plan.read(proposal_id, store) or {}).get("authority") or {}
    real_today = paths.today
    paths.today = lambda: today
    try:
        write_guard.authorize(store, proposal_id, principal="owner", action=action,
                              revision=a.get("revision"), epoch=a.get("epoch"),
                              digest=a.get("digest"))
    except write_guard.Denied as exc:
        return str(exc)
    finally:
        paths.today = real_today
    return None


def seed_current_evidence(store: Store, day: date) -> None:
    """Today's athlete evidence, as a sync would have stored it before the owner
    asks for a change: the hardening patch's own fixture values
    (test_planning._approved_native_write) - a rested athlete whom the native
    rules clear to run. It is test DATA, not an approval: write_guard still
    fingerprints it, seals it into each proposal and re-checks it at apply."""
    store.upsert_daily(make_day(day, hrv_status="BALANCED", sleep_score=82,
                                body_battery_high=90, resting_hr=50))


def owner_apply(store: Store, client, proposal_id: str, **kwargs) -> dict:
    """`plan.apply` as the owner's yes for this proposal: one fresh approval per
    call, as the app asks for one per press."""
    from runspector import plan

    token = owner_token(store, proposal_id, "apply", today=kwargs.get("today"))
    return plan.apply(store, client, proposal_id, authorization=token, **kwargs)


def owner_undo(store: Store, client, proposal_id: str, **kwargs) -> dict:
    from runspector import plan

    token = owner_token(store, proposal_id, "undo", today=kwargs.get("today"))
    return plan.undo(store, client, proposal_id, authorization=token, **kwargs)


def place_through_the_app(store: Store, day: date, kind: str, *, today: date,
                          workout_id: int, schedule_id: int, **size) -> dict:
    """A session this app put on the calendar EARLIER, the only way the
    hardened app can: a proposal for `day`, approved by the owner and applied
    through the write guard, which records the ownership and the confirmed
    schedule receipt a later removal is checked against (write_guard.
    owner_target). The Garmin double hands out the ids the test names, so the
    test's own calendar and assertions keep them. Returns the applied proposal."""
    from runspector import plan

    if store.get_day(today) is None:
        seed_current_evidence(store, today)
    p = plan.propose(store, kind, day=day, today=today, **size)
    placing = FakeGarmin(next_workout_ids=[workout_id], next_schedule_ids=[schedule_id])
    out = owner_apply(store, placing, p["id"], today=today)
    # The workout stays in the athlete's Garmin library, whichever double the
    # test talks to next: an undo reads it back before putting it back (R2-02).
    ACCOUNT_LIBRARY.update(placing.data.get("library", {}))
    item = (out.get("items") or [{}])[0]
    assert out.get("status") == "applied" and item.get("workout_id") == workout_id \
        and item.get("schedule_id") == schedule_id, out
    return out


def owner_click(app, action: str, op: dict) -> tuple[dict, int]:
    """The card's button as the page presses it: first the authenticated
    owner's POST /api/plan/authorize (the real `App.authorize_proposal`, bound
    to the proposal's sealed revision/epoch/digest), then the apply or undo
    with the one-use authorization it returned. A refused approval is passed
    on as nothing, so the click itself is refused as in the app."""
    from runspector import plan

    p = plan.read(str(op.get("proposal_id") or ""), app.store) or {}
    a = p.get("authority") or {}
    auth, _ = app.authorize_proposal({"proposal_id": op.get("proposal_id"), "action": action,
                                      "revision": a.get("revision"), "epoch": a.get("epoch"),
                                      "digest": a.get("digest")})
    press = app.apply_proposal if action == "apply" else app.undo_proposal
    return press({**op, "authorization": auth.get("authorization")})


def owner_tool_apply(store: Store, proposal_id: str) -> str:
    from runspector import tools

    return tools.apply_workout(store, proposal_id,
                               authorization=owner_token(store, proposal_id, "apply"))


def owner_tool_undo(store: Store, proposal_id: str) -> str:
    from runspector import tools

    return tools.undo_workout(store, proposal_id,
                              authorization=owner_token(store, proposal_id, "undo"))


@pytest.fixture()
def today(monkeypatch) -> date:
    """Freeze `paths.today()` — every module calls it through the `paths` module."""
    monkeypatch.setattr(paths, "today", lambda: TODAY)
    return TODAY


def make_day(day: date, **metrics) -> DailyMetrics:
    return DailyMetrics(day=day, **metrics)


def make_activity(activity_id: int, day: date, *, hour: int = 8, activity_type: str = "running",
                  load: int | None = 100, aerobic_te: float | None = 3.0,
                  distance_m: int | None = 6000, duration_s: int | None = 2400,
                  **extra) -> Activity:
    """A workout starting at `hour`:00 UTC on `day` (08:00 UTC = 10:00 Berlin, same day)."""
    return Activity(
        activity_id=activity_id,
        start_time=datetime(day.year, day.month, day.day, hour, 0, tzinfo=UTC),
        activity_type=activity_type, name=extra.pop("name", f"act-{activity_id}"),
        distance_m=distance_m, duration_s=duration_s,
        training_load=load, aerobic_te=aerobic_te, **extra)


def make_split(activity_id: int, index: int, split_type: str, duration_s: int | None = None,
               **extra) -> ActivitySplit:
    return ActivitySplit(activity_id=activity_id, split_index=index, split_type=split_type,
                         duration_s=duration_s, **extra)


def split_dict(index: int, split_type: str, duration_s: int | None, **extra) -> dict:
    """Split as a plain dict — the shape `logic.interval_facts` consumes."""
    return {"split_index": index, "split_type": split_type, "duration_s": duration_s,
            "distance_m": extra.get("distance_m"), "avg_hr": extra.get("avg_hr"),
            "max_hr": extra.get("max_hr")}


def seed_week(store: Store, end: date, *, resting=(40, 41, 42, 43, 44, 45, 46)) -> None:
    """Seven consecutive days ending on `end` (walking backwards through `resting`)."""
    from datetime import timedelta

    for i, rhr in enumerate(resting):
        store.upsert_daily(DailyMetrics(
            day=end - timedelta(days=i), resting_hr=rhr, sleep_seconds=25200, sleep_score=80,
            hrv_avg_ms=55 + i, stress_avg=30, body_battery_high=90, steps=10000))


def own_ids(store) -> list[int]:
    """Workout ids this app recorded as its own - the provenance table, read
    the way production reads it (`own_workouts`)."""
    return [w["workout_id"] for w in store.own_workouts()]


#: The athlete's Garmin workout LIBRARY for the current test, as one account:
#: the workouts `place_through_the_app` uploaded earlier through its own double.
#: `FakeGarmin.get_workout_by_id` falls back to it, so a later double of the
#: same test reads back the same, unchanged workout - as Garmin would. A test
#: that changes or removes a workout does so in its own double's `library`,
#: which is read first. Emptied before every test (`_isolated_env`).
ACCOUNT_LIBRARY: dict = {}


class FakeGarmin:
    """Garmin client double: every endpoint answers from `data`, default empty."""

    def __init__(self, **data):
        self.data = data

    def get_user_summary(self, iso):
        return self.data.get("user_summary", {})

    def get_sleep_data(self, iso):
        return self.data.get("sleep", {})

    def get_hrv_data(self, iso):
        return self.data.get("hrv", {})

    def get_training_status(self, iso):
        return self.data.get("training_status", {})

    def get_userprofile_settings(self):
        return self.data.get("userprofile_settings", {})

    def get_max_metrics(self, iso):
        return self.data.get("max_metrics", [])

    def get_intensity_minutes_data(self, iso):
        return self.data.get("intensity", {})

    def get_activities(self, start, limit):
        acts = self.data.get("activities", [])
        return acts[start:start + limit] if isinstance(acts, list) else acts

    def get_activity_hr_in_timezones(self, activity_id):
        return self.data.get("hr_zones", [])

    def get_activity_typed_splits(self, activity_id):
        return self.data.get("typed_splits", {})

    def get_activity_weather(self, activity_id):
        return self.data.get("weather", {})

    def get_activity_details(self, activity_id, **kwargs):
        return self.data.get("activity_details", {})

    # ── the write path: a library, a calendar, a device ───────────────────
    # Uploads are kept as the DTO that arrived, so `get_workout_by_id` reads
    # back exactly what was sent - the round trip `garmin.verify` relies on.

    def _lib(self) -> dict:
        return self.data.setdefault("library", {})

    def upload_workout(self, workout_json):
        import json as _json
        dto = _json.loads(workout_json) if isinstance(workout_json, str) else dict(workout_json)
        forced = self.data.get("next_workout_ids")
        wid = forced.pop(0) if forced else 900_000 + len(self._lib()) + 1
        dto = {**dto, "workoutId": wid}
        self._lib()[wid] = dto
        return {"workoutId": wid, "workoutName": dto.get("workoutName")}

    def upload_running_workout(self, workout):
        return self.upload_workout(workout.to_dict())

    def get_full_name(self):
        return self.data.get("full_name", "Test Athlete")

    def get_lactate_threshold(self, **kw):
        """Empty by DEFAULT, not missing. The double used not to have this at
        all, so `_safe` swallowed an AttributeError and the lactate path came
        back empty through a mechanism that has nothing to do with Garmin -
        which is the same answer for "no data" and for "we stopped calling
        it"."""
        return self.data.get("lactate", {})

    def get_race_predictions(self, **kw):
        return self.data.get("race_predictions", {})

    def get_morning_training_readiness(self, cdate):
        """None by default: what the library answers for a watch without
        Training Readiness - the common case, and not an error."""
        return self.data.get("training_readiness")

    def get_weigh_ins(self, startdate, enddate):
        return self.data.get("weigh_ins", {"dailyWeightSummaries": []})

    def get_workout_by_id(self, workout_id):
        try:
            return self._lib()[int(workout_id)]
        except KeyError:
            pass
        if int(workout_id) in ACCOUNT_LIBRARY:
            import copy as _copy
            return _copy.deepcopy(ACCOUNT_LIBRARY[int(workout_id)])
        raise RuntimeError(f"no workout {workout_id}")

    def delete_workout(self, workout_id):
        self.data.setdefault("deleted", []).append(int(workout_id))
        self._lib().pop(int(workout_id), None)
        # Gone from the account too: never read back or scheduled again.
        ACCOUNT_LIBRARY.pop(int(workout_id), None)

    def schedule_workout(self, workout_id, date_str):
        sched = self.data.setdefault("schedule", {})
        forced = self.data.get("next_schedule_ids")
        # Monotonic, like Garmin's: counting the live entries handed out an id
        # still in use once one had been taken off, and the new entry silently
        # replaced the old one in this dict (R1-01A: the guard's raw calendar
        # read then rightly found the old entry missing).
        self.data["schedule_seq"] = max(self.data.get("schedule_seq", 0), len(sched)) + 1
        sid = forced.pop(0) if forced else 500_000 + self.data["schedule_seq"]
        if sid in sched:
            raise AssertionError(f"FakeGarmin: schedule id {sid} handed out twice")
        sched[sid] = {"workoutId": int(workout_id), "date": date_str}
        return {"workoutScheduleId": sid}

    def unschedule_workout(self, scheduled_workout_id):
        """The double's own removal primitive. The app never calls it directly
        (garmin.OPTIONAL_CLIENT_CAPABILITIES); subclasses override it to make a
        removal fail, and `conditional_unschedule_workout` goes through it."""
        self.data.setdefault("schedule", {}).pop(int(scheduled_workout_id), None)

    def conditional_unschedule_workout(self, scheduled_workout_id, workout_id):
        """FAKE-ONLY capability: remove the entry only if it still holds
        `workout_id`. The real garminconnect client has no such call."""
        entry = self.data.setdefault("schedule", {}).get(int(scheduled_workout_id))
        if not entry or int(entry.get("workoutId") or 0) != int(workout_id):
            return False
        self.unschedule_workout(int(scheduled_workout_id))
        return True

    def conditional_schedule_workout(self, workout_id, date_str, expected_digest):
        """FAKE-ONLY capability (R2-02): schedule `workout_id` on `date_str`
        only if its content in the library still has `expected_digest`
        (`garmin.content_digest`), checked and scheduled in one step. The real
        garminconnect client has no such call, so restoration is disabled
        there (`garmin.can_restore_safely`). Declines with exactly `False`
        (nothing scheduled) - the only answer `garmin.restore_schedule` reads
        as a refusal. Otherwise it goes through `schedule_workout`, so a
        subclass that overrides that still takes effect, and its answer
        (receipt or not) is returned as it is."""
        from runspector import garmin as _garmin
        try:
            now = _garmin.content_digest(self.get_workout_by_id(workout_id))
        except (RuntimeError, ValueError, TypeError):
            return False
        if now != expected_digest:
            return False
        return self.schedule_workout(workout_id, date_str)

    def push_workout_to_device(self, workout_id=None, device_id=None):
        self.data.setdefault("pushed", []).append(int(workout_id))
        return {"status": "ok"}

    def get_scheduled_workouts(self, year, month):
        """The calendar as the mirror sync reads it - includes what was
        scheduled through this double, so a written workout round-trips."""
        items = []
        for sid, s in self.data.get("schedule", {}).items():
            if s["date"].startswith(f"{int(year):04d}-{int(month):02d}"):
                w = self._lib().get(s["workoutId"], {})
                items.append({"id": sid, "itemType": "workout", "date": s["date"],
                              "workoutId": s["workoutId"], "title": w.get("workoutName"),
                              "sportTypeKey": "running"})
        return {"calendarItems": items + list(self.data.get("calendar_extra", []))}
