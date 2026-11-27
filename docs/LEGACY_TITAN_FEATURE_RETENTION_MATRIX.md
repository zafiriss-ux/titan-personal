# Legacy TITAN Feature Retention Matrix

- **Status:** DRAFT FOR INDEPENDENT REVIEW AND OWNER DISPOSITION. Every Owner
  decision below is **Pending**. A proposed disposition is a recommendation
  only. No exclusion is approved by this document.
- **Requirement:** Owner directive "Final Review of D1–D7 and Legacy TITAN
  Feature Preservation", section 9 (2026-11-13).
- **Scope guard:** documentation only. It does not change R1-01A scope or its
  acceptance criteria, does not amend V8 or V01–V16, and does not authorize any
  milestone. A V8 change that this matrix suggests must be raised as its own
  traceable amendment.
- **Prepared:** 2026-11-13, on PR #2 (branch `r1-01a-pinned-import`).

## 1. Baselines

| Repository | Ref | Commit | Date |
|---|---|---|---|
| Original: `zafiriss-ux/project-mayhem` | `main` | `b697add8c53ba1b511cf7984b377202ae11b95a2` | 2026-11-07T13:53:29Z ("docs(policy-only): ADR-0084 Accepted …", #1526) |
| New: `zafiriss-ux/titan-personal` | `r1-01a-pinned-import` | this PR's head | runspector `4692dbd` + hardening patch + R1-01A |

The `main` SHA was read again on 2026-11-13 and matches the earlier baseline.
The original repository was cloned read-only. Nothing in it was changed, and no
code from it is copied here.

## 2. Method and limits

- **Inventory source:** the 92 Python modules under `titan/`, their docstrings
  and wiring (who imports and calls them), 356 test files under `tests/`, 79
  ADRs in `docs/adr/`, `TECHNICAL_DEBT.md`, `docs/PARITY_MATRIX.md`,
  `docs/runbooks/`, `docs/consent/`, `docs/model-cards/` and the parameter
  registry `titan/config/evidence_registry.py` (including its
  `METRIC_LIFECYCLE`).
- **"Tests" below** means the number of test files that import the module. The
  legacy suite was **not executed** in this audit. Test presence is evidence of
  intent, not of passing behaviour.
- **Maturity scale:** *Implemented* (in the main daily path and tested),
  *Partially implemented* (exists but not wired into the main path, or wired
  with open defects), *Experimental* (shadow, advisory, scaffold, or a metric
  marked "Under Review"), *Documentation-only* (described in ADRs or docs, no
  working code).
- **Scientific status:** no legacy method is treated as validated here. The
  legacy registry labels each parameter STRONG, MODERATE or HEURISTIC; that
  label is the original author's, not an independent review. Every scientific
  feature needs the V07 independent review before it drives a prescription.
- **V8 coverage** is judged against the V01–V16 requirement texts
  (`PERSONAL-V1-REQUIREMENTS.md` in the V8 package): *Explicit*, *Partial* or
  *Absent*.
- **Milestones** use the V8 roadmap: R1 (inert foundation), M1 (athlete,
  evidence, daily prescription), M2 (weekly and race methodology), M3
  (nutrition), M4 (web and briefing surfaces), M5 (operational security and
  recovery), R2 (separately authorized provider activation), R3 (personal
  production), and "Later" (after R3).
- **Disposition rule used:**
  - **CARRY FORWARD:** keep the capability as an explicit requirement. Its
    intent and approach stay; the code is rebuilt on the new architecture.
  - **REDESIGN:** keep the user benefit, but change the method, interface or
    safety controls, or merge it into another feature.
  - **EXPLICITLY EXCLUDE:** propose dropping it, with a reason. Owner decides.

## 3. Summary

| ID | Feature | Legacy maturity | V8 | Proposed | Target |
|---|---|---|---|---|---|
| LF-01 | Athlete profile and individualization | Implemented | Explicit (V01) | CARRY FORWARD | M1 |
| LF-02 | Garmin health and activity sync | Implemented | Explicit (V02) | REDESIGN | M1 (fake) / R2 |
| LF-03 | Manual entry and morning check-in, source fallback | Implemented | Explicit (V03) | CARRY FORWARD | M1 |
| LF-04 | Composite readiness and recovery score | Implemented | Partial (V04) | REDESIGN | M1 |
| LF-05 | HRV-guided training and HRV gates | Implemented | Partial (V04, V07) | CARRY FORWARD | M1 |
| LF-06 | Resting HR, sleep and baselines (incl. sleep-debt easy day) | Implemented | Partial (V03, V04) | CARRY FORWARD | M1 |
| LF-07 | Autonomic fusion index (AFI) | Implemented, unreviewed | Absent | REDESIGN | M2 |
| LF-08 | Training load: TRIMP, CTL, ATL, TSB | Implemented (TRIMP under review) | Partial (V05, V07) | CARRY FORWARD | M2 |
| LF-09 | ACWR workload ratio | Implemented, open defect | Partial (V07) | REDESIGN | M2 |
| LF-10 | Critical speed, D′ and time trials | Implemented, recent fixes | Partial (V06, V07) | CARRY FORWARD | M2 |
| LF-11 | LT1/LT2, RCP and training zones | Implemented | Partial (V07, V08) | REDESIGN | M2 |
| LF-12 | Heat and humidity compensation of zones and paces | Implemented | Absent | REDESIGN | M2 |
| LF-13 | Cardiac drift (decoupling) | Implemented | Partial (V07) | CARRY FORWARD | M2 |
| LF-14 | Durability score | Experimental | Absent | REDESIGN | Later |
| LF-15 | Efficiency factor | Experimental | Absent | REDESIGN | M4 |
| LF-16 | Biomechanics (cadence, stride, form) | Experimental | Absent | REDESIGN | M4 / Later |
| LF-17 | Fatigue classification and non-training stress | Implemented | Partial (V03, V04) | CARRY FORWARD | M1 |
| LF-18 | Safety gates H1–H5, intensity governor, volume caps | Implemented | Explicit (V04) | CARRY FORWARD | M1 |
| LF-19 | Adaptive priority lock and volume load gauge | Implemented, open defect | Absent | REDESIGN | M2 |
| LF-20 | Data trust, sanity and physiological bounds | Implemented | Partial (V02, V04) | CARRY FORWARD | M1 |
| LF-21 | Periodization phases and race goal | Partially implemented | Explicit (V06) | REDESIGN | M2 |
| LF-22 | Weekly plan generator | Implemented | Explicit (V05) | REDESIGN | M2 |
| LF-23 | Daily coaching orchestration and decision rationale | Implemented | Explicit (V04) | REDESIGN | M1 |
| LF-24 | Race performance forecasting | Partially implemented | Partial (V06) | REDESIGN | M2 |
| LF-25 | Injury, pain and illness reports as vetoes | Implemented | Explicit (V03) | CARRY FORWARD | M1 |
| LF-26 | ML injury-risk and load-prediction models | Experimental (shadow) | Absent | EXPLICITLY EXCLUDE | — |
| LF-27 | Weather forecast and best time to run | Implemented | Absent | REDESIGN | M4 / R2 |
| LF-28 | Nutrition targets, meal timing, glycogen and fueling | Implemented | Explicit (V09) | REDESIGN | M3 |
| LF-29 | Hydration and sweat guidance | Partially implemented | Partial (V09) | REDESIGN | M3 |
| LF-30 | RED-S and low-energy warnings | Partially implemented | Absent | REDESIGN | M3 |
| LF-31 | AI-assisted coaching under deterministic authority | Documentation-only (LLM) | Explicit (V04, V16) | REDESIGN | M1 |
| LF-32 | Scientific evidence registry and metric lifecycle | Implemented | Explicit (V07) | CARRY FORWARD | M2 |
| LF-33 | Outcome tracking and per-athlete threshold calibration | Experimental | Absent | REDESIGN | Later |
| LF-34 | Human overrides and athlete feedback | Implemented | Partial (V03, V04) | CARRY FORWARD | M1 |
| LF-35 | Athlete pattern memory | Partially implemented | Absent | REDESIGN | M1 |
| LF-36 | Garmin workout creation and scheduling | Not a legacy feature (V8-native) | Explicit (V08, V12) | N/A (not counted) | M2 / R2 |
| LF-37 | Telegram briefing, commands and alerts | Implemented | Explicit (V11) | REDESIGN | M4 / R2 |
| LF-38 | Web dashboard and HTTP API | Partially implemented | Explicit (V10, V15) | REDESIGN | M4 |
| LF-39 | Terminal menu, setup wizard and operator console | Implemented | Partial (V10) | REDESIGN | M4 |
| LF-40 | Greek-language interface | Implemented (CLI, Telegram, ADRs) | Absent | REDESIGN | M4 |
| LF-41 | Training history and long-term storage | Implemented | Explicit (V01–V05) | CARRY FORWARD | R1 / M1 |
| LF-42 | PostgreSQL backend and backend parity | Implemented | Absent | EXPLICITLY EXCLUDE | — |
| LF-43 | Verified backup, restore and recovery drills | Implemented | Explicit (V13) | REDESIGN | M5 |
| LF-44 | Durable worker, scheduled routines, restart recovery | Implemented | Explicit (V14) | REDESIGN | M5 / R3 |
| LF-45 | Audit trails | Implemented | Partial (V13, V15) | CARRY FORWARD | M5 |
| LF-46 | Authentication, sessions and secret handling | Implemented | Explicit (V15) | REDESIGN | R1–R3 |
| LF-47 | Consent and its withdrawal | Implemented | Partial (V15) | REDESIGN | M5 |
| LF-48 | Observability, degraded mode and operator alerts | Implemented | Partial (V14) | REDESIGN | M5 |
| LF-49 | Data export, import and portability | Implemented | Partial (V13) | CARRY FORWARD | M5 |
| LF-50 | Multi-athlete and coach roles | Implemented | Absent (V01 is single-athlete) | EXPLICITLY EXCLUDE | — |
| LF-51 | Shoe and equipment tracking | Partially implemented | Absent | REDESIGN | M4 |
| LF-52 | Docker and service deployment stack | Implemented | Absent | EXPLICITLY EXCLUDE | — |
| LF-53 | Other wearables and multisport adapters | Documentation-only | Absent | EXPLICITLY EXCLUDE | — |

Totals: 52 legacy features: 16 CARRY FORWARD, 31 REDESIGN, 5 EXPLICITLY
EXCLUDE. LF-36 is listed only for completeness and is not counted: it is not a
legacy feature (see its record). All Owner decisions Pending.

Revision note (2026-11-13, after the audit of `335888c`): the first version
counted LF-36 as a CARRY FORWARD legacy feature, giving 53 features and 17
CARRY FORWARD. That overstated what the legacy system contributes; the counts
above are corrected. LF-12, LF-27 and LF-52 were clarified. No disposition
changed otherwise.

## 4. Feature records

Paths are in `project-mayhem` at `b697add` unless marked "new:". Every record
ends with **Owner decision: Pending**.

### LF-01 Athlete profile and individualization
- **Original implementation:** `titan/core/athlete.py` (`UniversalAthleteProfile`: demographics, max/rest HR, VO2max, paces, race day, CS, serialisation and reset); `titan/ui/setup_wizard.py` (first-run input); ADR-0033 (model aging).
- **Original evidence:** 23 test files import `titan.core.athlete`; ADR-0033 Accepted.
- **Current maturity:** Implemented.
- **User benefit:** every prescription uses the athlete's own physiology and goals, not population defaults.
- **Scientific dependencies:** defaults (for example HR max formulas) need V07 review; values entered by the athlete need plausibility bounds (LF-20).
- **Existing limitations:** a hard-coded default race day (`2026-04-26`) in the profile class; profile spans physiology, goals and preferences in one object.
- **V8 coverage:** Explicit (V01).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** core requirement; new `profile.py` and `habits.py` already hold athlete settings and inferred habits. Carry the legacy fields not yet present (resting HR, VO2max source, race day and target time, CS) into the V01 goal object, with no hard-coded defaults.
- **Target milestone:** M1.
- **Acceptance evidence:** V01 acceptance (create, edit, read back, restart round-trip; a goal change invalidates affected approvals) plus a field-by-field mapping showing each legacy field kept, derived or dropped with a reason.
- **Owner decision:** Pending.

### LF-02 Garmin health and activity sync
- **Original implementation:** `titan/integrations/garmin_sync.py` (`sync_activities`, `sync_weight`, `sync_sleep`, `sync_hrv`, `sync_all`, background sync, Fernet-encrypted token, owner identity and profile-id checks per ADR-0076/0083, failure classification, degraded flag); `titan/orchestration/garmin_persistence.py`.
- **Original evidence:** 45 test files; ADR-0050 (API fragility), ADR-0030; `docs/runbooks/garmin-sync-failure.md`; audits `docs/OBS-025`, `OBS-026`; debt INT-NEW-01 (fixed: malformed run marks the sync partial).
- **Current maturity:** Implemented (live library garminconnect 0.3.20, read-only).
- **User benefit:** all coaching depends on fresh, correct Garmin data.
- **Scientific dependencies:** none directly; data quality feeds every metric.
- **Existing limitations:** unofficial reverse-engineered API; background polling thread; token on disk (encrypted).
- **V8 coverage:** Explicit (V02; live reads only in R2A).
- **Proposed disposition:** REDESIGN.
- **Rationale:** new `garmin.py`/`sync.py` is the base and already passes V02 fixtures. Carry over the legacy safeguards it lacks: a skipped or malformed activity makes the sync "partial" so load gates do not trust it; account identity pinned to the stable profile id; explicit degraded state with data age. Keep the new rule that no password or MFA code lives in code or environment.
- **Target milestone:** M1 (fake provider), R2 (live read, separately authorized).
- **Acceptance evidence:** fixture tests for partial sync, wrong-account token and stale data; V02 acceptance.
- **Owner decision:** Pending.

### LF-03 Manual entry, morning check-in and source fallback
- **Original implementation:** `titan/integrations/biometric_router.py` (ADR-0055: Garmin preferred, manual entry after 48 h stale); `titan/core/repositories/physiology.py` (daily metrics, morning check-in); Telegram `/manual_entry`.
- **Original evidence:** 2 test files for the router; physiology repository tests via `titan.core.database` (124 files).
- **Current maturity:** Implemented.
- **User benefit:** the coach keeps working on days the watch did not sync, and hears how the athlete feels.
- **Scientific dependencies:** subjective scales (fatigue, soreness) need a named validated instrument.
- **Existing limitations:** fallback threshold (48 h) is a heuristic.
- **V8 coverage:** Explicit (V03).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** V03 already requires check-ins; carry the explicit "manual value replaces stale Garmin value, and says so" rule.
- **Target milestone:** M1.
- **Acceptance evidence:** V03 acceptance plus a test that a manual value is labelled as manual and stale Garmin data is not used as current.
- **Owner decision:** Pending.

### LF-04 Composite readiness and recovery score
- **Original implementation:** `titan/science/readiness_engine.py`; `titan/science/fatigue_engine.py`; wired through `titan/orchestration/engine_registry.py`.
- **Original evidence:** 12 test files (readiness); `readiness_score` is "Active" in `METRIC_LIFECYCLE`.
- **Current maturity:** Implemented.
- **User benefit:** one clear daily answer to "how ready am I?".
- **Scientific dependencies:** weighting of HRV, RHR, sleep and subjective inputs is the author's model; needs V07 review.
- **Existing limitations:** composite weights are heuristic.
- **V8 coverage:** Partial (V04).
- **Proposed disposition:** REDESIGN.
- **Rationale:** new `logic.py` already has a deterministic readiness verdict. Two readiness models would conflict (V04 asks for one final authority). Merge the legacy inputs into the single new verdict after review, rather than porting a second score.
- **Target milestone:** M1.
- **Acceptance evidence:** one readiness function; fixed scenarios showing each legacy input's effect; V07 review record.
- **Owner decision:** Pending.

### LF-05 HRV-guided training and HRV gates
- **Original implementation:** `titan/science/hrv_engine.py` (Kiviniemi, Plews); governance gate H2 relative HRV drop (ADR-0064); HRV above ceiling or missing (ADR-0074).
- **Original evidence:** 19 test files; `hrv_delta_ms` "Active".
- **Current maturity:** Implemented.
- **User benefit:** hard sessions move to days the body can absorb them.
- **Scientific dependencies:** HRV-guided training has peer-reviewed support; the chosen baseline window and thresholds need review and per-athlete calibration.
- **Existing limitations:** thresholds partly heuristic; behaviour on missing HRV had to be fixed by ADR (0074, 0075).
- **V8 coverage:** Partial (V04 readiness, V07 method).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** high value and established approach; runspector reads HRV but has no HRV-guided rule set.
- **Target milestone:** M1.
- **Acceptance evidence:** fixtures for drop, ceiling and missing HRV, each giving the reviewed outcome; missing HRV never reads as healthy.
- **Owner decision:** Pending.

### LF-06 Resting HR, sleep and physiological baselines
- **Original implementation:** gate H3 (RHR delta, rolling median baseline); `sleep_score`; ADR-0066 (three bad nights make the day EASY at 70 % volume); `titan/core/repositories/physiology.py`.
- **Original evidence:** `rhr_delta_bpm` and `sleep_score` "Active"; ADR-0066 PROPOSED status in file (accepted on merge per its header).
- **Current maturity:** Implemented.
- **User benefit:** early warning of illness, overreaching and poor recovery.
- **Scientific dependencies:** baseline window and deltas need review.
- **Existing limitations:** sleep score is Garmin's proprietary number.
- **V8 coverage:** Partial (V03, V04).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** simple, explainable signals the athlete already watches.
- **Target milestone:** M1.
- **Acceptance evidence:** baseline computation tests and the sleep-debt rule as a reviewed scenario.
- **Owner decision:** Pending.

### LF-07 Autonomic fusion index (AFI)
- **Original implementation:** `titan/science/autonomic_engine.py` (multi-signal autonomic health, Plews 2013).
- **Original evidence:** 9 test files; in the engine registry.
- **Current maturity:** Implemented but scientifically unreviewed.
- **User benefit:** catches overreaching that HRV alone can hide.
- **Scientific dependencies:** a composite index of the author's design; no external validation.
- **Existing limitations:** overlaps LF-04 and LF-05.
- **V8 coverage:** Absent.
- **Proposed disposition:** REDESIGN.
- **Rationale:** keep the insight (HRV elevation with rising RHR is a warning) as a reviewed rule inside the readiness verdict, not as a separate opaque index.
- **Target milestone:** M2.
- **Acceptance evidence:** the reviewed rule with fixtures; no separate unexplained score shown to the athlete.
- **Owner decision:** Pending.

### LF-08 Training load: TRIMP, CTL, ATL, TSB
- **Original implementation:** `titan/science/trimp_engine.py`; `titan/science/tsb_engine.py` (`LOAD_HISTORY_DAYS`, `predict_race_day_tsb`); load history in `titan/core/repositories/training.py`.
- **Original evidence:** 23 test files (TSB), 5 (TRIMP); `tsb` "Active", `trimp` "Under Review".
- **Current maturity:** Implemented (TRIMP under review).
- **User benefit:** shows fitness, fatigue and form over time; supports tapering.
- **Scientific dependencies:** Banister impulse-response model (established, with known limits); TRIMP variant choice needs review.
- **Existing limitations:** TRIMP flagged under review by the original project.
- **V8 coverage:** Partial (V05, V07).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** standard, widely understood; runspector has no CTL/ATL/TSB.
- **Target milestone:** M2.
- **Acceptance evidence:** reference-value tests against published worked examples; the TRIMP variant named and reviewed.
- **Owner decision:** Pending.

### LF-09 ACWR workload ratio
- **Original implementation:** `titan/science/acwr_engine.py`.
- **Original evidence:** 17 test files; `acwr` "Active"; debt XA-T04 (#1169, reproduction only, open): an unknown or non-numeric ACWR reads as GREEN in the load gauge.
- **Current maturity:** Implemented, with an open fail-open defect.
- **User benefit:** warns about sudden load jumps.
- **Scientific dependencies:** ACWR's injury-prediction value is disputed in the literature (ratio coupling, choice of windows).
- **Existing limitations:** the open defect above.
- **V8 coverage:** Partial (V07).
- **Proposed disposition:** REDESIGN.
- **Rationale:** new code already computes an ACWR. Keep it as an advisory load-change signal with uncoupled windows if review prefers them, and fail closed on unknown values. Do not present it as an injury predictor.
- **Target milestone:** M2.
- **Acceptance evidence:** a test that unknown ACWR never reads as safe; review record of the window choice.
- **Owner decision:** Pending.

### LF-10 Critical speed, D′ and time trials
- **Original implementation:** `titan/science/critical_speed.py` (`estimate_cs_and_dprime`, `time_to_exhaustion_at_pace`, `CriticalSpeedTracker` with EWMA, archetype, thermal and grade correction, confidence); Telegram `/time_trial`, `/calibration`; CS calibration performances in `training.py`.
- **Original evidence:** 11 test files; debt SCI-NEW-03, ING-NEW-03/04 (fixed: negative D′ or repeated trials no longer lift the confidence lock).
- **Current maturity:** Implemented, with recent correctness fixes.
- **User benefit:** personal intensity anchors and pacing targets from real performances.
- **Scientific dependencies:** two-parameter CS model is well established; archetype and thermal corrections are the author's extensions and need review.
- **Existing limitations:** fit quality depends on trial spread; recent defects show fragility.
- **V8 coverage:** Partial (V06, V07).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** absent in runspector; high value for pacing and race planning. Carry the core model and the confidence lock; review the extensions separately.
- **Target milestone:** M2.
- **Acceptance evidence:** published-example fits; rejection of invalid fits (CS or D′ at or below zero, duplicate trials).
- **Owner decision:** Pending.

### LF-11 LT1/LT2, RCP and training zones
- **Original implementation:** `titan/science/lactate_logic.py` (LT1/LT2 without a lactate meter), `titan/science/rcp_engine.py`; HR zones in `titan/utils/constants.py`; zone thresholds in `titan/config/thresholds.py`.
- **Original evidence:** 10 test files (lactate), 3 (RCP).
- **Current maturity:** Implemented.
- **User benefit:** correct easy and hard zones.
- **Scientific dependencies:** threshold estimation without lactate is approximate; method choice needs review.
- **Existing limitations:** several overlapping zone sources (LT logic, CS, Garmin).
- **V8 coverage:** Partial (V07, V08 targets).
- **Proposed disposition:** REDESIGN.
- **Rationale:** new code takes zones from Garmin's lactate threshold (`skills/zones.md`, `planning.py`). Define one reviewed zone model with a declared source order (lab test, field test or CS, Garmin estimate, legacy estimate) instead of carrying parallel estimators.
- **Target milestone:** M2.
- **Acceptance evidence:** one zone function, its source shown to the athlete; fixtures for each source.
- **Owner decision:** Pending.

### LF-12 Heat and humidity compensation
- **Original implementation:** ADR-0034; `CriticalSpeedTracker.apply_thermal`; environmental stress index and pace adjustment in `daily_coach.py`; dew point and heat stress in `weather_api.py`.
- **Original evidence:** ADR-0034 Accepted; weather tests (23 files).
- **Current maturity:** Implemented.
- **User benefit:** realistic targets in hot or humid weather; less risk of heat illness.
- **Scientific dependencies:** pace-for-temperature corrections vary by source; needs review.
- **Existing limitations:** depends on a forecast provider (LF-27).
- **V8 coverage:** Absent.
- **Proposed disposition:** REDESIGN.
- **Rationale:** valuable safety and accuracy feature not named in V8. Rebuild as a reviewed adjustment applied to the single zone model (LF-11). Needs a V07 addition, proposed as an amendment.
- **Separation from LF-27:** this is the training-safety requirement (adjust targets and warn in heat and humidity). It must work from conditions the app already has or the athlete enters (activity weather from Garmin, a manual temperature) and must not depend on a live forecast. A forecast provider (LF-27) is a separate, optional input with its own authorization.
- **Target milestone:** M2.
- **Acceptance evidence:** fixtures at reviewed temperature and dew point bands; adjustment shown with its reason.
- **Owner decision:** Pending.

### LF-13 Cardiac drift (decoupling)
- **Original implementation:** `titan/science/drift_engine.py`; lap import writes drift per activity (debt ING-NEW-01).
- **Original evidence:** 3 test files; `drift_pct` "Active".
- **Current maturity:** Implemented.
- **User benefit:** a simple aerobic-fitness signal from long easy runs.
- **Scientific dependencies:** Pa:HR decoupling is an established field marker; conditions (heat, terrain) confound it.
- **Existing limitations:** sensitive to heat and hills.
- **V8 coverage:** Partial (V07).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** new `logic.py` already computes drift; keep it and document confounders.
- **Target milestone:** M2.
- **Acceptance evidence:** reference calculation tests; drift suppressed or flagged when conditions are unsuitable.
- **Owner decision:** Pending.

### LF-14 Durability score
- **Original implementation:** `titan/science/durability_engine.py` (Maunder 2021, Spragg 2023).
- **Original evidence:** 8 test files; `durability_score` "Under Review".
- **Current maturity:** Experimental.
- **User benefit:** shows how well performance holds late in long runs.
- **Scientific dependencies:** an emerging research area; no agreed field metric.
- **Existing limitations:** marked under review by the original project.
- **V8 coverage:** Absent.
- **Proposed disposition:** REDESIGN.
- **Rationale:** promising but not yet defensible as a prescription input. Re-propose as a display-only trend after review.
- **Target milestone:** Later.
- **Acceptance evidence:** review record; never an input to the final decision without one.
- **Owner decision:** Pending.

### LF-15 Efficiency factor
- **Original implementation:** `titan/science/efficiency_engine.py` (Friel, Lamberts), used from `titan/main.py`.
- **Original evidence:** 3 test files; `efficiency_index` "Under Review".
- **Current maturity:** Experimental.
- **User benefit:** a trend of speed per heartbeat.
- **Scientific dependencies:** simple ratio; useful as a trend, weak as a single value.
- **Existing limitations:** under review; overlaps LF-13.
- **V8 coverage:** Absent.
- **Proposed disposition:** REDESIGN.
- **Rationale:** keep as a display-only trend on the web interface; not a decision input.
- **Target milestone:** M4.
- **Acceptance evidence:** trend shown with its definition; not referenced by the decision code.
- **Owner decision:** Pending.

### LF-16 Biomechanics (cadence, stride, form)
- **Original implementation:** `titan/science/biomechanics.py`, in the engine registry.
- **Original evidence:** 8 test files; `biomechanics_score` "Under Review".
- **Current maturity:** Experimental.
- **User benefit:** form changes can signal fatigue or injury risk.
- **Scientific dependencies:** weak evidence for prescriptive use of running-dynamics scores.
- **Existing limitations:** under review.
- **V8 coverage:** Absent.
- **Proposed disposition:** REDESIGN.
- **Rationale:** new code already stores cadence. Show raw running-dynamics trends (M4); any score that changes training waits for review (Later).
- **Target milestone:** M4 (display) / Later (score).
- **Acceptance evidence:** trends shown; no score in the decision path without review.
- **Owner decision:** Pending.

### LF-17 Fatigue classification and non-training stress
- **Original implementation:** `titan/science/fatigue_engine.py`; ADR-0037 (non-training stress partition); `subjective_fatigue_score`, `fatigue_level` "Active".
- **Original evidence:** 6 test files; ADR-0037 Accepted.
- **Current maturity:** Implemented.
- **User benefit:** life stress, travel and poor sleep count, not only running.
- **Scientific dependencies:** subjective scales need a named instrument.
- **Existing limitations:** classification thresholds heuristic.
- **V8 coverage:** Partial (V03, V04).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** cheap, high-value input that the check-in (LF-03) collects.
- **Target milestone:** M1.
- **Acceptance evidence:** check-in values change the decision as the reviewed rules say.
- **Owner decision:** Pending.

### LF-18 Safety gates H1–H5, intensity governor and volume caps
- **Original implementation:** `titan/science/governance_engine.py` (gates, readiness downgrade, hard stops); `titan/science/intensity_governor.py` (GREEN/YELLOW/RED); `titan/config/thresholds.py`; ADRs 0051 (missing data), 0053 (data void conservative gate), 0062, 0065, 0084 (volume caps), 0068 (fail-closed fixes), 0073, 0075, 0080, 0081; model card `docs/model-cards/governance-engine.md`.
- **Original evidence:** 39 test files (governance), 7 (governor); `docs/runbooks/governance-hard-stop-unexpected.md`; debt BKP-NEW-05 (#1505, open: the H1–H5 guard is checked by name only).
- **Current maturity:** Implemented, the most developed part of the legacy system.
- **User benefit:** the coach will not prescribe hard training when evidence says no, and says why.
- **Scientific dependencies:** each threshold carries an evidence level in the registry; HEURISTIC ones need review.
- **Existing limitations:** many ADR-driven patches show past fail-open paths; the guard check above is still open.
- **V8 coverage:** Explicit (V04 deterministic final authority, V16 fallback).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** the gate catalogue is the legacy system's main safety asset. Carry each gate's intent as a numbered requirement into the new deterministic core (`logic.py`), with the fail-closed rules learned from ADR-0068/0074/0075/0080. Rebuild, do not copy.
- **Target milestone:** M1.
- **Acceptance evidence:** a gate-by-gate table (legacy gate, new rule, test id); missing or unmeasured inputs never pass a gate.
- **Owner decision:** Pending.

### LF-19 Adaptive priority lock and volume load gauge
- **Original implementation:** `titan/science/adaptive_priority_lock.py` (orders the governors by phase, volume and autonomic state); `titan/science/volume_load_gauge.py` (aggregates TSB, ACWR, glycogen).
- **Original evidence:** 9 and 10 test files; ADR-0008; debt XA-T04 affects the gauge.
- **Current maturity:** Implemented, with an open defect.
- **User benefit:** consistent precedence when signals disagree.
- **Scientific dependencies:** precedence rules are policy, not science; still need review.
- **Existing limitations:** adds indirection to the decision path.
- **V8 coverage:** Absent.
- **Proposed disposition:** REDESIGN.
- **Rationale:** fold the precedence into one ordered, readable rule list in the decision core (LF-18). A separate priority engine makes the final decision harder to explain.
- **Target milestone:** M2.
- **Acceptance evidence:** conflict scenarios resolve in the documented order; unknown inputs fail closed.
- **Owner decision:** Pending.

### LF-20 Data trust, sanity and physiological bounds
- **Original implementation:** `titan/science/data_trust.py` (ADR-0041), `titan/science/data_sanity.py` (ADR-0026), `titan/science/physiological_bounds.py` (ADR-0023).
- **Original evidence:** 9, 3 and 3 test files; ADRs Accepted.
- **Current maturity:** Implemented.
- **User benefit:** a bad sensor reading does not become a bad training decision.
- **Scientific dependencies:** physiological ranges need review.
- **Existing limitations:** three overlapping layers.
- **V8 coverage:** Partial (V02, V04).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** new code clamps once at ingest (`models.py`); carry the stronger legacy rule that out-of-range values become "unknown", never zero or a clamped plausible value, and that cross-field inconsistencies are flagged.
- **Target milestone:** M1.
- **Acceptance evidence:** fixtures with NaN, zero, out-of-range and inconsistent fields; each becomes unknown and is visible.
- **Owner decision:** Pending.

### LF-21 Periodization phases and race goal
- **Original implementation:** `titan/core/periodization.py` (`PeriodizationManager`, not imported by the running code); `titan/science/automated_periodization.py` (suggest-only scaffold); race day in the profile; taper logic in `tsb_engine.py` and `weekly_planner.py`.
- **Original evidence:** 1 and 3 test files.
- **Current maturity:** Partially implemented.
- **User benefit:** a plan that builds toward the race and tapers.
- **Scientific dependencies:** periodization model choice needs review.
- **Existing limitations:** the manager class is not wired; automation is a scaffold.
- **V8 coverage:** Explicit (V06, "substantial implementation required").
- **Proposed disposition:** REDESIGN.
- **Rationale:** V06 needs a new reviewed race model; the legacy code gives the requirement list (phases, taper, race-day form) but not a usable implementation.
- **Target milestone:** M2.
- **Acceptance evidence:** V06 acceptance scenarios.
- **Owner decision:** Pending.

### LF-22 Weekly plan generator
- **Original implementation:** `titan/features/weekly_planner.py` (uses LT, drift, HRV trend, TSB, weather, phase); used by `daily_coach.py`, `worker`, menu.
- **Original evidence:** 19 test files.
- **Current maturity:** Implemented.
- **User benefit:** a coherent week that respects recovery.
- **Scientific dependencies:** distribution rules need review (V07).
- **Existing limitations:** fixed structure; inputs partly experimental.
- **V8 coverage:** Explicit (V05).
- **Proposed disposition:** REDESIGN.
- **Rationale:** new `planning.py`, `plan.py` and `habits.py` are the base (they plan from the athlete's own history and seal proposals). Carry the legacy input list (HRV trend, TSB, weather, phase) as planner inputs once each is reviewed. Placement follows ADR 0001 (just in time).
- **Target milestone:** M2.
- **Acceptance evidence:** V05 acceptance; each legacy input shown to change the week as reviewed.
- **Owner decision:** Pending.

### LF-23 Daily coaching orchestration and decision rationale
- **Original implementation:** `titan/orchestration/daily_coach.py` (12-step morning routine), `coaching_pipeline.py`, `effect_bus.py`, `engine_registry.py`, `contracts.py`; ADR-0038 (decision rationale), ADR-0058 (decomposition).
- **Original evidence:** 45 test files (daily coach), 17 (registry), 12 (contracts).
- **Current maturity:** Implemented.
- **User benefit:** each morning, one decision with reasons.
- **Scientific dependencies:** inherits those of its engines.
- **Existing limitations:** a 2,742-line orchestrator; debt M0-01-R1 (briefing send races).
- **V8 coverage:** Explicit (V04).
- **Proposed disposition:** REDESIGN.
- **Rationale:** keep the stored, traceable decision of the day and its rationale; rebuild it on the new guarded write path and evidence records rather than a large orchestrator.
- **Target milestone:** M1.
- **Acceptance evidence:** V04 acceptance; each decision stores its inputs and rationale.
- **Owner decision:** Pending.

### LF-24 Race performance forecasting
- **Original implementation:** `TSBEngine.predict_race_day_tsb` (form on race day); `CriticalSpeed.time_to_exhaustion_at_pace`. No race-time predictor found in the source.
- **Original evidence:** covered by TSB and CS tests.
- **Current maturity:** Partially implemented.
- **User benefit:** realistic race targets and pacing.
- **Scientific dependencies:** CS-based predictions are reasonable for 3–21 km; marathon prediction needs other inputs.
- **Existing limitations:** no direct race-time forecast.
- **V8 coverage:** Partial (V06).
- **Proposed disposition:** REDESIGN.
- **Rationale:** build a reviewed forecast from CS (LF-10) with stated uncertainty and distance limits.
- **Target milestone:** M2.
- **Acceptance evidence:** forecast with an uncertainty range; refusal outside the valid distance range.
- **Owner decision:** Pending.

### LF-25 Injury, pain and illness reports as vetoes
- **Original implementation:** Telegram `/injury`; manual entry; governance hard stops.
- **Original evidence:** Telegram tests (49 files).
- **Current maturity:** Implemented.
- **User benefit:** reporting pain or illness changes the plan at once.
- **Scientific dependencies:** none beyond conservative policy.
- **Existing limitations:** tied to Telegram.
- **V8 coverage:** Explicit (V03 illness check-in turns the decision to REST).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** matches V03 and the vetoes in ADR 0001; new code already has illness and pain handling in `logic.py`.
- **Target milestone:** M1.
- **Acceptance evidence:** V03 acceptance; a report revokes outstanding approvals.
- **Owner decision:** Pending.

### LF-26 ML injury-risk and load-prediction models
- **Original implementation:** `titan/science/injury_risk_model.py` (advisory ensemble scaffold), `titan/science/load_prediction_shadow.py` (shadow only), `titan/science/ml_safety.py` (kill switch default ON); ADR-0014, ADR-0032.
- **Original evidence:** 4, 3 and 2 test files; ADR-0014 "Implemented".
- **Current maturity:** Experimental (shadow and advisory only; never athlete-facing).
- **User benefit:** none delivered yet; potential future risk prediction.
- **Scientific dependencies:** would need training data, validation and calibration that a single athlete cannot supply.
- **Existing limitations:** scaffold; kill switch on by default.
- **V8 coverage:** Absent.
- **Proposed disposition:** EXPLICITLY EXCLUDE.
- **Rationale:** gives the athlete nothing today, adds risk and code, and cannot be validated on one person's data. The legacy kill-switch pattern is worth recording as a design lesson. A future ML proposal should start fresh with a validation plan.
- **Target milestone:** —
- **Acceptance evidence:** Owner approval of the exclusion, recorded.
- **Owner decision:** Pending.

### LF-27 Weather forecast and best time to run
- **Original implementation:** `titan/integrations/weather_api.py` (Open-Meteo, no key: 48-hour hourly forecast, dew point, heat stress, training-window score); `titan/features/optimal_time_calculator.py`.
- **Original evidence:** 23 and 11 test files.
- **Current maturity:** Implemented.
- **User benefit:** run at the safest, most comfortable time; heat warnings.
- **Scientific dependencies:** heat-stress bands need review.
- **Existing limitations:** an extra external provider.
- **V8 coverage:** Absent.
- **Proposed disposition:** REDESIGN.
- **Rationale:** clear daily value. It is a separate capability from LF-12: LF-12 is the safety rule, this is a live external data source that can feed it. It is a new network integration, so it needs R2-style authorization and a V8 amendment; the web and briefing would show it (M4).
- **Target milestone:** M4 (fake provider) / R2 (live).
- **Acceptance evidence:** fixture forecasts produce the reviewed advice; offline or failed forecast shows "no forecast", never a default.
- **Owner decision:** Pending.

### LF-28 Nutrition targets, meal timing, glycogen and fueling
- **Original implementation:** `titan/features/nutrition_optimizer.py` (weight-based targets, meal times); `titan/science/glycogen_model.py` (`GlycogenDebtAccumulator`); ADR-0056 (personalization), ADR-0063 (long-run fueling reminder); `fueling_confirmed`, `glycogen_debt` "Active".
- **Original evidence:** 16 and 15 test files.
- **Current maturity:** Implemented.
- **User benefit:** eat enough and at the right time for the training.
- **Scientific dependencies:** energy and carbohydrate targets and the glycogen model need review; the accumulator is the author's model.
- **Existing limitations:** formulas fixed; glycogen debt is an estimate.
- **V8 coverage:** Explicit (V09, "substantial implementation required").
- **Proposed disposition:** REDESIGN.
- **Rationale:** runspector has no nutrition. V09 requires a reviewed method; the legacy code is a requirement source, not an implementation to port.
- **Target milestone:** M3.
- **Acceptance evidence:** V09 acceptance; missing prerequisites (weight, goal) stay visible.
- **Owner decision:** Pending.

### LF-29 Hydration and sweat guidance
- **Original implementation:** fluid terms in `glycogen_model.py`, `governance_engine.py` and thresholds.
- **Original evidence:** within the files above.
- **Current maturity:** Partially implemented.
- **User benefit:** avoid dehydration on long or hot runs.
- **Scientific dependencies:** sweat rate varies widely; needs measured inputs.
- **Existing limitations:** no measured sweat rate.
- **V8 coverage:** Partial (V09).
- **Proposed disposition:** REDESIGN.
- **Rationale:** merge with LF-28 and LF-12; base advice on a simple sweat test the athlete can do.
- **Target milestone:** M3.
- **Acceptance evidence:** advice scales with the athlete's recorded sweat rate and temperature.
- **Owner decision:** Pending.

### LF-30 RED-S and low-energy warnings
- **Original implementation:** `nutrition_optimizer.py` warns on rapid weight loss or low intake (Mountjoy 2018). The keyword hits in `governance_engine.py` are false matches (`required_session`).
- **Original evidence:** nutrition tests.
- **Current maturity:** Partially implemented (a weight-loss heuristic).
- **User benefit:** early warning of a serious health risk.
- **Scientific dependencies:** RED-S is a clinical diagnosis; an app can screen, not diagnose.
- **Existing limitations:** single heuristic.
- **V8 coverage:** Absent.
- **Proposed disposition:** REDESIGN.
- **Rationale:** keep a conservative screen (weight trend, low intake, missed periods if the athlete opts in) that recommends seeing a clinician and never claims a diagnosis. Needs a V09 amendment.
- **Target milestone:** M3.
- **Acceptance evidence:** reviewed screening rules; wording reviewed; no diagnostic language.
- **Owner decision:** Pending.

### LF-31 AI-assisted coaching under deterministic authority
- **Original implementation:** the morning message is built from a structured payload (`daily_coach._build_coaching_payload`, "the LLM explains, the kernel decides"). No LLM client is in the code or `requirements.txt`; ADR-0045 (local LLM backend) is design only; `docs/AI_GOVERNANCE.md`.
- **Original evidence:** ADR-0045 Accepted; no implementation found.
- **Current maturity:** Documentation-only (for the LLM); templated messages implemented.
- **User benefit:** natural explanations and questions answered from the athlete's data.
- **Scientific dependencies:** the AI must not set training; it explains decisions made by code.
- **Existing limitations:** no working AI path.
- **V8 coverage:** Explicit (V04 final authority, V16 fallback without AI).
- **Proposed disposition:** REDESIGN.
- **Rationale:** the principle is carried; the new app already implements it (`web/agent.py` with a tool allowlist, `evidence.py`, decisions in `logic.py`). No provider activation is part of this.
- **Target milestone:** M1 (principle and fallback); provider activation needs its own authorization.
- **Acceptance evidence:** V04/V16 tests: no AI output changes a decision; the app works with AI off.
- **Owner decision:** Pending.

### LF-32 Scientific evidence registry and metric lifecycle
- **Original implementation:** `titan/config/evidence_registry.py` (per-parameter source and evidence level; `METRIC_LIFECYCLE` Active / Under Review / Deprecated); `titan/config/thresholds.py`; model card.
- **Original evidence:** 6 test files (registry), 48 (thresholds).
- **Current maturity:** Implemented.
- **User benefit:** every number the coach uses can be traced to its evidence.
- **Scientific dependencies:** this is the review record itself.
- **Existing limitations:** evidence levels are self-assigned.
- **V8 coverage:** Explicit (V07).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** directly serves V07; carry the structure (parameter, source, level, lifecycle) and fill it through independent review.
- **Target milestone:** M2.
- **Acceptance evidence:** every threshold in the new decision code has a registry entry; a test fails on an unregistered one.
- **Owner decision:** Pending.

### LF-33 Outcome tracking and per-athlete calibration
- **Original implementation:** `titan/science/outcome_tracker.py` (decision → outcome), `titan/science/threshold_adapter.py` (per-athlete offsets, ADR-0052, circuit breaker), `titan/science/rollback_gate.py` (reverts offsets when completion drops).
- **Original evidence:** 13, 5 and 1 test files.
- **Current maturity:** Experimental.
- **User benefit:** thresholds that fit the athlete over time.
- **Scientific dependencies:** self-tuning thresholds need careful validation; risk of drifting into unsafe settings.
- **Existing limitations:** needs long data history; complex.
- **V8 coverage:** Absent.
- **Proposed disposition:** REDESIGN.
- **Rationale:** start by recording outcomes (cheap, useful for review); defer automatic adaptation until reviewed. Hard-stop gates must never adapt (legacy rule, keep).
- **Target milestone:** Later (outcome recording can start with M2).
- **Acceptance evidence:** outcomes recorded per decision; no automatic threshold change without an Owner-approved method.
- **Owner decision:** Pending.

### LF-34 Human overrides and athlete feedback
- **Original implementation:** ADR-0042 (override as first-class invariant); `titan/science/override_signal.py`; override audit log and Telegram override nonces (ADR-0060 D2) in `repositories/governance.py`; API `/coach/overrides`, `/coach/notes`; ADR-0012.
- **Original evidence:** override tests; ADR-0042 Accepted.
- **Current maturity:** Implemented.
- **User benefit:** the athlete stays in charge and can say "not today" or "I feel great".
- **Scientific dependencies:** overrides of safety gates need limits.
- **Existing limitations:** spread across Telegram and API.
- **V8 coverage:** Partial (V03, V04).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** new proposals already need the athlete's yes. Carry the rule that every override is recorded with its reason and that an override can make training easier freely but harder only within reviewed limits.
- **Target milestone:** M1.
- **Acceptance evidence:** override recorded and auditable; an override cannot lift a hard stop.
- **Owner decision:** Pending.

### LF-35 Athlete pattern memory
- **Original implementation:** `titan/science/adaptive_memory.py` (patterns in training history), used from `titan/main.py`.
- **Original evidence:** 3 test files.
- **Current maturity:** Partially implemented.
- **User benefit:** the coach remembers what works for this athlete.
- **Scientific dependencies:** pattern claims must be recomputed, not stored as facts.
- **Existing limitations:** not in the main daily path.
- **V8 coverage:** Absent.
- **Proposed disposition:** REDESIGN.
- **Rationale:** new `facts.py` (computed every time it is read) and `habits.py` already do this better; merge any legacy pattern not covered.
- **Target milestone:** M1.
- **Acceptance evidence:** a list of legacy patterns, each mapped to a new fact or dropped with a reason.
- **Owner decision:** Pending.

### LF-36 Garmin workout creation and scheduling
- **Original implementation:** none. The legacy Garmin integration is read-only; no workout upload or scheduling call exists in `garmin_sync.py`.
- **Original evidence:** absence verified by search.
- **Current maturity:** Not a legacy feature. Legacy TITAN never wrote to Garmin. Scheduling is a V8-native capability of the new base (`planning.py`, `plan.py`, `write_guard.py`).
- **User benefit:** the session appears on the watch.
- **Scientific dependencies:** targets come from LF-11.
- **Existing limitations:** real adapter cannot cancel (D1); placement just in time (ADR 0001).
- **V8 coverage:** Explicit (V08, V12).
- **Proposed disposition:** N/A (not a legacy feature; not counted in the totals).
- **Rationale:** listed only because the directive's checklist names it. Nothing is carried forward from legacy; the requirement already exists in V8 (V08, V12) and is governed there, including the D1 cancellation limit.
- **Target milestone:** M2 (fake) / R2 (live, separately authorized).
- **Acceptance evidence:** V08 and V12 acceptance.
- **Owner decision:** Pending.

### LF-37 Telegram briefing, commands and alerts
- **Original implementation:** `titan/integrations/telegram_bot.py` (1,562 lines): morning briefing; commands `/today`, `/week`, `/stats`, `/recovery`, `/nutrition`, `/sync`, `/stop`, `/consent`, `/activities`, `/drift`, `/shoes`, `/calibration`, `/manual_entry`, `/injury`, `/time_trial`; inline override buttons with nonces; per-chat rate limiting; trusted sender check; `alert_operator`.
- **Original evidence:** 49 test files; debt M0-01-R1 (#1264, briefing send races, partly fixed).
- **Current maturity:** Implemented.
- **User benefit:** the plan comes to the athlete; quick reporting from the phone.
- **Scientific dependencies:** none.
- **Existing limitations:** polling thread; exactly-once delivery not possible.
- **V8 coverage:** Explicit (V11, "substantial implementation required").
- **Proposed disposition:** REDESIGN.
- **Rationale:** carry the command set as a requirement list (most map to web views); rebuild the briefing on the current decision and the guarded effect path, with unknown-send handling. No live Telegram until R2C.
- **Target milestone:** M4 (fake) / R2 (live).
- **Acceptance evidence:** V11 acceptance; each legacy command mapped to a new command or web view.
- **Owner decision:** Pending.

### LF-38 Web dashboard and HTTP API
- **Original implementation:** `titan/api/main.py` (FastAPI): `/health`, `/readyz`, CSRF token, `/auth/login`, `/auth/refresh`, `/auth/logout`, `/athletes/{id}/dashboard`, `/coach/notes`, `/coach/overrides`; Prometheus endpoint.
- **Original evidence:** 21 test files (API), 17 (auth).
- **Current maturity:** Partially implemented (one dashboard route; mostly coach and auth).
- **User benefit:** see the day, the week and trends in a browser.
- **Scientific dependencies:** none.
- **Existing limitations:** the API mostly serves multi-athlete coaching (LF-50).
- **V8 coverage:** Explicit (V10, V15).
- **Proposed disposition:** REDESIGN.
- **Rationale:** new `web/` is the athlete interface; keep `/health`-style readiness checks for V14 and drop the coach-oriented API with LF-50.
- **Target milestone:** M4.
- **Acceptance evidence:** V10 acceptance.
- **Owner decision:** Pending.

### LF-39 Terminal menu, setup wizard and operator console
- **Original implementation:** `titan/ui/menu_system.py` (daily plan, data browser, nutrition planner, plan browser, shoe selector, settings), `titan/ui/setup_wizard.py` (saves credentials to `config_secrets.py`), `titan/ui/operator_console.py` (dashboard services, kill-switch view).
- **Original evidence:** 5, 6 and 7 test files; ADRs 0010–0013.
- **Current maturity:** Implemented.
- **User benefit:** quick terminal access; first-run setup; operator checks.
- **Scientific dependencies:** none.
- **Existing limitations:** the wizard writes credentials to a Python file, which the new security model forbids.
- **V8 coverage:** Partial (V10).
- **Proposed disposition:** REDESIGN.
- **Rationale:** new `cli.py` and `onboarding.py` replace menu and wizard without storing passwords. Fold operator checks (sync state, unknown effects, policy) into a `status` command.
- **Target milestone:** M4.
- **Acceptance evidence:** the legacy menu items mapped to CLI or web; no credential written to disk except the provider session token.
- **Owner decision:** Pending.

### LF-40 Greek-language interface
- **Original implementation:** Greek CLI labels (for example "Σημερινό Πλάνο", debt E2E-01), Greek ADR and consent texts, `docs/οδηγος.docx`.
- **Original evidence:** `TECHNICAL_DEBT.md` E2E-01; ADR-0079 in Greek.
- **Current maturity:** Implemented (partially, mixed with English).
- **User benefit:** the athlete reads the app in their own language.
- **Scientific dependencies:** none.
- **Existing limitations:** strings are inline, not in a translation layer.
- **V8 coverage:** Absent.
- **Proposed disposition:** REDESIGN.
- **Rationale:** runspector is English only. A personal app in the athlete's language is a real usability gain; add a translation layer with Greek as a supported language. Needs a V10 amendment.
- **Target milestone:** M4.
- **Acceptance evidence:** every athlete-facing string translatable; Greek review by the Owner.
- **Owner decision:** Pending.

### LF-41 Training history and long-term storage
- **Original implementation:** `titan/core/database.py`, `schema.py` (single schema source), repositories, migrations v1–v31.
- **Original evidence:** 124 test files import the database module.
- **Current maturity:** Implemented.
- **User benefit:** years of history for trends and baselines.
- **Scientific dependencies:** none.
- **Existing limitations:** large migration ladder.
- **V8 coverage:** Explicit (V01–V05 depend on it).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** new `store.py` (SQLite) holds history; carry the requirement that all legacy data kinds (laps, weight, HRV, sleep, check-ins, decisions, overrides) have a home, and offer a one-time import of legacy data (LF-49).
- **Target milestone:** R1 (store) / M1 (missing data kinds).
- **Acceptance evidence:** a table of legacy tables and their new home or reason for dropping.
- **Owner decision:** Pending.

### LF-42 PostgreSQL backend and backend parity
- **Original implementation:** `titan/core/persistence.py` (`PostgreSQLAdapter`), `PostgreSQLDatabaseManager`, `docs/PARITY_MATRIX.md`, ADR-0044, Alembic.
- **Original evidence:** 9 test files (persistence); parity matrix Accepted.
- **Current maturity:** Implemented.
- **User benefit:** none for a single athlete; needed only for multi-user hosting.
- **Scientific dependencies:** none.
- **Existing limitations:** doubles the persistence surface.
- **V8 coverage:** Absent.
- **Proposed disposition:** EXPLICITLY EXCLUDE.
- **Rationale:** a local single-athlete app is simpler and safer on one SQLite file; the writer lock and recovery anchor are built for it.
- **Target milestone:** —
- **Acceptance evidence:** Owner approval of the exclusion, recorded.
- **Owner decision:** Pending.

### LF-43 Verified backup, restore and recovery drills
- **Original implementation:** verified backups with integrity checks in `repositories/operations.py` (AGENTS DR-02); restore drill; `docs/RUNBOOK_DR.md`, `docs/runbooks/database-recovery.md`; debt BKP-NEW-04, DR-NEW-06 (a restore keeps consent withdrawals).
- **Original evidence:** backup tests; runbooks.
- **Current maturity:** Implemented.
- **User benefit:** no data loss; safe recovery after a crash or disk failure.
- **Scientific dependencies:** none.
- **Existing limitations:** none known beyond the recorded debt items.
- **V8 coverage:** Explicit (V13).
- **Proposed disposition:** REDESIGN.
- **Rationale:** new `portable_backup.py` and the recovery anchor cover more (no replay of effects). Carry two legacy rules: a restore drill that verifies a backup, and a restore never undoes a consent withdrawal.
- **Target milestone:** M5.
- **Acceptance evidence:** V13 acceptance plus a restore-drill test and a withdrawal-survives-restore test.
- **Owner decision:** Pending.

### LF-44 Durable worker, scheduled routines and restart recovery
- **Original implementation:** `titan/worker/__init__.py` (1,763 lines), `orchestration/routine_runner.py`, `coaching_scheduler.py`; routine claims (ADR-0060 D1, INV-15).
- **Original evidence:** worker tests; ADR-0060.
- **Current maturity:** Implemented.
- **User benefit:** the morning routine runs without the athlete doing anything.
- **Scientific dependencies:** none.
- **Existing limitations:** unattended effects (Telegram sends) raced (M0-01-R1).
- **V8 coverage:** Explicit (V14).
- **Proposed disposition:** REDESIGN.
- **Rationale:** unattended execution is not authorized now (D3). Carry the durable claim per routine and catch-up after downtime as requirements for when it is.
- **Target milestone:** M5 / R3.
- **Acceptance evidence:** V14 acceptance; restart mid-routine leaves no duplicate or lost effect.
- **Owner decision:** Pending.

### LF-45 Audit trails
- **Original implementation:** coach audit log (T5-111), override audit log, governance decisions with outcomes, structured events (`titan/core/structured_events.py`).
- **Original evidence:** access and governance repository tests.
- **Current maturity:** Implemented.
- **User benefit:** the athlete can see what the app did and why.
- **Scientific dependencies:** none.
- **Existing limitations:** spread over several tables.
- **V8 coverage:** Partial (V13, V15).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** new `writer_events`, evidence records and proposal history cover effects; add decisions and overrides to the same reviewable trail.
- **Target milestone:** M5.
- **Acceptance evidence:** every decision, override and effect is listed with time and reason.
- **Owner decision:** Pending.

### LF-46 Authentication, sessions and secret handling
- **Original implementation:** `titan/api/auth.py` (JWT, bcrypt, refresh rotation, replay revokes all sessions per AUTH-NEW-02/03), login lockout (HD-04), CSRF, Fernet-encrypted Garmin token, `titan/utils/secrets.py` (redaction); `docs/THREAT_MODEL.md`, `SECURITY.md`.
- **Original evidence:** 17 test files (auth); threat model.
- **Current maturity:** Implemented.
- **User benefit:** only the athlete can see and change their data.
- **Scientific dependencies:** none.
- **Existing limitations:** built for multi-user hosting.
- **V8 coverage:** Explicit (V15).
- **Proposed disposition:** REDESIGN.
- **Rationale:** new app binds to localhost and uses an owner session token for remote access. Carry lockout after failed logins, secret redaction in logs, and refresh-replay protection if remote access is enabled.
- **Target milestone:** R1–R3 (continuous).
- **Acceptance evidence:** V15 acceptance; tests for lockout and redaction.
- **Owner decision:** Pending.

### LF-47 Consent and its withdrawal
- **Original implementation:** `docs/consent/v1.md`; Telegram `/consent`, `/stop`; ADR-0079 (withdrawal always applies); consent records in `repositories/access.py`.
- **Original evidence:** ADR-0079 Accepted; DR-NEW-06.
- **Current maturity:** Implemented.
- **User benefit:** clear control over data use.
- **Scientific dependencies:** none.
- **Existing limitations:** designed for other athletes' consent.
- **V8 coverage:** Partial (V15; V04 mentions current consent).
- **Proposed disposition:** REDESIGN.
- **Rationale:** for a single owner, keep consent to external providers (Garmin, Telegram, AI) as an explicit, revocable setting, with "withdrawal always applies".
- **Target milestone:** M5.
- **Acceptance evidence:** withdrawing consent stops the related effects at once and survives restore.
- **Owner decision:** Pending.

### LF-48 Observability, degraded mode and operator alerts
- **Original implementation:** `titan/observability/metrics.py` (JSON logs, Prometheus), degraded-mode state (HD-06), `alert_operator`, `docs/SLO.md`.
- **Original evidence:** 4 test files; SLO document.
- **Current maturity:** Implemented.
- **User benefit:** the athlete knows when data is stale or something failed.
- **Scientific dependencies:** none.
- **Existing limitations:** Prometheus needs a server.
- **V8 coverage:** Partial (V14).
- **Proposed disposition:** REDESIGN.
- **Rationale:** keep a visible degraded state and local structured logs; drop the Prometheus endpoint for a personal app.
- **Target milestone:** M5.
- **Acceptance evidence:** stale data or a failed sync is shown in the app with its age.
- **Owner decision:** Pending.

### LF-49 Data export, import and portability
- **Original implementation:** `titan/core/athlete_lifecycle.py` (export, deletion, 30-day purge; tables discovered from the schema); manual time trials and CS calibration import.
- **Original evidence:** 9 test files; debt ING-NEW-02 (laps missing from export, fixed).
- **Current maturity:** Implemented.
- **User benefit:** the athlete owns their data and can leave.
- **Scientific dependencies:** none.
- **Existing limitations:** none known.
- **V8 coverage:** Partial (V13).
- **Proposed disposition:** CARRY FORWARD.
- **Rationale:** carry full export (every table that holds athlete data, found from the schema) and add a one-time import of legacy TITAN data.
- **Target milestone:** M5.
- **Acceptance evidence:** export round-trip test; a test that a new table is exported without code changes.
- **Owner decision:** Pending.

### LF-50 Multi-athlete and coach roles
- **Original implementation:** ADR-0054 (coach-athlete RBAC), ADR-0046, ADR-0067 (activation), `repositories/access.py`, `docs/runbooks/multi-athlete.md`.
- **Original evidence:** ADR-0067 Accepted 2026-10-16; access tests.
- **Current maturity:** Implemented.
- **User benefit:** a coach could follow several athletes.
- **Scientific dependencies:** none.
- **Existing limitations:** large security surface.
- **V8 coverage:** Absent (V01 is single-athlete).
- **Proposed disposition:** EXPLICITLY EXCLUDE.
- **Rationale:** outside the personal app's purpose and V01; removes a whole class of authorization risk. Re-propose as a separate product decision if wanted.
- **Target milestone:** —
- **Acceptance evidence:** Owner approval of the exclusion, recorded.
- **Owner decision:** Pending.

### LF-51 Shoe and equipment tracking
- **Original implementation:** `gear_usage` in `repositories/training.py`; Telegram `/shoes`; menu shoe selector; `titan/core/equipment.py` (`EquipmentManager`, not imported by the running code).
- **Original evidence:** 2 test files.
- **Current maturity:** Partially implemented.
- **User benefit:** know when shoes are worn out; pick shoes for the session.
- **Scientific dependencies:** shoe-mileage limits are rules of thumb.
- **Existing limitations:** manager class unwired.
- **V8 coverage:** Absent.
- **Proposed disposition:** REDESIGN.
- **Rationale:** small but liked feature; read gear from Garmin and show mileage in the web interface. Needs a V10 amendment.
- **Target milestone:** M4.
- **Acceptance evidence:** mileage per shoe from fixtures; a wear reminder.
- **Owner decision:** Pending.

### LF-52 Docker and service deployment stack
- **Original implementation:** `Dockerfile`, `docker-compose.yml`, `docker-compose.release.yml`, `docs/titan.service`, `docs/SYSTEMD_SETUP.md`, ADR-0057, `launcher/`.
- **Original evidence:** deployment docs and runbooks.
- **Current maturity:** Implemented.
- **User benefit:** always-on hosting.
- **Scientific dependencies:** none.
- **Existing limitations:** multi-container, PostgreSQL-oriented.
- **V8 coverage:** Absent (V14 needs unattended operation, not this stack).
- **Proposed disposition:** EXPLICITLY EXCLUDE.
- **Rationale:** the new app is one local process; deployment for V14 will be designed in M5 and R3 and approved then. No production deployment is authorized now.
- **What is not excluded:** only this Docker/PostgreSQL stack. The requirements for deployment, unattended operation, restart and downtime recovery (V14), backup and restore (V13, LF-43), monitoring (LF-48) and operational reliability in R3 all stay in force.
- **Target milestone:** —
- **Acceptance evidence:** Owner approval of the exclusion, recorded.
- **Owner decision:** Pending.

### LF-53 Other wearables and multisport adapters
- **Original implementation:** `titan/integrations/biometric_source.py` (boundary contract only; Polar, Whoop and COROS are "Phase 9+"); ADR-0016.
- **Original evidence:** 1 test file (contract).
- **Current maturity:** Documentation-only.
- **User benefit:** use with other devices or sports.
- **Scientific dependencies:** sport-specific models.
- **Existing limitations:** no provider implemented.
- **V8 coverage:** Absent.
- **Proposed disposition:** EXPLICITLY EXCLUDE.
- **Rationale:** the athlete uses Garmin and runs; an abstraction with no second provider adds cost now. Keep the Garmin adapter behind the D2 capability contract so another provider can be added later.
- **Target milestone:** —
- **Acceptance evidence:** Owner approval of the exclusion, recorded.
- **Owner decision:** Pending.

## 5. Continuity analysis (directive section 9.4)

### 5.1 What the runspector-first base would lose without action

Runspector today has no: HRV-guided gate set (LF-05, LF-18), CTL/ATL/TSB
(LF-08), critical speed (LF-10), heat compensation and weather (LF-12, LF-27),
nutrition, fueling, hydration or RED-S screen (LF-28 to LF-30), Telegram
(LF-37), shoe tracking (LF-51), Greek interface (LF-40), evidence registry
(LF-32), outcome recording (LF-33) or legacy data import (LF-49). These are
functional regressions unless planned.

### 5.2 Missing from V8 (proposed amendments, not made here)

V8 does not name: heat and humidity compensation (LF-12), weather and best
time to run (LF-27), RED-S screening (LF-30), Greek language support (LF-40),
shoe tracking (LF-51), legacy data import (LF-49, partly V13) and the gate
catalogue as an explicit list (LF-18). Each would be raised as a separate,
traceable V8 amendment for Owner approval.

### 5.3 Scientific functionality that needs revalidation

LF-04, LF-05, LF-06, LF-07, LF-08 (TRIMP), LF-09, LF-10 (extensions), LF-11,
LF-12, LF-14, LF-15, LF-16, LF-18 (HEURISTIC thresholds), LF-21, LF-24,
LF-28 to LF-30 and LF-33. None of them is accepted as valid because it exists
or has tests. The legacy registry's own "Under Review" marks (TRIMP,
efficiency, biomechanics, durability) are kept as such.

### 5.4 Redesign instead of copy

Readiness (one verdict, not several scores), zones (one model with a declared
source), the decision path (rules in one ordered list instead of a priority
engine plus governors), the briefing (built on the guarded effect path), and
memory (computed facts instead of stored patterns).

### 5.5 Legacy behaviour the new security model makes unacceptable

- Credentials saved to `config_secrets.py` by the setup wizard (LF-39).
- Background threads that cause external effects without approval (LF-02
  background sync is read-only and acceptable later; LF-37 and LF-44 sends are
  not, until authorized).
- Fail-open defaults found in legacy debt (XA-T04: unknown ACWR reads GREEN;
  BKP-NEW-05: gate guard checked by name only).
- A second persistence backend and multi-user API (LF-42, LF-50) widening the
  authorization surface.

### 5.6 Blocked by real provider limits

- Removing, swapping or moving a Garmin calendar entry (D1). Affects plan
  changes after placement (LF-22, LF-36).
- Exactly-once Telegram delivery is not possible (LF-37); unknown sends must be
  handled, not retried blindly.
- Garmin's API is unofficial and may change (LF-02).

### 5.7 Consolidation opportunities

- LF-04 + LF-07 + LF-17 → one readiness verdict.
- LF-18 + LF-19 → one ordered rule list.
- LF-11 + LF-12 → one zone model with environmental adjustment.
- LF-13 + LF-15 → one aerobic-efficiency trend.
- LF-28 + LF-29 + LF-30 → one nutrition and fueling module.
- LF-35 → existing `facts.py`/`habits.py`.

### 5.8 Omissions that would most reduce usefulness

In order: the safety gate catalogue (LF-18) and HRV/RHR/sleep signals (LF-05,
LF-06); training load and form (LF-08); nutrition and fueling (LF-28); the
Telegram briefing (LF-37); critical speed and race targets (LF-10, LF-24);
heat and weather advice (LF-12, LF-27); the Greek interface (LF-40).

## 6. Next steps (none authorized by this document)

1. Independent review of this matrix.
2. Owner disposition of each row, especially the five EXPLICITLY EXCLUDE rows.
3. For accepted rows that V8 does not cover, separate V8 amendment proposals.
4. Before each M1–M5 unit starts, its accepted rows become that unit's
   requirement list.
