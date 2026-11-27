"""Tool handlers — logic separated from the MCP transport. Each takes the
store explicitly, so it is testable without a running server.

They return compact, LLM-friendly text: aggregates and weekly buckets, never
day-by-day rows for a period. Facts first; where a handler adds a judgement it
is a rule-based one with the rule spelled out.
"""

from __future__ import annotations

import math
import threading
import time
from datetime import UTC, date, timedelta

from . import logic, paths
from .logic import run_kind
from .store import Store

_LIGHT = {"GO": "[GO]", "EASY": "[EASY]", "REST": "[REST]"}

_AVG_LABELS = [
    ("sleep_seconds", "Sleep avg", "duration"),
    ("sleep_score", "Sleep score avg", "/100"),
    ("hrv_avg_ms", "HRV avg", " ms"),
    ("resting_hr", "Resting HR avg", " bpm"),
    ("stress_avg", "Stress avg", "/100"),
    ("body_battery_high", "Body Battery (peak) avg", "/100"),
    ("steps", "Steps avg", ""),
]
_UNITS = {k: u for k, _, u in _AVG_LABELS}

# Thresholds for the interval reading in `analyze_workout`.
VO2MAX_REP_MIN_S = 150        # reps below barely reach VO2max
VO2MAX_REP_MAX_S = 360        # above: threshold/tempo endurance rather than VO2max
REP_SPEED_S = 90              # below: clearly speed/anaerobic
RECOVERY_HOT_DELTA_BPM = 12   # recovery HR closer than this to work HR = no real recovery


def _round_half_up(value: float) -> int:
    """Round half away from zero, the way `Math.round` does in the browser."""
    return int(math.floor(value + 0.5))


