# Writer contracts (implementation description)

**This document has no authority of its own.** It describes how the guarded
writer implements the governing sources and points to them. The sources that govern are:

- the Owner directives and decisions (2026-11-13, including Option A of R3-02);
- D1–D7 (`docs/PROVENANCE.md`, `tests/TITAN_BEHAVIOUR_CHANGES.md` BC-1…BC-5);
- `docs/adr/0001-weekly-plan-authorization.md`.

Where this text and a source disagree, the source wins. Report the conflict;
do not resolve it here. Code is cited by symbol.

`tests/test_writer_contract_completeness.py` keeps this file in step with the code:

- every `effect(...)` operation in `src/runspector` needs a section `## Effect `<op>`` here;
- a section here for an operation the code no longer has fails;
- a provider write call outside an `effect(...)` block fails.

## Outcome categories

These are conceptual categories only. They add no production state.

- **Confirmed success:** `writer_events.outcome='confirmed'`. Set only on the
  success path of `write_guard.effect`, and only after the operation's own
  receipt check below passes.
- **Proven no-effect:** a decisive refusal. A `write_guard.Denied` is raised
  before the call, or the conditional call answers exactly `False`. It may
  also be an exception that `plan._created_nothing` classifies as "nothing
  sent" (see Known limitation).
- **Unknown:** everything else. The event stays `outcome='unknown'`. Claims go
  to `'sending'`/`'unknown'`, and the reaper never frees those. Nothing is
  re-sent. An operator reconciles against Garmin; the app never decides it
  (`write_guard.recovery_status`, `write_guard.uncertain_effects`).

Every effect runs under `write_guard.controlled` (an owner grant, single use,
bound to revision, epoch, digest and policy) and `write_guard.effect` (which
re-validates the grant and appends an anchor and event before the call).

**Real adapter, and why most guarantees below are synthetic.** The pinned
garminconnect 0.3.20 has neither `conditional_unschedule_workout` nor
`conditional_schedule_workout` (`garmin.OPTIONAL_CLIENT_CAPABILITIES`).

- Removal, swap, move and restoration are refused up front under D1/D2
  (`garmin.can_cancel_safely`, `garmin.can_restore_safely`,
  `plan._refuse_unless_removable`).
- Every statement about those two calls holds only for the fake adapter
  (`tests/conftest.py::FakeGarmin`).
- For upload, schedule and push, the receipt rules are enforced in our code.
  What a real Garmin answer means is not independently verified beyond the
  field names used.

## Effect `upload`

Wrapper: `garmin.upload_workout`. Caller: `plan.apply`.

| | |
|---|---|
| A. Provider returns | `client.upload_running_workout(...)` answer. |
| B. Contract allows | Success only with a valid `workoutId` (`write_guard.receipt_id`: a non-bool int 1…2^63-1, or its canonical decimal string). Any other answer (malformed, truthy, falsy, non-dict) proves nothing: the workout may exist. |
| C. TITAN records / does | Valid id: event confirmed, claim `done`, item `workout_id`, then the item is scheduled. No valid id: `write_guard.IncompleteReceipt`, event `unknown`, claim `unknown`, `upload_unknown`; never uploaded again; no schedule, no push. Exception: claim released only if `plan._created_nothing`, otherwise `unknown`. |

## Effect `schedule`

There are two wrappers on this one operation. They do not share a contract.

### Ordinary scheduling: `garmin.schedule` (caller `plan._place`)

| | |
|---|---|
| A. Provider returns | `client.schedule_workout(workout_id, day)` answer. |
| B. Contract allows | Success only with a valid `workoutScheduleId`. This proves that an entry was filed. It does not prove that the entry is still there later, or what content it holds. Content is checked separately by `garmin.verify` before scheduling and again after. |
| C. TITAN records / does | Valid id: event confirmed, schedule claim `done`, item `schedule_id`, then a push request. No valid id: `IncompleteReceipt`, event `unknown`, claim `unknown`, `schedule_unknown`; never scheduled again. Exception: as for upload. |

### Conditional restoration: `garmin.restore_schedule` (caller `plan._restore_replaced`, undo only)

Preconditions, all checked before the call:

- the restored workout is this proposal's replaces entry and has a durable
  record (`write_guard._restored_session`);
