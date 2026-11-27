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
| C. TITAN records / does | Valid id: event confirmed; the schedule claim `done` and the app's record of the calendar id in ONE SQLite transaction (`Store.record_claimed_workout`, AI-01); item `schedule_id`; then a push request. No valid id: `IncompleteReceipt`, event `unknown`, claim `unknown`, `schedule_unknown`; never scheduled again. Exception: as for upload. |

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
| C. TITAN records / does | Only a `Denied` proves nothing was put back (AI-05): any other exception, a class-name hint such as `SSLError` or a refused connection included, is unknown (below) and is never answered with "nothing was written" or "put it back yourself". Declined: `Denied`, "nothing was written", restore claim released. The decline came back from inside the write, so its `schedule` event stays `unknown`; the removal is then no longer established (R4-01 check 4) and every later undo refuses to put it back. The warning says so: "A new undo will not put it back ... put it back in Garmin Connect yourself" (RV4-05). Since AJ-04 that event is not counted as "may be back" (`_declined_put_back`): no uncertain day, no `put_back_unresolved` for it. Only a refusal before the event was recorded (a `Denied` at the guard) keeps "a new undo needs a new approval". Unknown: `restored='unknown'`, restore claim `unknown`, never re-sent, and the replacement is held (`plan._held_by_unclear_restore`, `put_back_unresolved`). |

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

**Apply:** an entry is `removed=True` only on a confirmed cancellation. A
dependent session treats it as off only when the removal is *positively
established* (`plan._removal_established`, R4-01, below).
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
  (`plan._depends_on`). It is uploaded only once every such entry's removal
  is positively established (`plan._removal_established`, R4-01). There is
  no pairing.
- **Other proposals.** An item on a day where another proposal's removal
  was *attempted* and is not established off waits too
  (`plan._removals_elsewhere`, `plan._hold_state`): refused, failed,
  skipped (`removed=False`) or unsettled. "Attempted"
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
  confirmed (`removed == len(placed)`, no `unsure` items), and only an entry
  whose removal is established (R4-01); a live entry the ledger no longer
  establishes refuses the whole undo before any write. The replacement is
  held while a put-back is unresolved. Across proposals (F-4), the whole undo
  is refused before any write when another proposal placed a session on that
  day *after* the entry's confirmed removal (ledger order), or *may* have
  placed one (R4-02, below). A session placed before the removal does not
  block. This preflight is deliberately conservative: it also refuses beside
  a later session that was genuinely independent, because splitting a
  change over two proposals proves nothing about independence. The athlete
  undoes the later change first.
- **Ledger replay.** A confirmed cancellation recorded only in the ledger is
  replayed into the proposal only when it is later than every confirmed
  scheduling of the same schedule id and workout (F-1) and every scheduling
  of that workout, confirmed or unknown (R4-03). A schedule id that Garmin
  handed out again is never cleared by an older cancellation. The decision
  and its writes are one critical section under the writer lock (below).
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

## Positive evidence, unknown placements and locked replay (R4)

### R4-01: one positive-evidence rule for "the required removal happened"

`plan._removal_established(store, proposal, entry)` is True only when all hold:

1. the file says `removed is True`;
2. the entry is not put back, and no put-back is pending or unknown;
3. the writer ledger holds a **confirmed** apply-side `unschedule` of this
   proposal for exactly this (schedule id, workout id);
4. no `schedule` event of that workout, confirmed or unknown, from any
   proposal, comes later in the ledger.

Nothing else satisfies a prerequisite: `removed=False`, `removed=None`, a
missing or changed identity, a skipped, refused, unknown or interrupted
removal, no ledger event, or a file the ledger contradicts.

`plan._hold_state` is the one caller-facing rule built on it. It is used by
the apply hold (same proposal), `plan._removals_elsewhere` and
`plan._attempted_entries` (other proposals, Option A) and the undo put-back.
It answers None (established, or never attempted by another proposal),
"unsettled", "not confirmed off", or `plan.NOT_REMOVED`.

`NOT_REMOVED` means the removal was attempted and ended `removed=False`: the
calendar no longer held the approved target, the target was gone, or it went
without this app's cancellation. The dependent session is never placed. The
change can no longer be made as approved, so the athlete is told to file a
new change (a new preview and approval). Two independently approved sessions
on one day are still allowed: an addition with no attempted removal on its
day holds nothing.