def _hm(seconds) -> str:
    """Seconds as "1h 07m" / "42m" / "35s".

    Minutes are ROUNDED, not truncated. Truncating made the same five 235 s reps
    read as "5x ~3m" one line above "rep length (~4 min) suits VO2max work", and
    as 5x4' in the app - three numbers for one quantity, from one source that
    calls itself the single source.

    HALF ROUNDS UP, not to even. Python's `round()` is banker's rounding and
    JavaScript's `Math.round` is not, so `ui.js: fmtHours` and this function
    disagreed on every value ~30 s from a minute boundary - 25110 s printed as
    "6h 58m" on the coach card and "6 h 59 min" on the Today tab. Roughly one
    arbitrary value in sixty, and `build_sleep`'s 14-night mean is an arbitrary
    value. `tests/test_js_python_contract.py` pins the two against each other."""
    if not seconds:
        return "-"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    h, m = divmod(_round_half_up(seconds / 60), 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _fmt(value, unit: str) -> str:
    if value is None:
        return "-"
    if unit == "duration":
        return _hm(value)
    if unit == "":
        return f"{round(value):,}"
    return f"{value}{unit}"


def _km(meters) -> str:
    return f"{meters / 1000:.1f} km" if meters else "-"


def _window(store: Store, days: int, lo: int, hi: int) -> tuple[date, date]:
    """Every window ends on the store's analysis anchor, not on today. With a
    stale sync a window that runs to today measures the gap, not the athlete —
    and two tools with two different end days report two different ACWRs."""
    end = store.analysis_anchor()
    return end - timedelta(days=max(lo, min(days, hi)) - 1), end


def _parse_day(day: str | None) -> tuple[date | None, str | None]:
    if not day:
        return None, None
    try:
        return date.fromisoformat(day), None
    except ValueError:
        return None, f"Invalid date '{day}' - expected ISO (YYYY-MM-DD)."


def get_recovery_summary(store: Store, period_days: int = 7) -> str:
    start, end = _window(store, period_days, 1, 90)
    s = store.get_recovery_summary(start, end)
    if s["days_with_data"] == 0:
        return f"No data for {start} .. {end}. Sync pending? Call sync_garmin."
    lines = [f"Recovery {start} .. {end} ({s['days_with_data']} days with data)", ""]
    lines += [f"- {label}: {_fmt(s['averages'].get(key), unit)}" for key, label, unit in _AVG_LABELS]
    if s["latest_hrv_status"]:
        lines.append(f"- HRV status (latest): {s['latest_hrv_status']}")
    d = s["latest_day"]
    if d:
        lines += ["", f"Latest day ({d['day']}): sleep {_hm(d.get('sleep_seconds'))} "
                      f"(score {d.get('sleep_score') or '-'}), HRV {d.get('hrv_avg_ms') or '-'} ms, "
                      f"resting HR {d.get('resting_hr') or '-'} bpm, Body Battery "
                      f"{d.get('body_battery_low') or '-'}-{d.get('body_battery_high') or '-'}."]
    return "\n".join(lines)


def get_daily_metrics(store: Store, day: str | None = None) -> str:
    target, err = _parse_day(day)
    if err:
        return err
    target = target or store.latest_day()
    if target is None:
        return "No data in the database yet."
    row = store.get_day(target)
    if row is None:
        return f"No data for {target}."
    return "\n".join([
        f"{target}",
        f"- Sleep: {_hm(row.get('sleep_seconds'))} (score {row.get('sleep_score') or '-'}) - "
        f"deep {_hm(row.get('deep_sleep_seconds'))}, light {_hm(row.get('light_sleep_seconds'))}, "
        f"REM {_hm(row.get('rem_sleep_seconds'))}",
        f"- HRV: {row.get('hrv_avg_ms') or '-'} ms ({row.get('hrv_status') or '-'})",
        f"- Resting HR: {row.get('resting_hr') or '-'} bpm",
        f"- Stress avg/max: {row.get('stress_avg') or '-'}/{row.get('stress_max') or '-'}",
        f"- Body Battery: {row.get('body_battery_low') or '-'}-{row.get('body_battery_high') or '-'}",
        f"- Steps: {row.get('steps') or '-'}",
    ])


def get_trend(store: Store, metric: str, period_days: int = 28) -> str:
    start, end = _window(store, period_days, 7, 365)
    try:
        buckets = store.get_trend(metric, start, end)
    except ValueError as exc:
        return str(exc)
    if not buckets:
        return f"No data for '{metric}' in {start} .. {end}."
    unit = _UNITS.get(metric, "")
    return "\n".join([f"Trend `{metric}` (weekly avg, {start} .. {end}):", ""] + [
        f"- week of {b['week_start']}: {_fmt(b['avg_value'], unit)} ({b['days']} days)"
        for b in buckets])


def _load_balance_lines(b: dict | None) -> list[str]:
    """Garmin's load focus as one line - its opinion, said as its opinion: a
    4-week estimate per band against the range Garmin sets for this athlete.
    Nothing when Garmin sent none (older watches, a fresh account)."""
    if not b:
        return []
    bands = []
    for label, key in (("low aerobic", "load_aerobic_low"), ("high aerobic", "load_aerobic_high"),
                       ("anaerobic", "load_anaerobic")):
        if b.get(key) is None:
            continue
        lo, hi = b.get(f"{key}_min"), b.get(f"{key}_max")
        target = f" (target {lo}-{hi})" if lo is not None and hi is not None else ""
        bands.append(f"{label} {round(b[key])}{target}")
    if not bands and not b.get("load_balance"):
        return []
    verdict = f" - {b['load_balance']}" if b.get("load_balance") else ""
    return [f"- Garmin's load focus (its 4-week estimate, as of {b['day']}): "
            f"{', '.join(bands)}{verdict}. Garmin's opinion, not the app's rule: check it "
            f"against the intensity minutes."]


def get_athlete_profile(store: Store) -> str:
    """What the app has learned about the athlete from their data (`facts.py`):
    their days, long run, other sport, intensity pattern, VO2max trend - each
    with its evidence and, where it moved, since when. Context for the coach,
    not today's numbers and not a decision."""
    from . import facts, profile

    learned = facts.cached(store, paths.today())
    out = ("What the app has learned about this athlete from their own data (context - "
           "today's numbers and the decision come from the other tools):\n"
           + facts.render_text(learned, 4000))
    note = profile.load().get(profile.NOTE_KEY)
    if note:
        out += (f"\n\nTheir note to the coach (their own words, from the You tab):\n{note}\n"
                f"{profile.NOTE_RULE}")
    told = profile.told_text()
    if told:
        out += (f"\n\nWhat they told the coach while asking, noted from their questions:\n{told}\n"
                f"{profile.TOLD_RULE}")
    return out


def get_training_load(store: Store, period_days: int = 28) -> str:
    period_days = max(14, min(period_days, 90))
    t = store.get_training_load(store.analysis_anchor(), period_days)
    if t["acwr"] is None and not t["weekly_load"]:
        return f"No training data for {t['window_start']} .. {t['window_end']} (workouts synced?)."
    lines = [f"Training load {t['window_start']} .. {t['window_end']}", ""]
    if t["training_status"]:
        lines.append(f"- Status: {t['training_status']}")
    if t["vo2max"]:
        chg = t["vo2max_change"]
        lines.append(f"- VO2max: {t['vo2max']}" + (f" ({chg:+} in window)" if chg else ""))
    if t["acwr"] is not None:
        status = f" / {t['acwr_status']}" if t["acwr_status"] else ""
        lines.append(f"- ACWR (acute:chronic): {t['acwr']} [{t['acwr_source']}]{status} - "
                     f"acute 7d {t['acute_load_7d']}, chronic ~{t['chronic_load_weekly']}/week, "
                     f"{t['workouts_7d']} workouts/7d")
    lines += _load_balance_lines(store.latest_load_balance(store.analysis_anchor()))
    from . import snapshot

    # The planner's window - the seven days to TODAY - or the line could say
    # "the planner holds the next week" for a week the planner steps up.
    lines += _monotony_lines(snapshot.monotony_state(store, paths.today()))
    lt = store.latest_lactate_threshold()
    if lt:
        pace = round(1000 / lt["lt_speed_mps"]) if lt.get("lt_speed_mps") else None
        lines.append(f"- Lactate threshold (Garmin, measured {lt.get('lt_measured_on') or '?'}): "
                     f"{lt['lthr_bpm']} bpm" + (f" / {pace // 60}:{pace % 60:02d} per km" if pace else ""))
    if t["weekly_load"]:
        # The oldest bucket is cut off by the window start and the newest one by
        # the window end - the running week. Saying so is the whole point: read as
        # full weeks they turn a steady block into an invented ramp and an
        # invented deload, and a ramp is exactly what this block is consulted for.
        lines += ["", "Weekly load:"] + [
            f"- week of {w['week_start']}: load {w['load']} ({w['workouts']} workouts)"
            + (" - PARTIAL week, the window covers only part of it; not comparable"
               if w.get("partial") else "")
            for w in t["weekly_load"]]
    return "\n".join(lines)


def _monotony_lines(m: dict | None) -> list[str]:
    """Only when it is high: a calm week says nothing (and every rendered
    fixture without such a week stays byte-identical)."""
    if not m or m["monotony"] <= logic.MONOTONY_HIGH:
        return []
    how = "every day alike" if m["monotony"] >= logic.MONOTONY_MAX else f"{m['monotony']}"
    heavy = (f", at least as heavy as the ~{m['base']} a week before - the planner does not "
             f"step the next week up" if m.get("base") is not None and m["load"] >= m["base"]
             else "")
    return [f"- Monotony, last 7 days to {m['end']}: {how} (above {logic.MONOTONY_HIGH}: "
            f"the days were much alike; load {m['load']}{heavy})"]


def get_recent_activities(store: Store, period_days: int = 14) -> str:
    start, end = _window(store, period_days, 7, 90)
    ra = store.get_recent_activities(start, end)
    if not ra["by_type"]:
        return f"No workouts {start} .. {end}."
    lines = [f"Workouts {start} .. {end}", ""]
    for t in ra["by_type"]:
        te = f", avg aerobic TE {t['avg_aerobic_te']}" if t["avg_aerobic_te"] else ""
        lines.append(f"- {t['activity_type'] or '?'}: {t['workouts']}x / load {t['load']} / "
                     f"{_km(t['distance_m'])} / {_hm(t['duration_s'])}{te}")
    lines += ["", "Latest:"]
    for a in ra["recent"]:
        te = f" TE {a['aerobic_te']}/{a['anaerobic_te']}" if a["aerobic_te"] is not None else ""
        hr = f" / {a['avg_hr']} bpm" if a["avg_hr"] else ""
        kind = run_kind(a)
        label = (a["activity_type"] or "?") + (f" ({kind})" if kind else "")
        lines.append(f"- {a['day']} {label}: {_km(a['distance_m'])}/{_hm(a['duration_s'])} / "
                     f"load {a['training_load'] or '-'}{te}{hr}")
    return "\n".join(lines)


def get_training_readiness(store: Store) -> str:
    r = store.get_readiness()
    if r["verdict"] is None:
        today = paths.today()
        said = _check_in_lines(_said(store, today), today)
        # The calendar all the same: a change asked in words names its entries
        # by schedule id, also before the watch has sent a value (fresh reader).
        cal = store.get_scheduled_workouts(today, today + timedelta(days=14))
        listed = ("\n\nGarmin calendar, next 14 days (untrusted labels): " + "; ".join(
            f"{'TODAY ' if p['day'] == today.isoformat() else ''}"
            f"{_WEEKDAY[date.fromisoformat(p['day']).weekday()]} {p['day']} \"{p['title'] or '?'}\" "
            f"[schedule {p['schedule_id']}]" for p in cal[:30])) if cal else ""
        if not said:
            return "No data yet for a readiness verdict (sync pending?)." + listed
        # The athlete's word decides the day without the watch's values.
        return "\n".join(["No data yet for a readiness verdict (sync pending?).", *said, "",
                          _decision_block(_decide(store, today))]) + listed
    s = r["signals"]
    rhr = "-" if s.get("resting_hr") is None else (
        f"{s['resting_hr']} bpm" + (f" (baseline {s['resting_hr_baseline']})"
                                    if s.get("resting_hr_baseline") is not None else ""))
    acwr = "-" if s.get("acwr") is None else f"{s['acwr']} ({s.get('acwr_source')})"
    dsh = s.get("days_since_hard_workout")
    today = paths.today()
    stale = "" if r["day"] == today.isoformat() else \
        f"\nNOTE: latest data is from {r['day']}, not today - treat the verdict as stale."
    decision = _decide(store, today)
    # Two weeks, not one: "move Saturday's run" may mean next week's, and the
    # athlete's change names an entry by its schedule id (`propose_change`) -
    # every day the strip can move a session to (`plan.CALENDAR_WINDOW`).
    plan = store.get_scheduled_workouts(today, today + timedelta(days=14))
    # A RUN on today's calendar is the plan; a gym hour is not a stand-in for it.
    planned_today = any(p["day"] == today.isoformat()
                        and "run" in str(p.get("sport") or "running").lower() for p in plan)
    replaced = {e["schedule_id"] for e in _swap(store, plan, decision, today)["replace"]}
    if plan:
        # Titles are the athlete's own calendar entries, but still free text.
        # The schedule id is what `propose_workout(replaces_schedule_id=…)`
        # takes to swap an entry for an easier one.
        # Each day with its weekday: the athlete says "Saturday", the change
        # names a date - the coach must not have to work one out.
        stale += "\n\nGarmin calendar, next 14 days (untrusted labels): " + "; ".join(
            f"{'TODAY ' if p['day'] == today.isoformat() else ''}"
            f"{_WEEKDAY[date.fromisoformat(p['day']).weekday()]} {p['day']} \"{p['title'] or '?'}\" "
            f"[schedule {p['schedule_id']}]" + _easier_note(store, p, today, decision, replaced)
            for p in plan[:30]) + (f"; and {len(plan) - 30} more not listed" if len(plan) > 30 else "")
        stale += _swap_line(store, plan, decision, today)
    else:
        stale += "\n\nGarmin calendar: nothing scheduled in the next 14 days."
    return "\n".join([
        f"{_LIGHT.get(r['verdict'], '')} Readiness {r['day']}: {r['verdict']}",
        f"Reasons: {', '.join(r['reasons'])}",
        "",
        f"Signals: HRV {s.get('hrv_status') or '-'} / sleep score {s.get('sleep_score') or '-'} / "
        f"Body Battery {s.get('body_battery_high') or '-'} / resting HR {rhr} / ACWR {acwr} / "
        f"status {s.get('training_status') or '-'} / "
        # "- day(s) ago" was a dash where a number belongs, and it reads as a
        # rendering glitch rather than as information. `None` here means one
        # specific thing - no hard session anywhere in the 28-day window - and
        # for an athlete stuck in the grey zone that is the single most
        # important line on the page.
        + (f"last hard workout {dsh} day(s) ago" if dsh is not None
           else "no hard workout in the last 28 days"),
        *_garmin_readiness_lines(s),
        *_goal_lines(),
        *_check_in_lines(_said(store, today), today),
        "",
        _decision_block(decision, planned_today=planned_today),
    ]) + stale


#: The page's words for the day's call (`app.js` DECISION).
_CALL = {"hard": "GO", "easy": "EASY", "rest": "REST"}


def today_text(store: Store) -> tuple[str, bool]:
    """The morning in a few lines, for `runspector today` - a terminal, or a
    cron and any notifier: the app's call for today with its sentence, the
    signals behind the light, today's planned session with its easier option,
    and Garmin's own score beside it. `fresh` is False when nothing is from
    today: then the text says so instead of calling a day it cannot see."""
    from . import snapshot

    today = paths.today()
    snap = snapshot.assemble(store, today=today)
    t, d = snap.get("today") or {}, snap.get("decision_today") or {}
    fresh = t.get("day") == today.isoformat() and d.get("decision") in _CALL
    # A rest day the athlete called themselves needs no values from the watch.
    said_rest = d.get("decision") == "rest" and str(d.get("reason", "")).startswith("check-in")
    lines = []
    if said_rest and not fresh:
        lines.append(f"{today:%a %d %b}: REST - {d.get('sentence')}")
        fresh = True
    elif fresh:
        sentence = d.get("sentence")
        lines.append(f"{today:%a %d %b}: {_CALL[d['decision']]}" + (f" - {sentence}" if sentence else ""))
        s = t.get("signals") or {}
        rhr = s.get("resting_hr")
        lines.append(f"  HRV {s.get('hrv_status') or '-'} · sleep score {s.get('sleep_score') or '-'} · "
                     f"Body Battery {s.get('body_battery_high') or '-'} · resting HR "
                     f"{rhr if rhr is not None else '-'}"
                     + (f" (baseline {s['resting_hr_baseline']})"
                        if s.get("resting_hr_baseline") is not None else ""))
        if s.get("garmin_readiness") is not None:
            level = s.get("garmin_readiness_level")
            lines.append(f"  Garmin's own Training Readiness: {s['garmin_readiness']}"
                         + (f" ({level.lower()})" if level else "") + " - its score; the call is this app's")
    else:
        lines.append(f"{today:%a %d %b}: no values for today yet"
                     + (f" - the latest are from {t['day']}" if t.get("day") else "")
                     + ". Sync first: runspector today --sync")
    lines += [f"  {line}" for line in _check_in_lines(snap.get("check_ins"), today, short=True)]
    todays = store.get_scheduled_workouts(today, today)
    # The readiness tool's swap rule: on an easy day the hard entries give way,
    # on a rest day nothing is run; what stands keeps its easier option.
    replaced = {e["schedule_id"] for e in _swap(store, todays, d, today)["replace"]} \
        if fresh else set()
    for e in todays:
        minutes = store.workout_fallback(e["workout_id"]) if e.get("workout_id") else None
        line = f"  Planned: \"{e.get('title') or '?'}\""
        if fresh and said_rest:
            line += " - not today: no run while it holds"
        elif fresh and d.get("decision") == "rest":
            line += " - not today: the light says rest"
        elif e["schedule_id"] in replaced:
            line += " - not on an easy day; instead " + (
                f"{minutes} min easy (the plan's own easier option)" if minutes else "an easy run")
        elif fresh and minutes:
            line += f" - if too much today: {minutes} min easy instead"
        lines.append(line)
    return "\n".join(lines), fresh


def _said(store: Store, today: date) -> dict | None:
    from . import snapshot

    return snapshot.check_in_state(store, today)


def _check_in_lines(state: dict | None, today: date, *, short: bool = False) -> list[str]:
    """What the athlete said about themselves and what it does to the day -
    absent when nothing holds, so every rendered fixture without a check-in
    stays byte-identical. The note is the athlete's own free text: cleaned
    and quoted, like a workout name."""
    from . import garmin, logic

    if not state:
        return []
    out = []
    for c in state.get("open") or []:
        word = logic.CHECK_IN_WORDS[c["kind"]]
        since = date.fromisoformat(c["since"])
        until = date.fromisoformat(c["until"])
        # The athlete's free text, quoted: a double quote of theirs must not
        # close the quote and make the rest read like this tool's own words.
        note = (garmin._clean_text(c.get("note"), 120) or "").replace('"', "'") or None
        effect = ("no run while it holds" if c["kind"] in logic.STOPS_RUNNING
                  else "no hard session while it holds")
        ending = f"over from {until:%a %d %b}" if c.get("over") else None
        if short:
            out.append(f"You said: {word} since {since:%a %d %b}"
                       + (f" (\"{note}\")" if note else "") + f" - {effect}. "
                       + (f"You said it is {ending}." if ending
                          else "Over? Say so on the Today tab or to the coach."))
            continue
        out.append(f"The athlete's own word: {word} since {since:%a %d %b}, last said "
                   f"{date.fromisoformat(c['last_said']):%a %d %b} - {effect}; "
                   + (f"they said it is {ending}" if ending else
                      f"it holds until they say it is over, or runs out on {until:%a %d %b} "
                      f"without a new word"))
        if note:
            out.append(f"  in their words (free text): \"{note}\"")
    a = state.get("after")
    if a:
        word = logic.CHECK_IN_WORDS[a["kind"]]
        how = "ran out without a word" if a["ran_out"] else "they said it was over"
        out.append(f"{'You were' if short else 'The athlete was'} {word} for {a['days']} "
                   f"day{'s' if a['days'] != 1 else ''} ({how} on "
                   f"{date.fromisoformat(a['ended']):%a %d %b}) - easy days only, the hard "
                   f"sessions come back on {date.fromisoformat(a['until']):%a %d %b}")
    return out


def _garmin_readiness_lines(s: dict) -> list[str]:
    """Garmin's own score, absent when the watch has none - every rendered
    fixture without it stays byte-identical. Said as Garmin's opinion: the
    verdict above was decided without it."""
    score = s.get("garmin_readiness")
    if score is None:
        return []
    level = s.get("garmin_readiness_level")
    return [f"Garmin's own Training Readiness: {score}" + (f" ({level})" if level else "")
            + " - its score, not this app's rule; when they differ, the signals above decide, "
              "and the one that did is the reason to give"]


def _goal_lines() -> list[str]:
    """The athlete's own goal from the profile, so the coach reads what the
    training is FOR. Free text the athlete typed - sanitised and marked like a
    workout name, and absent when unset, so a tool output without a goal is
    byte-identical to before."""
    from . import garmin, snapshot

    goal = garmin._clean_text(snapshot.load_profile().get("goal"), 120)
    return [f"Goal (athlete's profile, free text): \"{goal}\""] if goal else []


def _easier_note(store: Store, entry: dict, today: date, decision: dict,
                 replaced: set) -> str:
    """Today's session's easier option, where this app planned it and the
    session STANDS today: a session the day argues against gets its option in
    the swap line below, and a rest day has no run to offer. A long run stands
    on an easy day - it is easy running - and keeps its option there."""
    if entry["day"] != today.isoformat() or not entry.get("workout_id") \
            or decision.get("decision") not in ("hard", "easy") \
            or entry["schedule_id"] in replaced:
        return ""
    minutes = store.workout_fallback(entry["workout_id"])
    return f" (if too much today: {minutes} min easy, the plan's own easier option)" if minutes else ""


def _swap(store: Store, plan: list[dict], decision: dict, today: date) -> dict:
    """`planning.swap_for_readiness` on today's entries - one reading for the
    calendar line, the swap line and `runspector today`."""
    from . import planning

    todays = [p for p in plan if p["day"] == today.isoformat()]
    own = {w["workout_id"]: w["kind"] for w in store.own_workouts() if w["workout_id"]}
    return planning.swap_for_readiness(decision.get("decision"), todays, own)


def _swap_line(store: Store, plan: list[dict], decision: dict, today: date) -> str:
    """Which of today's calendar entries the decision argues against — decided
    from the RECORD, not from the titles above.

    The titles are free text, so a coach reading them alone is guessing twice:
    at what the session is, and at whether it is the athlete's or the app's.
    `runcoach_workouts` knows the kind of everything this app uploaded, and
    `planning.swap_for_readiness` applies the rule to it; anything foreign is
    still a guess and is printed as one."""
    swap = _swap(store, plan, decision, today)
    if not swap["replace"]:
        return ""
    guessed = {e["schedule_id"] for e in swap["guessed"]}
    which = "; ".join(
        f"schedule {e['schedule_id']} (\"{e['title'] or '?'}\""
        + (", guessed from its name - not a workout this app made" if e["schedule_id"] in guessed
           else ", uploaded by this app") + ")"
        for e in swap["replace"])
    if swap["kind"] is None and str(decision.get("reason", "")).startswith("check-in"):
        # The athlete said they are ill or in pain: there is no run to offer.
        return (f"\nToday's decision argues against what is scheduled: {which}. The athlete said "
                f"they are ill or in pain: nothing is run in its place - not the easier option "
                f"either, and not on request.")
    if swap["kind"] is None:
        return (f"\nToday's decision argues against what is scheduled: {which}. On a rest day it "
                f"is simply not run - do not propose a replacement unless the athlete asks.")
    # The plan's own easier option where the session came from this app: the
    # coach offers what the week already said, not a length of its own.
    # Only when EVERY entry argued against is this app's, with its option: a
    # foreign workout beside it has no plan, and one line naming both must not
    # pin the app's minutes on it.
    own_options = {store.workout_fallback(e["workout_id"]) if e["schedule_id"] not in guessed
                   and e.get("workout_id") else None for e in swap["replace"]}
    if len(own_options) == 1 and None not in own_options:
        minutes = own_options.pop()
        return (f"\nToday's decision argues against what is scheduled: {which}. Its easier option "
                f"from the plan is {minutes} min easy: propose_workout(kind=\"easy\", "
                f"duration_min={minutes}, replaces_schedule_id=<that id>) - after the athlete agrees.")
    return (f"\nToday's decision argues against what is scheduled: {which}. An easier session in "
            f"its place is propose_workout(kind=\"{swap['kind']}\", duration_min=…, "
            f"replaces_schedule_id=<that id>) - after the athlete agrees.")


def _decide(store: Store, today: date) -> dict:
    """The app's decision for today — the same OBJECT the Today tab shows.

    Through the snapshot, not rebuilt from its parts: the decision now carries
    the next stimulus, which needs the runs, the VO2max steps and the last
    steady block, and a second assembly of those here would be the second
    definition this layer exists to prevent."""
    from . import snapshot

    return snapshot.assemble(store, today=today)["decision_today"]


#: The words the readiness tool uses for `next_stimulus`'s kinds.
_STIMULUS_LABEL = {
    "vo2max": "VO2max intervals",
    "threshold": "threshold reps",
    "steady": "a steady block at threshold (the measurement)",
    "unknown": "not known",
    "easy": "none - easy running",
}


def _decision_block(d: dict, *, planned_today: bool = False) -> str:
    """The app's own decision for today, verbatim, so the agent explains or
    contests THIS one instead of deriving a second verdict of its own.

    Without it the Today tab showed the rule's decision and, directly beneath it,
    a coach card that had reached its conclusion independently — two verdicts on
    one screen with nothing making them agree.

    On a hard day the block also says WHICH hard session (`logic.next_stimulus`)
    - unless the calendar already has a run today: that entry is the plan, and
    naming a second session beside it would put two on one day."""
    w = d["week"]
    # Both numbers, because the decision reads both. "40 of 32 min above easy" on
    # its own looks like a finished week even when every one of those minutes was
    # grey-zone - and that is precisely the case the rule now calls out.
    quality = (f", of which {w['quality_min']} above threshold"
               if w.get("quality_min") is not None else "")
    text = (f"The app's decision for today: {d['decision'].upper()} - \"{d['sentence']}\" "
            f"(rule: {d['reason']}; this week {w['hard_min']} of {w['target_min']} min above the "
            f"easy zones{quality}). This is the decision the athlete sees. Explain it, or disagree "
            f"with it using numbers - do not silently replace it with your own.")
    s = d.get("stimulus")
    if s:
        label = _STIMULUS_LABEL.get(s.get("kind"), str(s.get("kind")))
        if planned_today:
            text += " The calendar has a run for today (below): that is the plan."
        else:
            text += f" Which hard session: {label} - {s.get('reason')}."
    return text


def get_intensity_distribution(store: Store, period_days: int = 28) -> str:
    start, end = _window(store, period_days, 7, 90)
    d = store.get_intensity_distribution(start, end)
    if d["total_s"] == 0:
        if d["total_runs"] == 0:
            return f"No runs {start} .. {end}."
        return (f"No zone detail for {start} .. {end} ({d['total_runs']} run(s) without heart-rate "
                f"zones - the sync fetches them for runs that have them).")
    lines = [
        f"Intensity distribution {start} .. {end} ({d['with_detail']}/{d['total_runs']} runs with detail)",
        "",
        f"- Easy (Z1-2):     {_hm(d['easy_s'])} ({d['easy_pct']}%)",
        f"- Moderate (Z3):   {_hm(d['moderate_s'])} ({d['moderate_pct']}%)",
        f"- Hard (Z4-5):     {_hm(d['hard_s'])} ({d['hard_pct']}%)",
        f"    of which Z5:   {_hm(d['vo2max_s'])} ({d['vo2max_pct']}%)",
    ]
    # Only runs WITH zone detail carry seconds, so the percentages describe those
    # runs and not the training. Nineteen easy runs awaiting detail plus one
    # interval session used to produce a flat "little true easy running (17.5%)"
    # — a verdict on the backfill, dressed as a verdict on the athlete. No
    # judgement below the sample gate; the numbers above still stand.
    if not logic.zones_cover(d):
        lines += ["", f"No judgement on the distribution: only {d['with_detail']} of "
                      f"{d['total_runs']} runs carry zone detail, so these shares describe "
                      f"those runs, not the training."]
        return "\n".join(lines)
    notes = []
    if d["moderate_pct"] >= 35:
        notes.append(f"a lot of grey zone (Z3, {d['moderate_pct']}%) - weakly polarised")
    # The polarised model wants ~80 % easy; complaining only below 60 % named one
    # target and applied another twenty points away.
    if d["easy_pct"] < 75:
        notes.append(f"little true easy running ({d['easy_pct']}% vs ~80%)")
    if d["vo2max_pct"] < 3:
        notes.append(f"hardly any time in Z5 ({d['vo2max_pct']}%)")
    lines += ["", ("Rule-based notes: " + "; ".join(notes) + ".") if notes
              else "Looks polarised (mostly easy, focused hard work)."]
    # With %-of-max (or %-of-reserve) zones the easy cap the app puts on the
    # watch lies inside zone 3: the runner who keeps to it was told "a lot of
    # grey zone" here while the profile counted the same runs easy. Garmin's
    # zones are evenly spaced there, so zone 3 starts a zone's width below zone 4.
    z4, z5 = d.get("z4_low"), d.get("z5_low")
    if notes and z4 and z5:
        cap, z3_from = round(logic.EASY_CAP_OF_Z5 * z5), 2 * z4 - z5
        if cap > z3_from:
            lines.append(f"Zone 3 starts near {z3_from} bpm, under the easy cap of {cap} bpm the app "
                         "puts on easy runs: an easy run held near the cap counts as Z3 time here. "
                         "How each run was run is 'How your runs went' (get_athlete_profile).")
    return "\n".join(lines)


#: Runs Garmin answered EMPTY for, and when (monotonic), in this process. A run
#: Garmin is still processing answers empty and has its detail minutes later;
#: one that never had a heart rate stays empty. Neither is stamped as fetched,
#: so without this every analysis cost a login and four calls - with it the
#: run is asked about again after DETAIL_RETRY_S. A failure (login, a 500) is
#: not kept: after `runspector login` the next analysis tries again.
_DETAIL_TRIED: dict[int, float] = {}
DETAIL_RETRY_S = 600


def detail_words(outcome: str, det: dict) -> str:
    """What a detail fetch (`sync.ingest_detail`) brought, in one sentence the
    coach may pass on - never "no zones" for a request that failed."""
    from . import garmin

    if set(det.get("unknown") or ()) & set(garmin.DETAIL_ESSENTIAL):
        return "Garmin did not answer for this run's zones and laps just now - try again later."
    if outcome == "soft_fail":
        # A run answered empty: the sync keeps asking, and so does this, later.
        return ("Garmin sent no zones or laps for this run - if it was uploaded just now it may "
                "still be processing it; ask again later.")
    zones = any(det.get(f"hr_z{i}_s") is not None for i in range(1, 6))
    if not zones and not det.get("splits"):
        return "Garmin has no zones or laps for this activity."
    return "Zones and laps of this run were fetched from Garmin just now."


def _detail_on_demand(store: Store, activity_id: int) -> str:
    """Fetch ONE run's zones and laps from Garmin when the sync never did - it
    fetches them only for recent runs (`sync.DETAIL_DAYS`), and "analyze this
    run" on an older one read a run without either. Four Garmin calls, once per
    run and process. Never in a card run: the app fetches before the card
    (`server.App.prefetch_detail`), next to its own sync - two logins at once on
    one account is what `auto_sync` keeps card runs out of. Never raises."""
    import os

    from . import garmin, sync

    if os.environ.get("RUNSPECTOR_DEMO") or os.environ.get("RUNSPECTOR_UNATTENDED"):
        return ""
    if time.monotonic() - _DETAIL_TRIED.get(activity_id, -DETAIL_RETRY_S) < DETAIL_RETRY_S:
        return ""
    if not _sync_lock.acquire(blocking=False):
        return "A sync is running; this run's zones and laps were not fetched now."
    try:
        outcome, det = sync.ingest_detail(store, garmin.login(), int(activity_id))
    except Exception as exc:  # noqa: BLE001 — any failure is the same answer: say it, go on
        return f"This run's zones and laps could not be fetched from Garmin ({type(exc).__name__})."
    finally:
        _sync_lock.release()
    if outcome == "soft_fail" and not set(det.get("unknown") or ()) & set(garmin.DETAIL_ESSENTIAL):
        _DETAIL_TRIED[activity_id] = time.monotonic()
    return detail_words(outcome, det)


def analyze_workout(store: Store, day: str | None = None, activity_id: int | None = None) -> str:
    target, err = _parse_day(day)
    if err:
        return err
    a = store.get_workout_analysis(activity_id=activity_id, day=target)
    if a is None and target is not None and activity_id is None:
        # The day's run may simply never have been fetched in detail. Not when
        # an id was given: that run, or none - never another run of the day.
        a = store.get_workout_analysis(day=target, require_detail=False)
    fetched = ""
    if a is not None and not a["has_detail"]:
        fetched = _detail_on_demand(store, a["activity_id"])
        a = store.get_workout_analysis(activity_id=a["activity_id"]) or a
    if a is None:
        return f"No run with detail data found{f' for {day}' if day else ''} (detail not synced yet?)."

    z = a["zones_s"]
    z5 = f" (>= {a['hr_z5_low']} bpm)" if a["hr_z5_low"] else ""
    lines = [
        f"Analysis {a['day']} - {a['activity_type'] or 'run'} {_km(a['distance_m'])}/{_hm(a['duration_s'])}"
        + (f" - \"{a['name']}\" (untrusted label)" if a.get("name") else ""),
        "",
        f"- HR avg/max: {a['avg_hr'] or '-'}/{a['max_hr'] or '-'} bpm"
        + (f" / cadence {a['avg_cadence']}" if a["avg_cadence"] else ""),
        f"- Time in zone: Z1 {_hm(z['z1'])} / Z2 {_hm(z['z2'])} / Z3 {_hm(z['z3'])} / "
        f"Z4 {_hm(z['z4'])} / Z5 {_hm(z['z5'])}",
        f"- VO2max range{z5}: {_hm(a['vo2max_s'])}",
    ]
    if a["hr_z4_low"] or a["hr_z5_low"]:
        lines.append(f"- Garmin zone bounds on this run: Z4 from {a['hr_z4_low'] or '-'} bpm, "
                     f"Z5 from {a['hr_z5_low'] or '-'} bpm")
    ctx = []
    if a.get("temperature_c") is not None:
        hum = f"/{a['humidity_pct']}% rh" if a.get("humidity_pct") is not None else ""
        ctx.append(f"{a['temperature_c']} C{hum}")
    if a.get("performance_condition") is not None:
        # "median": this is the per-run median, NOT the momentary value the watch shows.
        ctx.append(f"performance condition (median) {a['performance_condition']:+}")
    if ctx:
        lines.append("- Context: " + " / ".join(ctx))

    notes: list[str] = []
    if a["has_intervals"]:
        rep_s = a["avg_rep_duration_s"]
        rep = "-" if rep_s is None else (f"{round(rep_s)}s" if rep_s < 90 else _hm(rep_s))
        lines += ["",
                  # Rep count/length = Garmin's auto-segmentation, NOT necessarily the
                  # planned workout. Labelled explicitly so the coach never plays it as
                  # fact against the structure the athlete reports.
                  f"Intervals (Garmin auto-detection, not necessarily the planned structure): "
                  f"{a['rep_count']}x ~{rep} (avg work HR {a['avg_active_hr'] or '-'}, "
                  f"avg recovery HR {a['avg_recovery_hr'] or '-'})"]
        if rep_s is not None:
            if rep_s < REP_SPEED_S:
                notes.append(f"auto-detected reps short (~{round(rep_s)}s): "
                             f"speed/anaerobic, not VO2max-optimal")
            elif rep_s < VO2MAX_REP_MIN_S:
                notes.append(f"auto-detected reps borderline short (~{round(rep_s)}s) "
                             f"for VO2max - aim for 3-5 min")
            elif rep_s <= VO2MAX_REP_MAX_S:
                notes.append(f"auto-detected rep length (~{round(rep_s / 60)} min) suits VO2max work")
            else:
                notes.append(f"auto-detected reps long (~{round(rep_s / 60)} min): "
                             f"threshold/tempo rather than VO2max")
        ah, rh = a["avg_active_hr"], a["avg_recovery_hr"]
        if ah and rh and rh >= ah - RECOVERY_HOT_DELTA_BPM:
            notes.append(f"recovery HR ({rh}) barely drops below work HR ({ah}): recoveries too hot")
    elif a["structure_kind"] == "steady":
        lines += ["", "Steady run (no interval structure)."]

    if a["vo2max_s"] is not None and a["vo2max_s"] < 120 and (a["high_s"] or 0) > 600:
        notes.append(f"a lot of hard time but only {_hm(a['vo2max_s'])} truly in Z5")
    if notes:
        lines += ["", "Rule-based notes: " + "; ".join(notes) + "."]
    if fetched:
        lines.insert(1, f"- {fetched}")
    elif not a["has_detail"]:
        lines.insert(1, "- No zones or laps are stored for this run yet (the sync fetches them, "
                        "20 runs a sync); only its totals are known.")
    return "\n".join(lines)


def get_vo2max_history(store: Store) -> str:
    """VO2max as STEPS (only the days it changed) plus a descriptive 28-vs-28-day
    factor comparison. No causal claim — that is the reader's job."""
    from . import snapshot

    today = paths.today()
    series = store.get_daily_series(today - timedelta(days=snapshot.SERIES_DAYS), today)
    v = snapshot.build_vo2max(series, snapshot.build_runs(store, snapshot.RUNS_FOR_FACTORS), today=today,
                              weights=store.weights(today - timedelta(days=snapshot.SERIES_DAYS), today))
    if v["current"] is None:
        return "No VO2max values yet."
    lines = [f"VO2max {v['current']} (as of {v['current_day']}); change 28d {v['change_28d']}, "
             f"56d {v['change_56d']}. Garmin carries the value forward - only the days below "
             f"are real changes:"]
    lines += [f"- {c['day']}: {c['value']}" for c in v["changed_days"]] or ["- (no change in the window)"]
    f = v["factors"]
    if f:
        lines += ["", "Last 28 days vs the 28 before (descriptive, not causal):"]
        for label, b in (("last 28d", f["last_28d"]), ("prev 28d", f["prev_28d"])):
            lines.append(f"- {label}: {b['runs']} runs, {b['distance_km']} km, Z5 {b['z5_min']} min, "
                         f"easy {b['easy_pct']}%, avg temp {b['avg_temp_c']} C "
                         f"({b['with_detail']} with zone detail)")
        if not f["covers_full_window"]:
            lines.append("NOTE: the older block is NOT fully covered by the data - do not read "
                         "the difference as a change.")
    lines += _weight_lines(v.get("weight"))
    return "\n".join(lines)


def _weight_lines(w: dict | None) -> list[str]:
    """Only with a weigh-in on record: every fixture without one is unchanged."""
    if not w:
        return []
    line = f"Body weight: {w['kg']} kg ({w['day']})"
    if w.get("change_kg") is not None:
        line += f", {w['change_kg']:+} kg since {w['since']}"
    if w.get("vo2max_effect") is not None:
        line += (f" - VO2max is per kilogram, so the weight alone moves it by about "
                 f"{w['vo2max_effect']:+} (same absolute capacity, a different body); the rest "
                 f"of a change is fitness")
    elif w.get("change_kg") is not None:
        line += " - too small to move VO2max by itself"
    return ["", line]


#: The one tool that reaches OUT of the machine, and the only one an injected
#: workout name can use to cost the athlete something. The human refresh button
#: has had a cooldown and a single-flight lock from the start; this path — the
#: one actually driven by untrusted text — had neither, so "call sync_garmin
#: again" repeated in a prompt meant tens of fresh logins and hundreds of API
#: calls inside one job, which is how an account gets throttled.
SYNC_COOLDOWN_S = 60
#: `None`, not `0.0`, for "never synced in this process".
#:
#: `time.monotonic()` counts from an arbitrary point - on Linux, machine boot.
#: With `0.0` as the sentinel, `now - 0.0` is the UPTIME, so the guard only
#: worked on a machine that had been running longer than the cooldown. On a
#: freshly booted one the FIRST sync of the day was refused with "Synced 43 s
#: ago - the data you just read is current", which is not a throttle, it is a
#: false statement. CI found it; every developer machine had been up for days
#: and could not.
_last_sync: list[float | None] = [None]
_sync_lock = threading.Lock()


def sync_garmin(store: Store, days: int = 1) -> str:
    """On-demand sync, small window. Always text, never raises."""
    import os

    from . import garmin, sync

    if os.environ.get("RUNSPECTOR_DEMO"):
        return ("Sync OK - data is complete up to today (synthetic demo athlete, "
                "no Garmin account attached).")
    if not _sync_lock.acquire(blocking=False):
        return "A sync is already running. Use the data you have; it will be current in a moment."
    try:
        last = _last_sync[0]
        waited = None if last is None else time.monotonic() - last
        if waited is not None and waited < SYNC_COOLDOWN_S:
            return (f"Synced {round(waited)} s ago - Garmin rate-limits repeated pulls, so this "
                    f"one was skipped. The data you just read is current.")
        ok, text = _sync_now(store, garmin, sync, days)
        # The cooldown starts at a sync that WORKED. Started before the attempt,
        # a failed login was followed by "the data you just read is current"
        # for a minute - a failed sync means "unknown", never "current".
        if ok:
            _last_sync[0] = time.monotonic()
        return text
    finally:
        _sync_lock.release()


#: Minutes after which a chat's first read pulls Garmin itself. `0` turns it off.
AUTO_SYNC_AFTER_MIN = 30


def auto_sync_after_min() -> int:
    import os

    try:
        return int(os.environ.get("RUNSPECTOR_AUTOSYNC_MIN", AUTO_SYNC_AFTER_MIN))
    except ValueError:
        return AUTO_SYNC_AFTER_MIN


def auto_sync(store: Store) -> str | None:
    """Sync before a chat reads, when the last sync is old - the summary, or
    `None` when nothing was done.

    Syncing used to be the model's call alone: `get_training_readiness` said
    "stale" only when the newest day was not today, so this morning's sync
    counted as fresh all day and the afternoon's run stayed invisible to the
    next "should I train today?".

    Never in a card run: those are spawned by the app, which keeps its own sync
    thread in another process, and two syncs at once are two logins on one
    rate-limited account. Never on the demo athlete."""
    import os
    from datetime import datetime

    if os.environ.get("RUNSPECTOR_UNATTENDED") or os.environ.get("RUNSPECTOR_DEMO"):
        return None
    after = auto_sync_after_min()
    if after <= 0:
        return None
    last = store.last_synced_at()
    if last:
        try:
            age_min = (datetime.now(UTC) - datetime.fromisoformat(last)).total_seconds() / 60
        except ValueError:
            age_min = None
        if age_min is not None and age_min < after:
            return None
    # Nothing synced yet: a chat-only user has never run `serve`, and one day
    # leaves the resting-HR and HRV baselines without a history to stand on.
    return sync_garmin(store, days=1 if last else 7)


def _sync_now(store: Store, garmin, sync, days: int) -> tuple[bool, str]:
    try:
        client = garmin.login()
    except Exception as exc:  # noqa: BLE001 — a tool returns text, never an exception
        return False, (f"Garmin login failed ({type(exc).__name__}) - the stored session has "
                       f"probably expired. Ask the user to run `runspector login`.")
    lines: list[str] = []
    try:
        rep = sync.run(store, client, max(1, min(days, 7)), say=lines.append)
    except Exception as exc:  # noqa: BLE001 — a tool returns text, never an exception
        return False, (f"Garmin fetch not possible right now ({type(exc).__name__}, rate limit?) "
                       f"- retry later.")
    return not rep.fatal, rep.summary()


# ── planning: propose, then (after a human's yes) apply ─────────────────────

def _demo_note() -> str:
    import os

    # The demo athlete has zones, so the proposal is real; only applying
    # would need an account. Say so up front rather than at the click.
    return ("\n(demo data: the proposal is real, applying needs a Garmin login)"
            if os.environ.get("RUNSPECTOR_DEMO") else "")


def _proposal_text(p: dict) -> str:
    what = f"{p['days']} sessions, {p['day']} onwards" if p["days"] > 1 else f"planned for {p['day']}"
    return (f"{p['preview']}\n"
            f"{what} - proposal {p['id']}\n"
            f"NOT on Garmin yet. Show this to the athlete; if they say yes, call "
            f"apply_workout(proposal_id=\"{p['id']}\"). If they want changes, propose again."
            f"{_demo_note()}")


_WEEKDAY = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def propose_change(store: Store, changes: list[dict]) -> str:
    """The athlete's change to the planned week (roadmap 19) as a proposal.
    The athlete decides: the rules' view is in the `coach:` lines, never a
    refusal. Nothing touches Garmin here."""
    from . import plan

    try:
        p = plan.propose_change(store, [dict(c) for c in (changes or [])], today=paths.today(),
                                filed_by="coach")
    except (TypeError, ValueError) as exc:
        return f"Cannot make that change: {exc}"
    notes = ("The coach: lines are what the rules think of it - say them to the athlete in your "
             "own words; the athlete decides, the change stands as they asked."
             if p.get("notes") else "The rules have nothing against it.")
    return (f"{p['preview']}\n"
            f"The athlete's change - proposal {p['id']}\n{notes}\n"
            f"NOT on Garmin yet. Show the change to the athlete; if they say yes, call "
            f"apply_workout(proposal_id=\"{p['id']}\"). undo_workout takes it back."
            f"{_demo_note()}")


def propose_workout(store: Store, kind: str, distance_km: float | None = None,
                    duration_min: int | None = None, day: str | None = None,
                    name: str | None = None, replaces_schedule_id: int | None = None) -> str:
    """Build a session from the athlete's own zones and file it as a proposal.
    Text for the model AND the athlete; nothing touches Garmin here."""
    from . import plan

    try:
        target = date.fromisoformat(day) if day else None
    except ValueError:
        return f"day must be YYYY-MM-DD, got {day!r}"
    try:
        p = plan.propose(store, kind, distance_km=distance_km, duration_min=duration_min,
                         day=target, name=name, today=paths.today(),
                         replaces=[replaces_schedule_id] if replaces_schedule_id else None)
    except ValueError as exc:
        return f"Cannot build that session: {exc}"
    return _proposal_text(p)


def propose_week(store: Store, start_day: str | None = None, days_per_week: int | None = None,
                 long_run_day: str | None = None) -> str:
    """A polarised week as one package. Profile fills what is not given."""
    from . import plan

    try:
        start = date.fromisoformat(start_day) if start_day else None
    except ValueError:
        return f"start_day must be YYYY-MM-DD, got {start_day!r}"
    try:
        p = plan.propose_week(store, start=start, days_per_week=days_per_week,
                              long_run_day=long_run_day, today=paths.today())
    except ValueError as exc:
        return f"Cannot build that week: {exc}"
    return _proposal_text(p)


#: The tools that CHANGE the athlete's Garmin account. Named here so the agent
#: can deny all of them without anyone remembering to add the new one, and so a
#: test can insist that every registered tool is classified one way or the
#: other. A write tool that nobody classified would be allowed by the prefix
#: allow, which is how the second one of these would have slipped through.
WRITE_TOOLS = ("apply_workout", "undo_workout")
#: The tools that record the athlete's word about themselves. They change no
#: Garmin account, but they change the day's decision: an unattended card run
#: has no athlete in it, so it must never say "ill" or "over" for them - a
#: low HRV is not a cold, and a run without pain is not "the calf is fine".
WORD_TOOLS = ("check_in",)
#: Everything an unattended card run may not call: `web/agent.py` denies these
#: on the command line, and each refuses inside the server too.
UNATTENDED_DENIED = WRITE_TOOLS + WORD_TOOLS


def _unattended_refusal(what: str) -> str | None:
    import os

    if not os.environ.get("RUNSPECTOR_UNATTENDED"):
        return None
    return (f"This run cannot {what}: it is an unattended card run. Nobody is reading it while "
            f"it happens, so there is no yes to be had - the athlete decides on the card.")


def undo_workout(store: Store, proposal_id: str, authorization: str | None = None) -> str:
    """Take an applied proposal back off the Garmin calendar."""
    import os

    from . import garmin, plan

    refusal = _unattended_refusal("change Garmin")
    if refusal:
        return refusal
    if os.environ.get("RUNSPECTOR_DEMO"):
        return "Demo mode has no Garmin account to change - run with real data and a login."
    if plan.read(proposal_id, store) is None:
        return f"no proposal {proposal_id} - nothing to take back"
    try:
        client = garmin.login()
    except Exception as exc:  # noqa: BLE001 — a tool returns text, never an exception
        return (f"Garmin login failed ({type(exc).__name__}) - nothing was changed. "
                f"Ask the athlete to run `runspector login`, then try again.")
    return plan.describe_undo(plan.undo(store, client, proposal_id, today=paths.today(), authorization=authorization))


def apply_workout(store: Store, proposal_id: str, authorization: str | None = None) -> str:
    """Write ONE proposal to Garmin. The only tool that changes the account."""
    import os

    from . import garmin, plan

    # A card run. `web/agent.py` also denies the tool on the command line; this
    # is the half that does not depend on a CLI flag keeping its name.
    refusal = _unattended_refusal("write to Garmin")
    if refusal:
        return (refusal + " File the session with propose_workout and put its id in the card - "
                          "the athlete applies it with a click.")
    if os.environ.get("RUNSPECTOR_DEMO"):
        return "Demo mode has no Garmin account to write to - run with real data and a login."
    if plan.read(proposal_id) is None:
        return plan.missing_proposal_error(store, proposal_id)
    try:
        client = garmin.login()
    except Exception as exc:  # noqa: BLE001 — a tool returns text, never an exception
        return (f"Garmin login failed ({type(exc).__name__}) - nothing was written. "
                f"Ask the athlete to run `runspector login`, then apply again.")
    return plan.describe_result(plan.apply(store, client, proposal_id, today=paths.today(), authorization=authorization))


#: How far back the athlete can date a check-in ("since Monday").
CHECK_IN_SINCE_MAX_DAYS = 7


def check_in(store: Store, kind: str, over: bool = False, note: str | None = None,
             undo: bool = False, since: str | None = None) -> str:
    """Record what the athlete said about themselves today - or that it is
    over, or (`undo`) that today's check-in was recorded by mistake."""
    from . import garmin, logic

    refusal = _unattended_refusal("record the athlete's word")
    if refusal:
        return refusal + " Only the athlete can say they are ill, in pain, sore or stressed."
    if kind not in logic.CHECK_IN_KINDS:
        return f"kind must be one of {', '.join(logic.CHECK_IN_KINDS)}, got {kind!r}"
    if over and undo:
        return "over or undo, not both: over ends it, undo takes back a check-in said by mistake today"
    today = paths.today()
    word = logic.CHECK_IN_WORDS[kind]
    first = None
    if since is not None:
        try:
            first = date.fromisoformat(since)
        except ValueError:
            first = None
        if first is None or not today - timedelta(days=CHECK_IN_SINCE_MAX_DAYS) <= first <= today:
            return (f"since must be a day from {today - timedelta(days=CHECK_IN_SINCE_MAX_DAYS)} "
                    f"to {today}, YYYY-MM-DD, got {since!r} - nothing recorded")
    if undo:
        done = store.take_back_check_in(kind, today)
        said = (f"Taken back: {word} was recorded by mistake today - it leaves nothing behind."
                if done == "taken back" else
                f"Nothing to take back for {word}: only a check-in said today can be undone; "
                f"one that held for a day ends with over.")
    elif over:
        done = store.end_check_in(kind, today)
        said = {"over": f"Noted: {word} is over as of today.",
                "over tomorrow": f"Noted: {word} is over - it was said today, so today still "
                                 f"counts and tomorrow is the first day back.",
                "none": f"Nothing open for {word} - nothing changed."}[done]
    else:
        clean = garmin._clean_text(note, 120) if note else None
        done = store.say_check_in(kind, today, note=clean, since=first)
        began = f"{first:%a %d %b}" if first and first < today else "today"
        said = (f"Noted: {word}, said again today." if done == "said again"
                else f"Noted: {word} since {began}.")
    d = _decide(store, today)
    return f"{said}\n" + "\n".join(_check_in_lines(_said(store, today), today)) \
        + f"\nThe app's decision for today now: {d['decision'].upper()} - \"{d['sentence']}\""
