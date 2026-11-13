# ADR 0001: Weekly plan approval versus daily execution authorization

- **Status:** DIRECTION DECIDED, IMPLEMENTATION NOT AUTHORIZED.
  Owner decision D3 (2026-11-13) chose Option B as the target, with the
  changes below, reached through Option C first. Neither stage is authorized
  for implementation by this ADR or by R1-01A. Nothing here is implemented.
- **Date:** 2026-11-13 (proposed); revised the same day for D3.
- **Scope:** R1-01A behaviour question BC-2 (`tests/TITAN_BEHAVIOUR_CHANGES.md`).
- **Current behaviour (kept until a stage is authorized):** fail closed. An
  approval is bound to an evidence fingerprint that includes the date
  (`write_guard._fingerprint`). A proposal approved on one day cannot be applied
  or undone on a later day; a new proposal and a new approval are needed.

## Context

What the code does today (verified in the source on `c4559f4`, unchanged in
later R1-01A commits except where noted):

- An approval is a one-shot grant (`writer_grants`) for one proposal, one action
  (`apply` or `undo`), one sealed content digest, one writer revision and
  epoch. `write_guard.effect` re-validates before every external call: the grant
  revision and digest, the current evidence fingerprint, and the native daily
  decision. Undo that would put a session back is also validated as an apply.
- A weekly proposal is applied in one go: every session of the week is uploaded
  and scheduled at that moment. Nothing is placed later, day by day.
- Every external effect is recorded first as `unknown` in `writer_events`,
  anchored outside the database, and confirmed after. An unclear outcome stays
  `unknown` and blocks policy upgrades until reconciled.
- With the pinned Garmin library (garminconnect 0.3.20) the app **cannot
  remove** a calendar entry: the library has no conditional cancellation, so
  `owner_target` refuses every removal (BC-1, Owner decision D1). Since D2 such
  proposals are refused when filed. A session placed on the watch stays there
  unless the athlete removes it in Garmin Connect.
- Since D4, a confirmed, complete undo closes a proposal (`undone`, terminal).

The no-removal point matters most. If a whole week is placed on Sunday and the
athlete falls ill on Tuesday, the app cannot take Thursday's hard session off.
It can only say so.

## Problem

1. An athlete who approved an unchanged week on Sunday must approve again on
   Monday if the apply did not happen on Sunday, and cannot undo after midnight.
2. A weekly approval must never outlive new safety evidence: illness, injury,
   pain, poor recovery, or a changed profile.
3. Sessions already placed cannot be withdrawn by the app (real adapter).

## Options considered

- **A, day-bound grant (status quo).** Strongest per effect; poor for weekly
  plans; with the real adapter the whole week is still placed at once.
- **B, bounded weekly grant with daily revalidation and just-in-time
  placement.** One approval per week; each placement re-checks that day.
- **C, plan acceptance plus a one-tap daily execution approval.** Acceptance
  carries no authority; each training day gets a normal day-bound grant for
  that one session.

The full comparison is in this file's history (revision of 2026-11-13, before
D3).

## Decision (Owner D3)

Target: **Option B with modifications**, reached in two stages. Neither stage
is authorized by this ADR. Each needs its own authorized R1 unit.

### Stage 1: Option C, just-in-time placement

- The athlete **accepts** the week. Acceptance is a record of agreement with
  the plan and carries no authority to cause any external effect.
- A session is placed **on its own training day by default**, after that day's
  safety check passes, with a one-tap day-bound grant for that one session
  (today's mechanism, unchanged).
- The whole week is never scheduled ahead.
- Placement runs only when the athlete opens the app or asks. No unattended or
  background placement (that is an R1-01B default-deny matter and needs its own
  approval).

### Stage 2: Option B, bounded weekly grant

Only after Stage 1 has run and an independent review has passed.

- The athlete approves the week once. The grant licenses placing each listed
  session, and only that session, on its own day, after that day's check.
- **Window:** at most 7 consecutive 24-hour periods from the moment of
  approval, and never past the end of the plan's last day (in the athlete's
  time zone, `RUNSPECTOR_TZ`, stored as UTC bounds). Whichever ends first
  ends the grant.