- today's native decision and check-in allow it (`write_guard.restore_refusal`,
  checked again in `effect`);
- the read-back content matches the approved spec
  (`garmin.verified_content` → `garmin.content_digest`);
- the effect evidence carries that `expected_digest` (`write_guard.effect`
  refuses an undo `schedule` without it);
- the adapter offers `conditional_schedule_workout` (`garmin.can_restore_safely`).

A read-back followed by a plain schedule is not accepted as equivalent.

| | |
|---|---|
| A. Provider returns | `conditional_schedule_workout(workout_id, day, expected_digest)` answer. |
| B. Contract allows (fake only) | Exactly `False`: declined, nothing scheduled. A valid `workoutScheduleId`: success. Anything else, including falsy `None`/`{}`/`[]`: unknown. |
| C. TITAN records / does | Declined: `Denied`, "nothing was written", restore claim released; a new undo needs a new approval. Unknown: `restored='unknown'`, restore claim `unknown`, never re-sent, and the replacement is held (`plan._held_by_unclear_restore`, `put_back_unresolved`). |

## Effect `unschedule`

Wrapper: `garmin.unschedule`. Callers: `plan.apply` (a replaced entry) and
`plan.undo` (a placed item).

Preconditions, all in `write_guard.owner_target`:

- durable ownership of the workout;
- a confirmed schedule receipt for exactly this (schedule id, workout id);
- a fresh raw calendar read showing exactly one matching entry;
- the conditional capability;
- no unresolved earlier cancellation of this id (`write_guard.cancellation_unresolved`).

| | |
|---|---|
| A. Provider returns | `conditional_unschedule_workout(schedule_id, workout_id)` answer. |
| B. Contract allows (fake only; declared boolean interface) | `is True`: cancelled. `is False`: declined, entry untouched. Anything else (truthy dicts and strings, `1`, `0`, `None`, `[]`, objects): ambiguous. No Python truthiness is used. |
| C. TITAN records / does | True: the wrapper sets `acknowledged`; `effect` confirms only with it; `writer_reconciliation` is updated. False: `Denied`; event stays `unknown` (historical policy) with `failure.nothing_sent=True`; may be sent again. Ambiguous: `write_guard.AmbiguousOutcome` (not a `Denied`); event `unknown` with `answer_type` only; never re-sent (`owner_target`), never inferred off from a calendar read, never confirmed. Crash in the call: same as ambiguous, survives restart. A confirmed event whose file save was lost is replayed from the ledger only (`plan._replay_confirmed_cancellations`). |

**Apply:** an entry is `removed=True` only on a confirmed cancellation.
**Undo:** an item whose cancellation is not confirmed keeps its `schedule_id`
and claim; its day is named in `uncertain_days`; nothing is put back; the
proposal is never `undone`.

## Effect `device_push_request`

Wrapper: `garmin.push_to_device`. Caller: `plan._place`.

| | |
|---|---|
| A. Provider returns | `client.push_workout_to_device(workout_id)` answer, which is not interpreted. |
| B. Contract allows | That a request was accepted. Nothing about delivery, sync or execution on the watch, or about the calendar. |
| C. TITAN records / does | Event confirmed as a *request*; `pushed=True` is worded "device delivery requested; receipt unknown" (`plan.describe_result`). On exception: `pushed=False`, nothing retried. Left out of `uncertain_effects`: a push changes no calendar entry. A push after an *unknown* schedule is still requested today. This is open reviewer question F-A01b and is not decided here. |

## Dependent operations (Owner Option A, R3-02)

The replacement rule, in the Owner's words:

> A replacement must not be scheduled while the required removal of the
> superseded entry remains refused, failed or unresolved, unless an explicitly
> authorized contract permits that outcome.

How the code applies it:

- **Same proposal.** An item depends on a replaces entry when its `for_item`
  matches or it is on the same day. In a plain swap, every item depends
  (`plan._depends_on`). It is uploaded only once every such entry is
  `removed=True`. There is no pairing.