**AF-02: a replacement is taken off only whole.** Before `apply` cancels
anything it groups the replaces entries by the sessions that take their
place (`plan._replacement_groups`, built on `_depends_on`: two entries are in
one group when one session depends on both, transitively; a plain removal
no session depends on is a group of its own). Every target of a group is
checked first with the same positive test the cancellation loop makes
(the mirror still shows the approved workout under the approved id, its day
and its session's day have not passed), and an entry an earlier apply
already found `removed=False` counts too. If any target of a group is not as
approved, no other entry of that group is sent a cancellation: each is
recorded `removed=False, withheld=True` ("did NOT remove ... part of a
replacement that can no longer be made as approved ... file a new change"),
and the group's sessions are refused (R4-01). A plain swap or a set of moves
can therefore no longer become a net removal the athlete never approved -
provided "as approved" includes the DAY. Before AG-02 (final audit of
9cff22b) it did not: an entry the athlete moved to another day in Connect
(same calendar id, same workout) passed the check, was cancelled on its new
day, and the summary named the approved day. That claim was contradicted
and is now restored by AG-02 below.

**AH-02 and AH-03: whole also under unknown and in-loop failures.**
- AH-02: a group member whose cancellation outcome is open
  (`cancel_unresolved`, never sent again) spoils its group in the preflight
  exactly as a changed target does: the rest is withheld (invariant B). A
  member that is merely `unclear` and could not be re-read in this apply
  (calendar unreadable) holds the rest back for this apply only.
- AH-03: once a member did NOT come off in the loop, the rest of its group
  is not sent a cancellation in that apply. Refused for good
  (`removed=False`): the rest is withheld as by the preflight. Open for a
  retry (`removed=None`, e.g. a decline or a refused connection): the rest
  waits, unflagged, and both go on the next apply.
- What remains partial is only the case named above: a member that changes
  between its successful predecessor's cancellation and its own (disclosed,
  with an undo). Pinned by `test_ah02_*`, `test_ah03_*`.

**AG-02: the day is part of the target.** Every check made before a
cancellation compares the day as well as (calendar id, workout id):

- the AF-02 preflight and the apply loop (`plan._target_as_approved`): the
  mirror row's day must equal the replaces entry's approved `day`. A moved
  entry is "not as approved" (`removed=False`, never `target_gone`, so it
  holds another change's day like any changed target, AF-03); its group is
  withheld; the warning names both days ("it is no longer on D: moved to
  D'"); nothing says "Removed from the calendar";
- the undo loop (`plan.undo`): a session this proposal placed that the
  mirror shows on another day is left alone ("moved to D' - left alone, the
  calendar changed") and the undo is not complete;
- the last-moment check `write_guard.owner_target` (both sides): the raw
  provider row's `date` must equal the approved day of that calendar id in
  the proposal file; otherwise `Denied('remote schedule moved to another
  day')` and no cancellation is sent. A missing date refuses too. Only the
  months of the approved days are read, so a move to another month finds no
  row and is refused as "missing".

Real provider behaviour (whether Connect keeps `workoutScheduleId` when an
entry is dragged to another day) is NOT VERIFIED; the rule fails closed
either way (`tests/test_r4_ag_final_audit.py::test_ag02_*`).

The conditional cancellation stays the last-moment check: a target can
still change between that check and its own cancellation (the mirror is
older than Garmin). Then an entry of the group may already be off when a
later one is refused. That outcome is disclosed: the card view carries
`taken_off_list` (title and day of every entry the proposal took off and has
not put back) for every proposal, a plain swap as well as a change. While
the proposal is not fully on Garmin the card names those entries ("Already
taken off your calendar by this change: ...") and offers "Undo the change"
whenever the adapter can undo (`can_undo`); otherwise it says to use Garmin
Connect. The undo puts them back (an established removal is restored as
before).

**AF-03: which `NOT_REMOVED` holds ANOTHER change's day.** The rule
(`plan._hold_state`, `own=False`):

- a removal that was refused or failed holds the day until it has passed
  (N-3): a cancellation was sent or attempted (`rev` > 0 from an earlier
  look, or the ledger holds an `unschedule` for it), or its outcome is
  unclear or unresolved;
- a removal whose target CHANGED (the approved calendar id now holds
  another workout) holds the day: something is still on the calendar
  there, which is the R4-01 risk;
- a removal that wrote nothing and asked nothing holds nothing: the FIRST
  look found nothing under the approved calendar id (`target_gone`), or
  AF-02 withheld it (`withheld`), and the ledger holds no `unschedule` for
  it. Nothing of that change is or can be on the day, and it can never be
  undone, so a hold would last until the day had passed for no reason.

The change's OWN sessions are refused in every case (R4-01: a missing or
changed target never turns a replacement into an addition). This restores
the be07cfd behaviour for the no-op case only
(`tests/test_r4_af_final_audit.py::test_af03_*`).

Classification of the other `removed` readers: display and route pre-checks
(`server.py`, `plan.changes_on_calendar`, `plan.describe_result`,
`plan.taken_off_workouts`) and bookkeeping (`_reconcile`, `_finish`, the
retry `todo`, the undo counters) read the field without granting anything;
the gates above decide.

### R4-02: an unknown placement holds an undo like a confirmed one

`plan._placed_after_removal` refuses an undo's put-back on day D when another
proposal, after this entry's confirmed removal (ledger order):

- **confirmed** a `schedule` on D. It stops counting only when a later
  confirmed `unschedule` matches exactly its receipt (schedule id, workout
  id). A shared day, kind or a higher sequence alone is not enough;
- has a `schedule` event on D whose outcome is **unknown** (in flight,
  interrupted, lost answer, no valid receipt). It has no schedule id, so no
  cancellation can be shown to cover it. Only reconciliation settles it;
- holds a scheduling claim `sending` or `unknown` with no `schedule` event
  (`plan._schedule_claims_in_flight`). The claim counts on its day, from
  durable evidence only (RV4-01):
  - the proposal file, while it is readable and names the session.
    `cleanup` keeps a file past its TTL while it carries such an eventless
    claim (`plan._eventless_schedule_claim`, part of `_unsettled_file`), since
    only that file records the claim's day. The kept change stays in view
    (`changes_on_calendar`, `kept_days`);
  - with the file gone, the days of that proposal's `schedule` writer
    events. A claim swept with its file never holds an undo on another day;
  - with no file and no `schedule` event, there is no day evidence. The
    claim then counts on every day (fail closed). This state is not
    reachable through the app's API, because `cleanup` keeps such a file.
    Only a file deleted or corrupted outside the app leaves it
    (`tests/test_r4_review_probes.py::test_no_day_evidence_at_all_fails_closed_on_every_day`).

  An eventless claim counts even when it is older than the removal. This is
  kept fail closed by choice (RV4-06, corrected by RV4-12). `effect()`
  commits its `unknown` event before it yields to the provider call
  (`Store._conn` commits on exit; the `writer_events` INSERT precedes the
  `yield`). Every scheduling request goes through it: `garmin.schedule` is
  the only caller of `schedule_workout`. So a missing event does show that
  no request was sent. The claim is held anyway because nothing in the app
  resolves such a claim yet; settling it is a reconciliation matter. The
  hold is on that day only.

  RV4-11: a file `cleanup` keeps for an eventless claim is never released.
  No API path resolves the claim, so the file stays, and the change stays in
  `changes_on_calendar` with its `kept_days`, until operator reconciliation
  exists. This is the policy of every other unsettled kept file. It holds
  nothing beyond its own day.

A placement on another day, or before the removal, does not count. The undo
changes nothing, the proposal stays `applied` (never `undone`), and the
athlete is told which change placed or may have placed a session. The F-4
conservative rule stands: independence of a later addition does not
authorize an undo beside it. `tests/dependency_check.py` (`ledger_violations`)
flags a put-back beside such a placement.

Known coarseness: an unknown `schedule` event whose claim
`_created_nothing` later released still blocks the undo; reconciliation
settles it.

AF-04: a scheduling failure is recorded on its event as for a cancellation
(`failure: {class, nothing_sent}`, bounded; the event stays `unknown`).
`nothing_sent` is True only for a `Denied` raised inside the effect: the
provider declined the conditional put-back with exactly `False`
(`garmin.restore_schedule`), so nothing was scheduled by our own
construction. Such an event (`plan._scheduled_nothing`) is no placement for
another proposal's undo, and it does not make another proposal's session
wait (`_last_schedule_of_workout(for_others=True)` in `_removals_elsewhere`).
The proposal's OWN undo, apply and replay keep the strict rule: after a
declined put-back a new undo of that proposal still does not put it back
(RV4-05, unchanged).

Limitation (AF-04, P3, fail closed): a scheduling failure that proves
nothing only by a class-name hint (a refused connection) is recorded with
`nothing_sent: False` and still holds as before. Since AH-04 (below) its
claim is no longer released either: that proposal does not schedule it
again, and an undo held by it waits for reconciliation.

**AG-03 (superseded by AH-04).** In 883b215 the apply retried a scheduling
whose failure only a class-name hint called harmless, while every undo
counted it as possibly placed; this was documented as an asymmetry. The
final audit of 883b215 showed that the apply side is not fail closed: on
the real requests/urllib3 stack an `SSLError` raised AFTER Garmin received
and filed the scheduling POST is such a hint, and the app then offered and
made a second placement, saying "what is already there will not be written
twice" (AH-04, P1).

**AH-04: a scheduling whose outcome is open is never sent again.**
- `plan._place` releases the scheduling claim ONLY for a `write_guard.Denied`
  (raised before the request, or the provider's exact `False`). Any other
  failure - a class-name hint, a status code, a timeout - keeps the claim
  `unknown`, sets `schedule_unknown`, and the warning says the day is unclear
  and that it is not sent again. `_created_nothing` itself is unchanged
  (directive 11); the scheduling path no longer acts on it.
- Before claiming, `_place` refuses while the ledger holds an `unknown`
  `schedule` event of that workout that is not a proven no-op
  (`plan._open_scheduling_of`, the predicate the undo side uses,
  `_scheduled_nothing`). A claim released by an older version or by hand
  grants nothing.
- `pending_of` leaves such a session out, so neither the summary nor the
  card nor `doctor` offers an apply for it. The summary line now reads
  "apply this proposal again to add them; a step whose outcome Garmin did
  not confirm is not counted here and is not sent again".
- The undo side is unchanged: the event still counts as a possible
  placement (`_placed_after_removal`, `_uncertain_items`). Both sides now
  give the same reading. Settling it is a reconciliation matter.
- Cost: a scheduling refused at connect (nothing filed) now waits for
  reconciliation like a lost answer. That is the Owner directive's choice
  (no retry that can duplicate an external effect).

Pinned by `tests/test_r4_ah_final_audit.py::test_ah04_*`,
`tests/test_r4_ah_real_stack.py` (real `requests`/`urllib3`, loopback TLS)
and `tests/test_r4_ag_final_audit.py::test_ag03_ah04_*`. Seven earlier
liveness expectations were changed to the safe behaviour (register,
"Final audit of 883b215").

### RV4-04: a refused session is not pending

A session whose removal ended `NOT_REMOVED` (in `held_by`) is refused, not
pending. `plan.pending_of` does not count it, so no "apply this proposal
again" is shown and neither the card nor `doctor` offers an apply for it.
`plan.refused_items` counts it. `describe_result` says "NOT put on Garmin ...
file a new change". The card view carries `refused`, and the card shows
"Not made as approved - file a new change" with no apply button. A repeat
apply (a new approval) is refused again and writes nothing.

RV4-10: this is final only for the session's OWN proposal's removal. A
session held by ANOTHER proposal's `NOT_REMOVED` removal on its day
(Option A) stays pending. The card keeps the apply and says the session
waits until that change is undone or the day has passed (N-3). While that
hold is live, the apply refuses it again and writes nothing (R4-01
unchanged); the warning says "while that change stands", never "file a new
change". Once the other change is undone, the apply puts it on.

RV4-13: the session stays pending ONLY while that other change can be
undone. "Can be undone" is `plan.can_be_undone`, built on `_undo_scope`.
`undo` itself uses the same helper for its early refusals, so the two
cannot drift: the change is not undone, has no unproven removal, and has
something placed or to put back. A change that placed nothing (its undo
answers "nothing of this proposal is on the calendar") cannot end the hold;
it lasts until the day has passed. Then the session is refused: it is not
pending and gets no "apply this proposal again". The card shows no apply
and says "not added - another change could not take X off as approved and
cannot be undone; this session cannot go on <day> - file a new change for
another day if you still want it". The apply warning and status line say
the same.

This is re-evaluated on every reconciled read (`_refresh_foreign_undoable`
sets `p["stuck_by"]`; the card view carries `stuck_by`), so it follows the
holder: if that change later places something, the session is pending
again. The hold decision at apply is unchanged (R4-01, N-3). `held_by`
itself keeps its shape.

Known limitation (RV4-14, P3): the held line (`held_by`) is the last
apply's record and is not recomputed on read. After the other change is
undone, the card still shows its "waits" line, with the apply offered and
working, until the next apply.

Residual (RV4-16, P3): `can_be_undone` covers `undo`'s early refusals only
(already undone, an unproven removal, nothing placed or to put back). A
later check can still refuse that particular undo: today's decision or
check-in (temporary), another change's placement on the day (lifted by
undoing that change), or changed content (stated in the refusal). The
adapter-capability refusal cannot arise here, because a removal the adapter
cannot cancel is refused when the change is proposed. In each case the
undo writes nothing and says why, so "waits until that change is undone"
stays conditional, not empty.

Note (RV4-17, P3): `_removals_elsewhere` evaluates `can_be_undone` against
`paths.today()`, the same date source the function already uses for its
day window. In production this is the apply's date; a test that passes a
different `today` to apply could see the two differ. Not changed: threading
the apply's date through `_removals_elsewhere` is a signature change with no
production effect.

Two changes can hold each other (each placed nothing; each one's add is on
the other's not-removed day). Both sessions are then refused, and the read
terminates: `_refresh_foreign_undoable` does not recurse into a nested
refresh (RV4-15 test).

### R4-03: ledger replay under the writer lock

`plan._replay_confirmed_cancellations` runs from `plan.read` (`_reconcile`),
so every reader goes through it: `open_proposals`, `changes_on_calendar`,
`_removals_elsewhere`, the web server, the CLI and the tools.

- **Check, then decide under the lock.** `plan._replay_plan` is a pure
  decision. It runs once outside the lock to find candidates, and again
  inside `write_guard.lock_for(store.path, blocking=False)`. Only the second
  decision is acted on. That is the linearization point: the ledger read,
  the ordering check, the record update (compare-and-update, `only_if`) and
  the claim release (compare-and-delete) all happen under one holder. The
  replay does NOT save the proposal file: it updates the in-memory copy that
  `plan.read` returns, and the file catches up when an apply or undo saves
  it (`_finish`, under the same lock). The copy the replay mutates was read
  from the file before the lock was taken; that is safe because every
  durable write is decided by the in-lock ledger re-read and is conditional
  on the current record and claim, not on the copy (RV4-07).
- **Never waits for the replay.** When another thread or process holds the
  lock, `blocking=False` yields False at once and nothing is replayed. The
  next read, or the apply or undo itself (which holds the lock re-entrantly),
  replays. Every `Store._conn` also takes the writer lock (blocking), so a
  reader's ordinary database reads do wait behind a running apply. That is a
  block, not a deadlock: the writer waits for nothing the reader holds.
- **Not while recovery is required (AF-05).** Under the lock, before any
  replay write, `write_guard.refuse_in_recovery` checks the external anchor
  against the database (`_matched_anchor`, the check every writer makes in
  `current`). A missing, invalid or disagreeing anchor raises `Denied`:
  nothing is replayed, nothing changes. An uninitialized store has no writer
  and no ledger, so there is nothing to refuse.
- **An orphaned claim is recovered (AF-01).** The undo loop and the replay
  write the app's record (no calendar id) and then release the claim: two
  durable writes. A crash between them left the claim `done` for a session
  that is off Garmin, and the apply said "another apply is scheduling it"
  for ever. The replay plan now also matches an undo step when, read from
  the store under the lock (`plan._orphaned_schedule_claim`): the ledger
  holds this proposal's CONFIRMED undo-side cancellation of that (schedule
  id, workout) with no `schedule` event of the workout after it (confirmed
  or unknown), the app's record of the workout holds no calendar id, and
  the scheduling claim of that session is `done` for that workout. Such a
  claim is provably the one the cancellation took off: a newer scheduling
  of the workout cannot reach `done` without a later `schedule` event
  (`effect` commits it before the request), and none can be claimed while
  this claim stands. The release is the same compare-and-delete. A claim
  in any other state, for another workout, or with a later scheduling is
  never released, and the decision acted on is the in-lock one (invariants
  D and F; `test_r4_af_final_audit.py::test_af01_*`, real SIGKILL in
  `test_r4_af_sigkill.py`).
- **Compare-and-delete claim release.** `Store.release_schedule_claim(...,
  only_done_for=workout)` deletes the claim only while it is `done` for that
  workout, in one SQL statement. The undo loop and the replay both use it.
- **Lock order.** The writer flock is the outermost lock. SQLite connections
  are opened and closed inside it; no caller holds a SQLite transaction or
  another lock while waiting for it. The lock is re-entrant per (process,
  thread, asyncio task). A second task on the same thread gets False
  (non-blocking) or `Denied` (blocking) rather than a self-deadlock. A killed
  holder's flock is released by the kernel.
- **Not claimed.** There is no single transaction across SQLite, the proposal
  files and Garmin. A crash between steps leaves the ledger ahead of the
  record, the claim or the file. For a CONFIRMED cancellation the next
  locked replay finishes it idempotently: the replaces entry and the
  record (apply side); the record and the claim (undo side), including a
  crash between those two writes (AF-01). An unknown outcome stays unknown
  (fail closed). A confirmed SCHEDULING (a placement, RV4-08, or a
  restoration, AF-07) lost before the record or file is NOT recovered; see
  the limitations below. The replay does NOT redo the OTHER proposal's
  `taken_off_by` file mark either (written best effort by
  `_mark_taken_off`, after the fact, matched by the other file's
  `schedule_id`). Before AG-01 (final audit of 9cff22b) the undo's "a later
  change moved it on" guard read only that mark, so a crash, a caught
  `OSError` or the placing proposal's own stale file let an undo put the
  original back beside its moved copy. The guard is now decided from the
  ledger (`plan._moved_on`, below); the mark is kept as an extra signal and
  for display.
- **AG-01: "moved on" from the ledger.** `plan._moved_on(store, P, item)`
  is True when, for the item's workout W:
  - P holds a CONFIRMED `schedule` receipt (S, W) - whatever P's file says;
  - ANOTHER proposal holds an apply-side `unschedule` of exactly (S, W),
    confirmed or unknown. Only an unknown event recorded
    `failure: {class: Denied, nothing_sent: true}` (the provider answered
    exactly False: it stayed) does not count;
  - and the LAST `schedule` of W after that cancellation is missing, not
    confirmed, or has a receipt id that is not the app's current record for
    W. With the record empty it counts as put back only when P's own
    confirmed undo-side `unschedule` of that receipt follows it (P's undo
    in progress, or its re-run after it died between the cancellation and
    the file save).
  Any proposal's confirmed put-back of W that the record still shows ends
  the condition (the later change was undone first, so the earlier undo
  works). Loss of evidence refuses. Pinned in-process by
  `test_r4_ag_final_audit.py::test_ag01_*` and with a real SIGKILL and
  fresh processes by `test_r4_ag_sigkill.py`.
- **AH-01: decided before anything is written, one reading of one event.**
  The mark OR the ledger rule (`plan._moved_on_by`, which also names the
  moving change and whether its cancellation was confirmed) is evaluated
  as a PREFLIGHT of `undo`, beside `_placed_after_removal`, and refuses the
  WHOLE undo with nothing written. In 883b215 it ran after the take-off
  loop: the undo took its own session off and only then refused the
  put-back, leaving both off. The text says "undo that change first" only
  when that cancellation is confirmed; when its outcome is unknown it says
  Garmin did not confirm it and the undo waits for reconciliation.
  An apply-side cancellation by another change that is `unknown` and whose
  failure only a class-name hint calls harmless counts as "may have come
  off" for BOTH readings: `_moved_on_by`, and the undo's own cancellation
  (`write_guard.foreign_cancellation_open`, checked in `owner_target` for
  an undo): the undo does not take its own session off on the assumption
  that it stayed. Only a `Denied` failure (exact decline) settles it.
  Pinned by `tests/test_r4_ah_final_audit.py::test_ah01_*`.
- **AH-05: a same-day chain undone newest first.** `_placed_after_removal`
  does not count a CONFIRMED scheduling whose receipt is one of THIS
  proposal's sessions that this undo takes off, when the ledger shows this
  proposal's own confirmed apply-side scheduling of that workout (another
  change's undo put it back). If it does not come off, the put-back is
  suppressed anyway (`removed < len(placed)`). A genuine foreign session
  still refuses (F-4). When every change named in that refusal is already
  undone, the text no longer says "undo that change first"
  (`test_ah05_*`). The earlier claim above, "the later change was undone
  first, so the earlier undo works", held across days only; it now holds
  on the same day too.

## Final audit of e720a7e (AI-01 .. AI-07)

- **AI-01: the claim and the record in one transaction.** `_place` wrote the
  scheduling claim `done` and, in a separate transaction, the app's record
  of the calendar id. A kill between them left a confirmed placement that no
  reader saw: `_reconcile` copied the record's empty calendar id onto the
  item, `_undo_scope` did not count it placed, and the undo put the replaced
  session back beside it and closed `undone`. Now both go in ONE SQLite
  transaction (`Store.record_claimed_workout`, the same for the upload claim
  and its record); a kill inside it rolls the claim back to `sending`
  (RV4-08). A state the old order left (claim `done`, receipt confirmed, no
  calendar id on record) is read as placed-or-uncertain by
  `plan._placed_unrecorded`, recomputed on every reconciled read: this
  proposal's confirmed apply-side `schedule` receipt with no later confirmed
  `unschedule` of exactly that receipt, or the scheduling claim `done` with
  no confirmed `unschedule` of the workout after this proposal's last
  scheduling of it. Such a session is an uncertain day, never pending, never
  sent again (`_place` stops), and an undo neither puts a replaced entry back
  beside it nor closes `undone`. A session taken off by a confirmed
  cancellation (this undo, or another change that moved it on) is not
  counted.
- **AI-05: a put-back's hint is no proof.** `_restore_replaced` treats only a
  `Denied` as "nothing was written". Any other failure sets
  `restored='unknown'`, keeps the restore claim `unknown`, and says "look at
  your Garmin calendar; Garmin may have put it back, so it is not sent
  again". A day whose only open question is that put-back is worded as the
  athlete's own earlier session ("do not remove it, and do not add it a
  second time"), never "a session of this proposal - take it off".
- **AI-02: the live mover is named.** `_moved_on_by` also counts the receipts
  that another change's undo put back into this session (a restoration of
  its workout), so a later change that cancels such a receipt is found; a
  mover whose own undo handed the session back is named only when no other
  mover is left. The decision only gets stricter.
- **AI-03: no "On Garmin" while a day is uncertain.** The card shows an
  "Unclear on Garmin · check <day>" pill instead of the green one while
  `uncertain_days` is non-empty.
- **AI-06 / AI-07:** no code change; each guard is pinned by a test that
  kills its mutant (AH2-defer, W3-no-day-check).
- **AI-04: what stays stuck, and what it blocks (fail closed; no in-app
  reconciliation, by scope).** Every state below lasts until an operator
  settles it; the app never resends and never guesses.
  - A scheduling with an open outcome (`schedule` event `unknown` without a
    `Denied` failure; claim `sending`/`unknown`): the session is never
    scheduled again (`_open_scheduling_of`), is never pending, its day is
    named; the proposal is never `undone`; the event holds every OTHER
    change's put-back on that day (R4-02) and its file is kept by `cleanup`.
  - A confirmed placement whose record was lost (`placed_unrecorded`, AI-01):
    the same as above, except that it does not hold another change's day
    beyond what its confirmed receipt already holds (F-4).
  - A cancellation with an open outcome by an apply (`cancel_unresolved`):
    its replacement is not placed on that day while it may still be there;
    its group is withheld (AH-02); another change's undo that would take the
    same entry off is refused (`foreign_cancellation_open`, AH-01).
  - A put-back with an open outcome (`restored='unknown'`, restore claim
    `unknown`): never sent again, the replacement is held
    (`_held_by_unclear_restore`), the proposal is never `undone`, and its
    unknown `schedule` event on that day holds other changes' put-backs.
  - AF-07 (a confirmed put-back lost before the file): both the mover and
    the earlier change stay `applied` and both undos refuse.
  - AH-01: an undo blocked by another change's unknown cancellation of its
    session waits until that event is settled.
  - An upload with an open outcome (`upload_unknown`): never uploaded again;
    the session is not pending.

## Final audit of 3a55300 (AJ-01 .. AJ-08)

- **AJ-06: an undo decides everything before its first write.** What it
  would take off, what it would put back, and what is uncertain are known
  before any request. When any session of the change cannot be taken off -
  its outcome is uncertain (a lost upload or scheduling answer, or
  `placed_unrecorded`), it is left alone (`_left_alone`: not this app's
  workout, the calendar id holds another workout, moved in Connect, an open
  cancellation of it by another change or an earlier one), or an earlier
  put-back of this change has no settled outcome - the WHOLE undo is refused
  with nothing written, "this undo is NOT complete". With a put-back at
  stake: taking the others off would leave a day emptier than the owner
  approved, and "put back only whole" would then put nothing back, for
  good. Without one (Owner directive 2026-11-21 17:22Z, zero preventable
  cancellations): taking only the others off would leave it half undone.
  Consequence: an undo is refused for as long as one of its sessions has an
  unknown outcome (no in-app reconciliation, by scope). The take-off loop
  uses the same precomputed `_left_alone`. A cancellation that fails
  DURING the loop (the per-call revalidation; not knowable before) keeps
  the P1-03 rule: a partial undo, nothing put back, a later undo can
  complete.
- **AJ-01 / T3: UNRESOLVED (Owner decision 2026-11-21: Option A - left
  open, disclosed and bounded).** A complete undo (every effect confirmed)
  whose process dies at its one terminal file save is NOT terminal
  afterwards: it reads `applied`, `pending_of` 1; a fresh owner apply puts
  an addition's session back (once), a change's replacement is held. The
  completion is not derived from the ledger: without new persisted state it
  cannot be told apart from the crashed-undo state `reproduce_replay_race`
  requires to stay re-appliable (a ledger-derived version broke it and was
  reverted). Changed: the undo's ONE file save carries its outcome and
  `undone_at` (no kill can land between two saves). Bounds, each a test
  (`tests/TITAN_BEHAVIOUR_CHANGES.md`, "AJ-01 / T3: UNRESOLVED"):
  - unreachable with the pinned adapter: it has no conditional
    cancellation and no conditional scheduling, so an undo never gets a
    confirmed cancellation or put-back (`test_r4_aj01_unresolved`);
  - a guard test fails, saying AJ-01 must be reopened first, the moment the
    adapter gains either capability;
  - in the window (capable test double only): no false terminal state; the
    dead undo's grant writes nothing as an undo or an apply; nothing is
    written without a fresh owner grant; no duplicate on the day
    (`test_r4_aj_sigkill::test_aj01_unresolved_window_...`);
  - R4-T3-notice (Owner-approved): the card, the API and `doctor` name the
    unfinished undo and the session it took off (`plan.interrupted_undo`,
    derived on read from the undo's confirmed cancellation in the ledger
    with the proposal still `applied`; never saved, no new state, apply and
    undo unchanged) and advise no apply or undo; `doctor` points to the
    Owner's decision and the reconciliation path. It also names a partial
    undo, which the same evidence cannot tell apart.
- **AJ-02 / T1: an approval is used once.** `write_guard.controlled` moves
  the grant out of `ready` (its existing `state` column) in the transaction
  that validates it, under the writer lock, before the permit and before
  the first effect. The running apply or undo completes its own sequence
  under that permit; a dead run's grant continues nothing; a new grant goes
  only as far as the claims and the ledger allow (an uploaded workout is
  scheduled, never uploaded again; an unknown step is never repeated).
- **T2: the undo decides everything before its first write.** Per session
  (`_left_alone`, once, before any cancellation): a past day, not this
  app's workout, the calendar id holds another workout, moved in Connect,
  an open cancellation of it. With the checks that were already first
  (`can_cancel_safely`, `restore_refusal`, `_placed_after_removal`, moved
  on, `_restore_content_refusal`) and the AJ-06 whole refusal. After that
  only the write guard's per-call revalidation can stop a step; such a stop
  is a partial outcome and is reported as one.
- **T4 (Owner decision 2026-11-21, Option A): an upload is released only on
  a `Denied`.** Any other failure keeps the upload claim `unknown`, the
  ledger event `unknown`, the item `upload_unknown`; it is never uploaded
  again and no text says "apply again" or "NOT uploaded". `_created_nothing`
  is unchanged.
- **T5: per-effect facts, one classification for every surface.**
  `plan.item_effects` (pure; claims, ordered ledger, record - never a file
  flag): `upload`, `schedule` (incl. `superseded`), `association`,
  `cancelled_by`, `dependent`. `_derive_item_evidence` only adds the
  unknown flags from them and carries them as the transient `effects`
  (never saved). The projection `plan.item_state`: confirmed placed,
  confirmed refused, unknown remote outcome (blocked pending
  reconciliation), safe to continue, terminally complete. `pending_of`,
  `describe_result`, the API (`pending`, `unknown`, `placed`,
  `item_states`, `ok`), the card and `doctor` read it. `ok` means "the
  whole proposal is on Garmin": false while anything is unknown or a day
  is uncertain.
- **AJ-03: `doctor` never invites a double.** A workout that Garmin
  confirmed on a day, or may have filed there (`plan.may_be_on_calendar`,
  from the ledger; and the workouts of `placed_unrecorded` /
  `schedule_unknown` items), is never "without a day - schedule it": doctor
  says it may already be on the calendar, names the day, and says not to
  schedule it again. The ledger decides even when the proposal file is
  gone. An unanswered scheduling, cancellation or put-back claim is a
  "calendar step that may have happened - do not repeat it by hand", never
  an "upload ... propose it again".
- **AJ-04: an exact decline of a put-back put nothing back.** An undo-side
  `schedule` event whose failure is `_scheduled_nothing` (a `Denied`: the
  provider's exact `False`, or raised before the request) is not "may be
  back on the calendar" (`_declined_put_back`; `_put_back_unresolved`,
  `_uncertain_sources`). The removal stays not established (RV4-05), so no
  later undo puts it back and the replacement waits; a new apply says so
  and returns "not complete", never a quiet success.
- **AJ-05: the apply-side cancellation and its hints.** Only a `Denied` is
  "it is still on the calendar". A class-name hint is "Garmin's answer did
  not prove whether it came off". An entry gone after this change's own
  unproven cancellation is "this change's earlier cancellation of it, whose
  answer was lost, may have taken it off" - never "remove it yourself", never
  "not taken off by this app". **What remains (not changed):** `write_guard`
  still records such a cancellation `nothing_sent` from `_created_nothing`
  (the retry of a failed cancellation relies on it, and `_created_nothing`
  is unchanged by rule). If Garmin did take the entry off: the entry is off,
  its replacement is not placed (its removal ends `NOT_REMOVED` on the next
  apply), and the undo has nothing it may put back - the athlete is told to
  check that day and file a new change. No in-app reconciliation exists (by
  scope). Pinned by `test_aj05_p07_a_hint_failed_cancellation_is_never_called_still_there`;
  the auditor's p07 end-state half still fails, by this decision.
- **AJ-07: one day, one truthful line.** A `placed_unrecorded` session is
  said as CONFIRMED on its day with the app's record lost, in every undo
  text - never "Garmin did not confirm the outcome".
- **AJ-08:** no code change; the `_moved_on_by` record-empty branch is
  pinned by a test that kills MO-putback-any.
- **AI-04 list, additions (stuck states, fail closed):**
  - An exactly declined put-back (AJ-04): the replaced entry stays off, the
    replacement waits, the proposal stays `applied`, no undo puts it back.
  - An undo refused whole (AJ-06): nothing changed; it stays refused while
    the reason stands (an uncertain session never clears in-app).
  - A policy upgrade with an unresolved effect: `accept_policy` refuses
    ("external outcome uncertain"); the writer stays disabled until the
    effect is reconciled (the reconciliation tool, unchanged).
  - AJ-01 (UNRESOLVED, above): only through a capable adapter.
  - A hint-failed apply-side cancellation that Garmin performed (AJ-05,
    above).
  - An upload with an unknown outcome (T4): never uploaded again; the
    session is "unknown remote outcome" on every surface.

## Final audit of daccbf7: R4-FA (F1, F2, F3, F6, F9; Owner-approved)

AJ-01 / T3 stays UNRESOLVED. No new persisted state; `apply` and `undo`
unchanged beyond these checks.

- **F1: offerable from the per-item projection, never from `status`.**
  `plan.offered_pending_of` is 0 while any session is `ITEM_UNKNOWN`. The
  card offers an apply only for `offered_pending` > 0 with `unknown` 0 -
  also for an `open` proposal (an upload whose answer was lost leaves it
  open). `doctor` lists such a proposal as unresolved, never "waiting for a
  yes" or "applied only in part", and counts a `sending` upload claim as an
  upload without an answer (`unresolved_claims(sending=True)`).
- **F2: the whole-undo preflight makes `owner_target`'s local checks.**
  `_left_alone`, for every placed session before the first write: the
  upload claims of the calendar entry name its workout, and
  `write_guard.removable` holds (confirmed receipt for the pair). A failure
  refuses the whole undo: zero cancellations. `owner_target` still
  revalidates per call.
- **F3: a stored `undone` is terminal only without an open outcome.**
  `_reconcile` accepts `undone_at` as terminal only while `_uncertain_days`
  is empty; otherwise the record reads `applied`, keeps its uncertain days
  and its unknown sessions, and stays closed to every write (`_validate`
  refuses on `undone_at`).
- **F6: one uncertainty gate.** `initialize` and `accept_policy` share
  `_external_uncertain` (a `sending`/`unknown`/`in_flight` claim, an
  `unknown` writer event) and refuse with the same `Denied`; `writer init`
  on a historical database with such a claim is refused before anything is
  written.
- **F9:** each of these clauses, and each auditor mutant that survived
  daccbf7 (M03, M05, M24, M16, M17, M22b), has a direct test
  (`tests/test_r4_fa.py`).
- Backlog, open: F4, F5, F7, F8, O1, O2, O3 (`tests/TITAN_BEHAVIOUR_CHANGES.md`, R4-FA).
- **R4-FA2 (N1, N2): a replaced entry with an unknown outcome is unknown.**
  An entry whose cancellation (`cancel_unresolved`) or put-back
  (`put_back_unresolved`) has an open outcome counts as unknown
  (`plan.unsettled_replaces_of`) in `offered_pending_of`, the card's
  `offerable` (the view's `unsettled_replaces`) and `doctor`'s unresolved
  list: no apply is offered beside it, for a removal-only change and for a
  move. F3, precisely: a closed non-terminal record reads `applied` - a
  removal-only change follows its entries and may read `open` - and with
  N1 nothing of it is offered; every write stays refused (`undone_at`).
  Backlog: N3 (`tests/TITAN_BEHAVIOUR_CHANGES.md`, R4-FA2).

## Known limitations found by the R4 review (pre-existing, not changed)

- **AH-06 (P3, documented, not changed).** (a) RV4-09, below. (b) Every
  `Store._conn` waits behind a running apply, including during its provider
  calls: a liveness cost for dashboard reads, not a safety issue. (c) After
  another change's cancellation of a session ended unknown (a hint
  included), the earlier change's undo is refused until an operator settles
  that event (AH-01): fail closed, and the text says so; no in-app
  reconciliation exists by scope.

- **RV4-08: a crash after a confirmed schedule receipt.** The process can die
  after the receipt was confirmed and before the claim/record transaction
  (`Store.record_claimed_workout`). The ownership is then not rebuilt from
  the confirmed receipt. It fails closed: there is no second scheduling, and
  the undo never reports `undone` while the entry is there. Since AI-01 the
  session is read as `placed_unrecorded` (`plan._placed_unrecorded`, from
  the confirmed receipt): the re-apply says Garmin confirmed it and the
  app's record was lost, not "another apply is scheduling it"; the undo
  still says the day may hold a session and is not complete. Recovering the association from the receipt under the
  lock is a separate item
  (`tests/test_r4_review_probes.py::test_pr6_receipt_then_crash_never_duplicates_and_is_never_undone`).
- **AF-07: a confirmed restoration lost before the file.** The process can
  die after the ledger confirmed an undo's put-back and before the proposal
  file followed (`_untake`, the file save). It fails closed: no second
  put-back, the change is never `undone`, a re-apply schedules nothing (the
  put-back hold). But the change stays `applied`, every later undo is
  refused ("may be back on the calendar"), its file is kept, and the
  restored workout is associated with nothing. Same class as RV4-08:
  recovering the association from the confirmed receipt under the lock is
  a separate item (pinned fail closed by
  `tests/test_r4_af_final_audit.py::test_af07_confirmed_restore_then_crash_never_restores_twice`
  and, with a real SIGKILL,
  `tests/test_r4_af_sigkill.py::test_k3_sigkill_after_a_confirmed_restore_fails_closed`).
- **RV4-09: nested lock in `cleanup`.** `cleanup()` and
  `write_authority_json(db=None)` lock `paths.db_path()`, which can nest
  inside `store.path`'s lock. If the two paths differ (tests or a
  misconfiguration), that is a theoretical lock-order inversion. In
  production they are the same path. It was not introduced by R4.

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
happened. This is a known limitation; it is not a verified guarantee. Since
AH-04 the hints no longer release a SCHEDULING claim (only a `Denied`
does), and since AI-05 they no longer say "nothing was written" for a
put-back (only a `Denied` does). They still release an upload claim (a duplicate library workout, not
a calendar entry) and still mark a failed cancellation re-sendable
(`cancellation_unresolved`): a conditional cancellation sent again cannot
duplicate an effect. For an UNDO, a hint-classified cancellation by another
change counts as "may have come off" (AH-01).