### A plan approved before its first training day

Resolved as follows, so that the plan stays usable and the window never
grows:

1. Acceptance can be given at any time while the plan is valid. It carries no
   authority, so it has no window.
2. The authority grant is not issued with an early acceptance. The app asks for
   it (one tap, showing the unchanged sealed session list) no earlier than the
   start of the day before the first training day.
3. The 7 × 24-hour clock starts when that grant is given, not when the plan was
   accepted. A grant can therefore never reach past approval + 7 × 24 hours, and
   never past the plan's last day.
4. Sessions that fall after the grant ends need a new grant, shown the same
   way. If the sealed content changed, they need a new proposal.

Stage 1 needs none of this: each grant is day-bound.

## Required controls (both stages, tested before either is authorized)

1. **Scope.** A grant names exactly what it licenses: the sealed session list
   (kind, day, size), for this athlete, under this policy, and nothing else.
2. **Acceptance separate from authority.** Agreeing with a plan never permits
   an upload, schedule or cancel.
3. **Durable authorization, revocation and expiry.** Grants, their
   not-before and expiry bounds, revocations and their reasons are stored in
   the database and covered by the external recovery anchor, as today. The
   Owner can revoke at any time.
4. **Daily safety.** Every effect re-checks readiness and safety for the
   session's own day, with that day's evidence, inside the writer lock.
5. **Vetoes.** Illness, injury, a pain check-in, a readiness decision below the
   session's intensity, or missing current evidence refuse the effect and
   **revoke** the rest of the grant. They never only postpone it.
6. **Missing, stale or contradictory evidence** is treated as a veto: refuse
   and revoke.
7. **Material change.** Any change to the sealed content, the athlete profile,
   the writer policy, the owner or the writer epoch revokes the grant.
8. **No past-day execution.** A day that has passed is never executed or
   undone.
9. **Per-session claims.** A partly executed week keeps a claim per session; a
   resumed placement touches only sessions whose day is still ahead and whose
   claim is free.
10. **Idempotent recovery.** A crash mid-effect leaves `unknown`, never an
    automatic retry, exactly as today.
11. **Fail-closed reconciliation.** An uncertain provider outcome blocks
    further effects on that session until reconciled.

## Veto, revocation and what is already on the watch

- A veto blocks the effect and revokes the remaining grant. A new proposal for
  the remaining days needs a new approval.
- **Revocation is not rollback.** It stops future effects. It does not remove
  anything already placed, and the app never shows a completed Garmin operation
  as undone.
- When a veto or revocation leaves a session on the watch that should not be
  done, the app warns the athlete as soon as it knows, names the session and
  day, and tells them to remove it in Garmin Connect (the app cannot, D1).
- Revalidation cannot stop an athlete from following a workout already on the
  watch. The app does not claim it can.

## Trade-off: placement time, watch sync and convenience

- **Same-day placement (the default)** uses the freshest evidence: the check
  runs on the training day itself. The cost is that the watch must sync after
  placement before the run. An athlete who runs early, before opening the app,
  will not have the session on the watch.
- **Placement the day before** would be more convenient for early runs, but the
  check would then use the previous day's evidence, and the session would sit
  on the watch overnight where the app cannot take it off. Stage 1 does not
  offer it. Allowing it later is an Owner decision.
- Either way, the app tells the athlete when a session is placed and that the
  watch needs to sync.

## Not decided here

- Implementation of either stage, its schema migration and its tests.
- Any background or unattended placement.
- Removal, swap or move with the real adapter (D1: needs a provider
  assessment and its own Owner decision).

## Decision log

- 2026-11-13 proposed: Options A, B, C; recommendation B via C.
- 2026-11-13 Owner D3: Option B target with the modifications above; Stage 1 =
  Option C with same-day default placement; Stage 2 window at most 7 × 24 hours
  and within the plan; independent review before Stage 2; implementation
  deferred and not authorized.
