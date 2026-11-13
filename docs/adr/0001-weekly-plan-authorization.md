# ADR 0001: Weekly plan approval versus daily execution authorization

- **Status:** PROPOSED. Not approved. Nothing here is implemented.
- **Date:** 2026-11-13
- **Scope:** R1-01A behaviour question BC-2 (`tests/TITAN_BEHAVIOUR_CHANGES.md`).
- **Current behaviour (kept until the Owner decides):** fail closed. An approval
  is bound to an evidence fingerprint that includes the date
  (`write_guard._fingerprint`). A proposal approved on one day cannot be applied
  or undone on a later day; a new proposal and a new approval are needed.

## Context

What the code does today (verified in the source on `c4559f4`):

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
  `owner_target` refuses every removal (BC-1). A session placed on the watch
  stays there unless the athlete removes it in Garmin Connect.

The last point matters most for this decision. If a whole week is placed on
Sunday and the athlete falls ill on Tuesday, the app can no longer take
Thursday's hard session off. Today it can only say so.

## Problem

1. An athlete who approved an unchanged week on Sunday must approve again on
   Monday if the apply did not happen on Sunday, and cannot undo after midnight.
2. A weekly approval must never outlive new safety evidence: illness, injury,
   pain, poor recovery, or a changed profile.
3. Sessions already placed cannot be withdrawn by the app (real adapter).

## Requirements for any option

- R1. A grant names exactly what it licenses: the sealed session list (kind,
  day, size), for this athlete, under this policy. Nothing else.
- R2. Plan acceptance (the athlete agrees with the plan) is separate from
  permission to cause an external effect (upload, schedule, cancel).
- R3. Every external effect re-checks daily readiness and safety for the
  session's own day, with today's evidence, inside the writer lock.
- R4. Vetoes (illness, injury, pain check-in, readiness decision below the
  session's intensity, missing current evidence) refuse the effect and
  **revoke** the remaining grant. They never only postpone it.
- R5. A material change revokes the grant: any change to the sealed content,
  the athlete profile, the writer policy, the owner, or the writer epoch.
- R6. A grant expires at the end of the plan's last day (in the athlete's
  configured time zone, `RUNSPECTOR_TZ`, stored as UTC bounds) and at most 7 days after approval. The Owner can
  revoke it at any time.
- R7. A day that has passed is never executed or undone. A partially executed
  week keeps per-session claims; a resumed apply touches only sessions whose
  day is still ahead and whose claim is free.
- R8. Grants, revocations and every effect are durable in the database and
  covered by the external recovery anchor, as today. A crash mid-effect leaves
  `unknown`, never a retry, exactly as today.
- R9. An uncertain provider outcome blocks further effects on that session
  until reconciliation, as today.

## Options

### Option A: keep the day-bound grant (status quo)

Approval valid only on the day it is given; re-propose otherwise.

- Security: strongest. Every effect is backed by an approval given with that
  day's evidence.
- Implementation: none.
- Usability: poor for weekly plans. A week approved late on Sunday and applied
  on Monday, or any undo after midnight, needs a new proposal. With the real
  adapter, all sessions are placed at once, so a later safety change cannot be
  acted on by the app anyway.

### Option B: bounded weekly grant, daily revalidation, just-in-time placement (recommended)

The athlete approves the week once. The grant (R1, R6) licenses placing each
listed session, and only that session, no earlier than the day before its own
day. Each placement runs the full daily check for that session (R3). A veto or
material change revokes the rest of the grant (R4, R5) and produces a new
proposal for the remaining days, which needs a new approval.

- The evidence fingerprint is split. The **authority** part (sealed content,
  profile, policy, owner, epoch) is bound to the grant. The **safety** part
  (daily metrics, check-ins, decision) is not bound; it is re-evaluated at each
  effect and can only refuse, never extend.
- Placement is on demand (when the app is opened, or the athlete asks) in R1.
  A background scheduler that places sessions unattended is outside R1-01A and
  would need its own approval (it belongs to the R1-01B default-deny boundary).
- Undo of a placed session stays limited by BC-1: with the real adapter the app
  cannot remove it. Just-in-time placement makes that limit matter much less,
  because a future hard session is not on the watch until the day before.
- Security: close to A for each effect (daily check on each one), with a wider
  window of authority (up to 7 days), bounded by scope, expiry, automatic
  revocation and the Owner's revocation.
- Implementation: moderate. New grant columns (scope list, not-before/expiry,
  revoked_at, reason); split fingerprint; per-session placement in
  `plan.apply`; revocation on veto; migration; tests for every requirement,
  including midnight boundaries and a crash between placement steps.
- Usability: one approval per week; one-tap or automatic placement per day;
  a new prompt only when something changed.

### Option C: plan acceptance plus a one-tap daily execution approval

The athlete accepts the week (no external authority). Each day that has a
session, the app asks one question: "Put today's session on the watch?"
That answer is a normal day-bound grant for that one session.

- Security: as strong as A per effect; acceptance carries no authority.
- Implementation: smaller than B. Acceptance is a new record type without
  authority; the daily grant reuses today's mechanism unchanged.
- Usability: one tap per training day, but no repeated review of the plan.
  Works well with the real adapter's no-removal limit, since nothing is placed
  ahead.

## Recommendation

**Option B**, delivered in two steps, with C as the fall-back if the Owner
prefers no standing authority at all:

1. First (smaller, could follow R1-01A): just-in-time per-session placement
   with the existing day-bound grant, which is Option C. This alone removes the
   "whole week placed on Sunday" risk while the adapter cannot remove entries.
2. Then: the bounded weekly grant of Option B on top, once the requirements
   above have tests.

Neither step is authorized by this ADR. The current fail-closed behaviour stays
until the Owner records a decision.

## Decision needed from the Owner

- Choose A, B (with the two steps) or C as the target behaviour.
- Confirm the maximum grant window (proposed: end of plan, at most 7 days).
- Confirm the vetoes in R4 are complete, or add to them.
- Assign the work to an authorized R1 unit; it is not part of R1-01A.