- **Other proposals.** An item on a day where another proposal's removal
  was *attempted* and is not confirmed off waits too
  (`plan._removals_elsewhere`): refused, failed or unsettled. "Attempted"
  means a step changed the entry (`rev > 0`), its outcome is unclear, or the
  writer ledger holds an `unschedule` event for it. A removal never approved
  or never tried holds nothing (R3 final review F-2). The refused and failed
  part comes from the proposal files (not undone). By CTO decision (R3
  re-review N-3), such a removal holds until its own day has passed; the
  other proposal's TTL does not matter. `cleanup()` keeps that file until
  the day has passed and may delete it afterwards, so the hold is
  date-bounded and never permanent (`plan._held_until_its_day`).
- **Unsettled removals come from the ledger.** Every apply-side cancellation
  that `write_guard.cancellation_unresolved` still reports holds its day,
  whatever became of the proposal file or its TTL
  (`plan._unsettled_removals`, F-3). The day is Garmin's own row in the
  event's evidence; failing that, the confirmed schedule receipt; then the
  app's workout record; failing all, every requested day. That last fallback
  is unreachable through production paths: `garmin.unschedule` records
  Garmin's own calendar row, and `write_guard.owner_target` sends nothing
  without a confirmed schedule receipt, which names the day. `cleanup()`
  keeps a proposal file that still carries an unsettled cancellation or
  put-back. An athlete's change kept past the TTL stays in view:
  `plan.changes_on_calendar` lists it with `kept_days`, the days it still
  concerns (R3 re-review N-4, review L-1). A kept coach-filed swap is not on
  that surface; its uncertainty still holds through the writer ledger.
- **Independence.** An addition on a day with no such removal is independent
  and goes ahead. Two sessions on one day are allowed.
- **Visibility.** A held item carries `held_by` (proposal, schedule id, day,
  state). The web view adds the session's name and each removal's title and
  day, and the card shows one line per held session: "<day> <name>: waits
  until <title> (<day>) is confirmed off".
- **Disclosure.** The preview (`depends:` lines, `plan.dependency_lines`) and
  `plan.change_lines` say before approval that the addition depends on the
  removal. When another proposal's attempted removal already exists on the
  day at filing time, they say: "waits until <title> (<day>, other proposal)
  is confirmed off - not added otherwise" (F-2). A hold that arises only after
  approval is reported at apply time: a warning plus `held_by`.
- **Undo.** The old session is put back only when every placed item came off
  confirmed (`removed == len(placed)`, no `unsure` items). The replacement is
  held while a put-back is unresolved. Across proposals (F-4), the whole undo
  is refused before any write when another proposal placed a session on that
  day *after* the entry's confirmed removal (ledger order) and that session
  is still on the calendar. A session placed before the removal does not
  block. This preflight is deliberately conservative: it also refuses beside
  a later session that was genuinely independent, because splitting a
  change over two proposals proves nothing about independence. The athlete
  undoes the later change first.
- **Ledger replay.** A confirmed cancellation recorded only in the ledger is
  replayed into the proposal only when it is later than every confirmed
  scheduling of the same schedule id and workout (F-1). A schedule id that
  Garmin handed out again is never cleared by an older cancellation.
- **Retry.** After a proven no-effect, apply or undo may send again. After an
  unknown outcome, nothing is sent again. Reconciliation is the operator's.
  `write_guard.recovery_status` is a read-only diagnosis: it reports the
  local state, the anchor, Garmin's calendar and the unresolved claims, and
  changes nothing. No tool settles an `unknown` writer event yet. How an
  unknown event is settled is an open Owner question.
- **Approvals given before a rule change.** Any code change is a new policy
  (`write_guard.policy_digest`). The writer stays disabled until
  `write_guard.accept_policy`, which bumps the revision and voids grants.
  Earlier proposals are then stale.

## Known limitation: `_created_nothing` hints

`plan._created_nothing` reads `_NOTHING_SENT`, `_CREATED_NOTHING_HINTS` and
`_LOST_AFTER_SENDING` by **exception class name**, and reads HTTP status codes.

**These hints have no contract basis in the real library.** Nothing in
garminconnect 0.3.20, requests or urllib3 documents that a given class name,
or a 4xx, proves no request reached Garmin.

Two cases are decisive by our own construction:

- a `write_guard.Denied` raised before the call (or for an exact `False`);
- `IncompleteReceipt` / `AmbiguousOutcome`, which are never a no-effect.

A misclassified real exception could release a claim for a write that
happened. This is a known limitation; it is not a verified guarantee.
