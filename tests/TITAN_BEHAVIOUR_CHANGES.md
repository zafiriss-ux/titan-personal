# Upstream tests whose expectations the hardening patch changes (R1-01A)

The hardening patch (`fa5c8380…fac1`) puts every write to Garmin behind an
owner approval (`src/runspector/write_guard.py`). 82 upstream tests failed with
it applied. This file lists the tests whose **assertions** were changed because
the patch changes the behaviour on purpose. Every other failing test was
migrated with its assertions kept (see "Migrations" below).

Rules followed:
- No test deleted, skipped, xfailed or added to `TITAN_NOT_RUN.txt`.
- No auto-approval: every approval goes through `write_guard.authorize`, or
  `POST /api/plan/authorize`, as the owner.
- A changed test keeps the safety assertion it was written for (nothing written
  to a past day, never two sessions on one day, nothing removed that should
  stay), and asserts the refusal explicitly.
- Each changed test carries the marker `R1-01A BC-n` at the change.

Items marked **review question** are behaviour the patch introduces that a
reviewer and the Owner should accept or reject. They are not settled here.

## BC-1: the app removes only calendar entries it scheduled itself

Removing, replacing or moving a calendar entry needs all of these
(`write_guard.owner_target`, checked again at apply time):
- the workout is in the app's durable ownership record (`own_workouts`);
- a confirmed `schedule` receipt in `writer_events` names exactly this
  calendar id with exactly this workout id, i.e. the app itself put this
  entry on the calendar;
- a fresh read of the Garmin calendar shows exactly one entry with this id,
  of type workout, still pointing at that workout;
- the client offers an atomic conditional cancellation
  (`conditional_unschedule_workout`).

Ownership of the workout alone is not enough. A workout the app created, but
that the athlete scheduled (again) through Garmin Connect, gets a calendar id
the app holds no receipt for, so that entry is not the app's to remove. The
same holds for Garmin Coach entries and anything else the athlete placed.
Upstream could take off or replace any of these.

New in this branch: a proposal that names such an entry is refused when it is
filed (`plan._refuse_unless_removable`, `write_guard.removable`, read-only, the
first two conditions). Before this, the replacement session was uploaded at
apply time and the old entry could not be removed, which left two sessions on
one day.

**Real adapter (verified on garminconnect 0.3.20, the locked version):** the
library offers only `unschedule_workout(id)`, an unconditional
`DELETE /workout-service/schedule/<id>`. It has no conditional or atomic
cancellation, so with the real client every removal, replacement and move is
refused (fail closed). Adding new sessions works. `conditional_unschedule_workout`
exists only in the test doubles; the tests that use it prove the app's checks,
not a Garmin guarantee.

| Test | Change |
|---|---|
| `test_week_changes.py::test_what_cannot_be_changed_says_why` | Replacing a foreign entry is refused, with the reason |
| `test_week_changes.py::test_a_second_copy_taken_off_leaves_the_first_ones_record` | Removing a second copy the athlete placed in Connect is refused; the original's record still stands |

**Owner decisions D1 and D2 (2026-11-13):**
- D1 keeps the strict contract above. With the real adapter, removal,
  replacement and move stay disabled. The app never falls back to the
  unconditional `DELETE`, never treats a read followed by a delete as atomic,
  and never presents the fake client's conditional cancellation as a Garmin
  capability. This is a temporary R1 limitation; a feature that needs
  cancellation needs its own provider assessment and Owner decision.
- D2: the capability is declared, not discovered. `garmin.can_cancel_safely()`
  looks at the adapter class for `conditional_unschedule_workout` and makes no
  Garmin call. Without it, a proposal that removes, swaps or moves an entry is
  refused **when it is filed**, before any approval, with the reason and a
  pointer to Garmin Connect (`plan._refuse_unless_removable`,
  `garmin.CANNOT_CANCEL`). A swap is refused whole; it is never filed as an
  extra session. Additive proposals are filed as before. The checks at apply
  time stay. A swap filed before this change is shown without an apply button
  (`unsupported` in the card view).
- Effect on the athlete: with the real adapter the app can add sessions but not
  take one off, swap it or move it. A session on the watch stays until the
  athlete removes it in Garmin Connect. This is why BC-2 placement should be
  just in time (ADR 0001).
- Effect on scheduling: a week's sessions should not be placed far ahead
  (ADR 0001, Stage 1). Effect on recovery: no cancellation is ever attempted
  with the real adapter, so no removal can end `unknown`; placements still can,
  and are reconciled as before. Effect on UX: the athlete is told what the app
  cannot do and where to do it.
- Tests: `tests/test_capability_and_lifecycle.py` (removal, swap, move and
  additive cases, the pinned client's shape, the legacy open swap).

## BC-2: an approval is bound to the day

The evidence fingerprint that an approval is checked against includes the date
(`write_guard._fingerprint`). So a proposal filed on one day cannot be applied
or undone on a later day. The guard refuses it ("stale proposal …" or a refused
undo approval), and nothing is written.

| Test | Change |
|---|---|
| `test_tools.py::test_a_proposal_for_a_day_that_has_passed_is_not_applied` | Refused as stale. Nothing uploaded (kept) |
| `test_tools.py::test_a_week_with_a_day_gone_by_still_writes_the_days_ahead` | The whole week is refused on its second day. Nothing uploaded |
| `test_tools.py::test_undo_a_day_later_does_not_put_back_a_session_whose_day_has_passed` | Undo refused. The past session is not put back (kept) |
| `test_week_changes.py::test_a_removal_applied_after_its_day_takes_nothing_off` | Refused as stale. Nothing taken off (kept), still open (kept) |
| `test_week_changes.py::test_a_change_undone_after_its_day_leaves_that_day_alone` | Undo refused. The past day is left alone (kept) |
| `test_week_changes.py::test_a_change_whose_new_day_passed_is_not_undone_into_a_double` | Undo a day later refused. The moved session is not put back on its old day (kept), and the calendar is unchanged |
| `test_week_changes.py::test_a_move_whose_new_day_passed_leaves_the_old_day_on` | Whole change refused. Both old days stay |
| `evals/sim.py` check, and `test_simulation.py::test_the_profile_and_late_yes_expectations_can_fail` | A late yes must be refused and must write nothing |

**Owner decision D3 (2026-11-13):** the day-bound behaviour stays in R1-01A.
The target (Option C first, then a bounded Option B) is in
`docs/adr/0001-weekly-plan-authorization.md`. Neither stage is authorized.

## BC-3: an undone change cannot be applied again

When an undo puts a removed entry back, Garmin gives it a new calendar id. The
proposal's sealed content includes that id, so the guard refuses to apply the
same proposal again ("executable proposal content changed").

| Test | Change |
|---|---|
| `test_tools.py::test_a_swap_undone_and_applied_again_swaps_again` | Re-apply refused. The hard session is on the day exactly once, and no removal is claimed |
| `test_week_changes.py::test_a_removal_undone_can_be_made_again` | Re-apply refused (409). The session is on the calendar exactly once |

**Owner decision D4 (2026-11-13), Option A, implemented:** a confirmed,
complete undo closes the proposal. Its status becomes `undone` and `undone_at`
is recorded; this is terminal.
- "Complete" means every placed session was taken off and every removed one
  was put back, with no outcome `unknown`. A partial, failed, refused or unclear
  undo keeps the proposal's state and is never called undone.
- `write_guard._validate` refuses any approval for an undone proposal ("proposal
  was undone and is closed"), before the digest check. `plan.apply` and
  `plan.undo` refuse it too. Grants are never reused.
- History is kept: the proposal file, its receipts and `writer_events` stay.
- The card shows an "Undone" state with no buttons. Where the adapter cannot
  cancel safely, undo of a placed session is refused up front and the card
  shows a note instead of the undo button.
- Regeneration (Option B) is deferred.

Tests migrated under D4 (the no-duplicate assertions are kept):

| Test | Change |
|---|---|
| `test_tools.py::test_undo_takes_the_session_off_the_calendar_and_leaves_the_workout` | Status is `undone`; a second undo is refused as closed |
| `test_tools.py::test_undo_puts_the_proposal_back_within_reach_of_a_second_apply` | A second apply is refused as closed; nothing goes back on the calendar |
| `test_tools.py::test_a_swap_undone_and_applied_again_swaps_again` | Re-apply refused as closed |
| `test_week_changes.py::test_a_removal_undone_can_be_made_again` | Status `undone`; re-apply refused (409) as closed |

New tests: `tests/test_capability_and_lifecycle.py` (successful, failed and
uncertain undo, stale re-application, web buttons, card state). Checked by
mutation: with the D2 and D4 code disabled, 8 of the 14 fail.

## BC-4: concurrent applies are serialised

A whole apply now runs under the database writer `flock`, so two applies cannot
meet at the claim.

| Test | Change |
|---|---|
| `test_tools.py::test_two_applies_at_the_same_moment_upload_the_session_once` | Both threads are released together before the apply, not at the claim. Exactly one upload, one claim and one session (kept). The loser says "already applied" or "another apply" |

## BC-5: the writer lock is re-entered only by its actual holder (D6)

Before, re-entry was decided by a `ContextVar` marker. A thread started with a
copied context (`contextvars.copy_context().run`, and so
`asyncio.to_thread`) inherited the marker and passed the lock without holding
it. The effect approval handed to controlled code travelled the same way.

Now (`write_guard.lock_for`, `_who`, `_Permit`, `_current_permit`):
- the lock records its holder as (thread id, asyncio task) per database key in
  this process, and only that holder re-enters;
- another task on the holder's thread is refused ("writer lock is held by
  another task on this thread") rather than sharing the lock or deadlocking;
- an effect approval is bound to the process id and the holder; it is refused in
  a copied context, in another thread or task, and after a fork;
- the holder entry is removed in `finally`, so an exception frees the lock.
Other processes are still kept out by the `flock`, as before.

Tests: `tests/test_writer_context.py` (7). Four failed before the fix.
No upstream assertion changed.

## Recorded safety harness (D5)

The 98 recorded safety cases now run in the gate from `tests/safety/`. Path
plumbing only; no assertion changed. Origin, hashes and changes:
`tests/safety/README.md`.

## Wording only

| Test | Change |
|---|---|
| `test_tools.py::test_the_summary_drops_the_claim_whose_step_failed` (2 cases) | Expected fragments follow the patch's wording ("not pushed to the watch", "could not read back executable workout"). The forbidden affirmative claims are still asserted absent |

## Migrations (assertions kept)

- **Writer setup:** every test store has an owner-initialised writer (`conftest.init_writer`), with its recovery anchor outside the athlete home.
- **Owner approvals:** `conftest.owner_apply`/`owner_undo`/`owner_tool_apply`/`owner_tool_undo`/`owner_click` get approvals only through the real authorize path. Web tests sign the owner in with a session token.
- **Current evidence:** `conftest.seed_current_evidence` stores today's synced evidence (the patch's own fixture values) for tests that press apply or undo.
- **Zone-seeding run:** `test_tools._seed_zones` moves its run to the previous week, because its zone-4 minutes filled this week's hard share.
- **Placed sessions:** sessions the app placed earlier go through the guarded apply (`conftest.place_through_the_app`), so a removal has a real receipt. The ids and titles are unchanged. Read-only tests whose premise is "no watch data" keep plain records.
- **Re-applying an uploaded workout:** resume tests carry over the workout exactly as uploaded. The patch verifies it before scheduling, so a name-only stub is refused.
- **Unclear removals:** the network fails right after the entry comes off, not before. The patch reads the calendar before cancelling anything.
- **FakeGarmin:**
  - schedule ids are monotonic, because the old counter reused a live id;
  - a documented fake-only `conditional_unschedule_workout`;
  - optional forced ids for placement.
- **Routes:** `/api/plan/authorize` is in the route table. Without an owner session it must answer 403 with the guard's reason.

## Source fixes made while reconciling

- A write-guard refusal during a removal was reported as an "unclear" network failure. It is a definite no-op and now says why (`plan._created_nothing`, `plan._why`).
- Applying an unknown proposal id lost the list of open proposals (`plan.missing_proposal_error`).
- `garmin.unschedule` refuses up front when the client has no conditional cancellation. Before, for an entry the app owns, `owner_target` passed, the `effect` was opened, and the missing method raised inside it, so an "unknown" external effect was recorded for a call that never reached Garmin.
- Proposals refuse to name entries the app cannot remove (BC-1).
- The writer-lock scope fix (commit `03c5996`, `tests/test_writer_lock_scope.py`).

## Tests added in the Owner review (2026-11-13)

- `test_week_changes.py::test_an_own_entry_that_changed_on_garmin_is_not_removed` (4 cases):
  an entry the app scheduled is not removed when Garmin now shows it pointing
  at another workout, listed twice, gone, or not a workout. The double records
  its conditional cancellation too, so the app must refuse on its own fresh
  read. Checked by mutation: with the identity check removed, all 4 fail.
- `test_week_changes.py::test_the_real_client_shape_cannot_remove_even_an_own_entry`:
  without conditional cancellation (the real library), nothing is removed.
- `test_writer_lock_scope.py::test_processes_racing_for_one_session_claim_get_exactly_one`:
  six processes race the session claim with no lock of their own; exactly one wins.
- Two BC-2 undo tests now pin the exact refusal ("stale approval or content
  digest") and show the same-day undo approval is granted (`conftest.owner_refusal`).

## Audit of 335888c (Owner directive, 2026-11-13): findings register

Current findings only. The earlier review findings (M-1..M-4, L1..L10) are in
the PR history and are not repeated here. Repro on 335888c: 5 failing tests in
`/mnt/project-files/r1/evidence/repro-before-335888c.txt` (outside the repo).
Every regression test below checks the returned status, the fake Garmin state,
the proposal claims and the writer events. Each was mutation-checked: removing
the fix makes it fail (mutation logs kept with the CTO evidence).

| Id | Severity | Invariant | Root cause on 335888c | Fix commits | Regression tests | Disposition |
|---|---|---|---|---|---|---|
| P1-01 | HIGH | An undo is complete only when every effect is confirmed. An `unknown` effect is never called undone. | `plan.undo` judged completeness from removals only; an `unknown` upload or schedule was ignored, so the proposal became `undone` (terminal) while a session might be on Garmin. | `0a32d72`, `98caddf` | `test_undo_integrity::test_p1_01_*` (3), `test_review_c_*`, `test_review_d_*`, `test_review_j_*` | FIXED (pending hosted CI on the new head) |
| P1-02 | HIGH | Undo never puts back a session that today's native decision or check-in forbids. | The put-back `schedule` effect was validated as the proposal's sealed sessions, not the workout actually being put back. | `0a32d72` | `test_undo_integrity::test_p1_02_*` (5) | FIXED (pending hosted CI) |
| P1-03 | HIGH | Never two sessions on one day: a replaced session is put back only after its replacement is confirmed gone. | The duplicate guard ran only when `change=True`, so a plain removal-and-replace undo restored the old session beside a new one whose cancellation failed. | `0a32d72`, `98caddf` | `test_undo_integrity::test_p1_03_*` (5), `test_review_a_*`, `test_review_b_*` (3), `test_review_o_*`, `test_review_p_*`, `test_review_an_unknown_put_back_claim_is_not_released_by_a_re_removal` | FIXED (pending hosted CI) |
| P2-04 | MEDIUM | The UI never promises before approval what the adapter cannot do. | `view["can_undo"]` was `can_cancel or not any(schedule_id)`, so a card shown before approval offered undo with the real adapter. | `b80daf2`, `98caddf` | `test_undo_integrity::test_p2_04_*` (2); `web-tests/cards.test.mjs` (P2-04 adapter case, incomplete-undo case) | FIXED (pending hosted CI; Node tests not in hosted CI, see M-3) |

Found by the internal adversarial review and fixed in `98caddf` (all inside
the same undo path, so tracked under the findings above):

- (a, o, p) an apply could place a replacement beside a put-back whose outcome
  is unclear, including after a crash before the proposal file was saved and
  for a cross-day plain swap. Now held back; `apply` refuses with "nothing was
  written … check Garmin Connect first".
- (b) a put-back claim was released on an unclear failure or crash and could be
  sent twice. Now `sending` before the request, `unknown` on an unclear failure.
- (c, j) the web undo route and the card said nothing was left on the calendar
  while a day was uncertain. The response now has `complete` and
  `uncertain_days`; the card shows "Not complete: <days> may still hold a
  session - check Garmin Connect."
- (d) a failed watch push (`device_push_request`) counted as an uncertain
  calendar day. It does not place anything on the calendar and is ignored.
- (e) wording: a refused put-back now says a new undo needs a new approval.
- Supersede rule: an `unknown` cancellation followed by a confirmed
  cancellation of the same schedule id is resolved; nothing else supersedes
  an `unknown` effect.

The internal adversarial probes are kept as `tests/test_adversarial_review.py`
(28). Their names describe the attack; their assertions require the safe
behaviour.

### Behaviour changes from this round

- An undo can now be refused up front ("undo refused, nothing was changed")
  when a session it would put back is not allowed today (P1-02).
- An undo with an uncertain day stays open (not `undone`) and names the day.
- The web undo response keeps `ok` = "something changed" and adds `complete`;
  the card treats the proposal as closed only when `complete` is true.
- While a put-back is unresolved, the proposal's replacement items are not
  applied.

### Known limitations (not fixed here)

- A provably refused upload, schedule or put-back still leaves an `unknown`
  writer event, so the proposal stays held or open until the operator
  reconciles it. Fail-closed; it costs convenience, not safety.
- The `undoProposal` click handler in `cards.js` is not exercised by a test;
  its rendering and the `complete` rule are.
- The writer policy digest changes again; an existing installation must
  accept the new policy before writing.

## Audit of 75a43f6 (second independent audit, 2026-11-13): R2-01, R2-02

"R2-01/R2-02" name findings of the second audit round, not the R2 milestone.
Independent reproduction on `75a43f6`: 22 failing cases, 2 passing controls
(`/mnt/project-files/r1/evidence/repro-r2-before-75a43f6.txt` and
`test_audit_r2_repro.py`, outside the repo). Against the fix: 23 of 24 pass;
the one difference is by design (the confirmed restore event now also carries
`expected_digest`).

| Id | Severity | Invariant | Root cause on 75a43f6 | Fix | Regression tests | Disposition |
|---|---|---|---|---|---|---|
| R2-01 | HIGH | An incomplete or invalid receipt never becomes a confirmed effect or a confirmed restoration. | `write_guard.effect` marked every event `confirmed` when the call raised nothing; `garmin.schedule` returned `None` for a missing id, `int(True)`=1 and -5 passed; `_restore_replaced` then set `restored=True`, released its claim and the undo could close. `upload_workout` and apply `_place` had the same confirmed-without-receipt event. | `b852444`: `receipt_id` (1..2**63-1, canonical digits) checked in `effect` for `schedule` and `upload`; otherwise the event stays `unknown` and `IncompleteReceipt` is raised; `_created_nothing` treats it as unclear. | `test_receipt_and_content::test_r2_01_*` | FIXED (pending hosted CI) |
| R2-02 | HIGH | Undo restores only a workout whose remote executable content matches the approved prescription, through a conditional schedule. | Restoration scheduled the old workout id with no read-back; `verify` was not used and does not check `workoutId`. | `b852444`, `2dfa04f`: preflight before any cancellation (identity, `verify`, digest) refuses the whole undo; a re-check just before the write; restoration only through `conditional_schedule_workout(workout_id, day, expected_digest)`; `effect` refuses an undo schedule without a digest; `verify` checks the top-level sport and refuses unknown or bool enum ids. | `test_receipt_and_content::test_r2_02_*` | FIXED (pending hosted CI) |

Internal final review (three rounds, reviewer not an author; probes kept as
`tests/test_final_review_probes.py`, 217): round 1 found F1 (MEDIUM, ids the
database cannot hold were confirmed then lost), F2 (MEDIUM, top-level sport
unchecked), F3 (LOW, fixture read back a deleted workout), F5 (LOW, `'007'`
accepted); round 2 found G1 (MEDIUM-LOW, unknown enum id beside a known key
passed `verify`). All fixed; round 3 verdict PASS at `c9b6852` (source
unchanged since). F4 accepted: a provider decline leaves the event `unknown`
until operator reconciliation (the existing fail-closed rule).

### Provider limitation (R2-02 time of check / time of use)

garminconnect 0.3.20 `schedule_workout(id, date)` sends only the date: no
version, ETag or condition, and `update_workout` edits a workout in place
under the same id. A read-back followed by a schedule is not atomic, so the
real provider cannot guarantee that what is scheduled is what was verified.
Restoration therefore requires the atomic conditional capability
`conditional_schedule_workout`, which the real client lacks
(`garmin.can_restore_safely()` is False): with the real adapter every undo
that would put a session back is refused up front. Undo by removal was
already refused there (D1), so real-adapter behaviour does not change. The
fake's conditional call is a test double, not a verified provider contract;
the future R2B acceptance gate for restoration stays BLOCKED until a provider
capability with these semantics is verified.

### Behaviour changes from this round

- A `schedule` or `upload` answer without a valid id leaves the effect
  `unknown`, the claim held, the day named; nothing retries it.
- Undo of a change that took sessions off is refused before anything is
  written when the adapter cannot schedule conditionally, or the old
  workout's content, identity or sport differs from what was approved.
- `verify` (also used by apply's read-back) refuses a top-level sport other
  than running and enum ids that are unknown, bool or not int.
- The card's `can_undo` needs the conditional scheduling too when the
  proposal replaced sessions (no change with the real adapter).

### Test fixture changes (reviewed)

- `tests/conftest.py`: fake-only `conditional_schedule_workout`;
  `ACCOUNT_LIBRARY`, one Garmin library per test, so a workout placed through
  `place_through_the_app` with one double reads back unchanged through the
  next (13 existing undo tests needed it; no expectation changed).
  `delete_workout` removes from it too.
- `test_undo_integrity::test_p1_02_restore_under_a_hard_decision_puts_the_same_workout_back`:
  the exact confirmed evidence now includes `expected_digest` (stricter).

### Residual limitations

- Apply `_place` reads back and verifies, then schedules unconditionally: the
  same check-then-write window exists for a workout the app uploaded moments
  earlier. Not changed (out of this unit's scope); LOW.
- Strict int enum ids: if real Garmin returned string ids, apply would report
  MISMATCH (fails closed). Not verifiable without provider access.

## Audit of 97b22fe (third independent audit, 2026-11-13): R3-01, R3-02

"R3-01/R3-02" name findings of the third audit round, not a milestone.
Independent reproduction on `97b22fe`: 68 failing cases, 30 passing controls
(`/mnt/project-files/r1/evidence/repro-r3-before-97b22fe.txt` and
`test_audit_r3_repro.py`, outside the repo).

| Id | Severity | Invariant | Root cause on 97b22fe | Fix | Regression tests | Disposition |
|---|---|---|---|---|---|---|
| R3-01 | HIGH | A cancellation is confirmed only on the adapter's exact success answer (`True`); exact `False` is a decisive refusal; anything else is ambiguous and never becomes a confirmed removal. | `garmin.unschedule` tested the conditional call's answer by truthiness, so `{"status":"unknown"}`, `1`, `"OK"` confirmed the event; undo then put the old session back beside the replacement and closed `undone`. | `1055bab`: `res is True` sets `acknowledged`, `effect` confirms an unschedule only with it; `False` raises `Denied`; anything else raises `write_guard.AmbiguousOutcome` (not a `Denied`), recorded by answer type only; `_created_nothing` never treats it as a no-op; `cancellation_unresolved` refuses a re-send of that schedule id. | `test_cancellation_contract`, `test_r3_review_probes` | FIXED (pending hosted CI) |
| R3-02 | HIGH | A replacement is not scheduled while the removal it depends on is refused, failed or unresolved (Owner wording). | The apply pending loop placed every item after the removals were tried, whatever their outcome: refused, unclear or failed removals left both sessions on the day. Pre-existing; not caused by R3-01. CTO-reported, then confirmed by the internal contract reviewer. | `1055bab` (hold dependent items), `68dbc17` (Owner decision Option A: same-day add in a change is dependent; across proposals; disclosure; `held_by`), `7455426` (review F-1..F-4). | `test_same_day_dependency`, `test_r3_final_fixes`, `test_r3_final_review_probes`, `test_dependency_checker` | FIXED (pending hosted CI) |

Internal contract-adversarial review, round 1 (on `1055bab`, reviewer not an
author): REQUEST CHANGES. F1 MEDIUM (a confirmed cancellation was lost when
the process stopped before the proposal file was saved), F2 MEDIUM (an
unsettled removal-only change said "nothing was taken off"), F3 MEDIUM (undo
told the athlete to remove the session it keeps), F4 (same-day add beside a
refused removal: sent to the Owner, decided as Option A), F-A01b question.
Fixed in `ebb58ee`; probes kept as `tests/test_r3_review_probes.py` (36; the
F4 and F-A01b probes archived as evidence, not committed failing).

Round 2 (on `68dbc17`, fresh reviewer): REQUEST CHANGES. F-1 MEDIUM (ledger
replay cleared a live entry re-scheduled under a reused schedule id), F-2
MEDIUM (a never-attempted removal in another proposal held an independent
addition, undisclosed), F-3 MEDIUM (an unsettled removal stopped holding when
its proposal file expired), F-4 MEDIUM (undo put an entry back beside a
session another change placed after the removal), F-5 LOW (coverage), F-6 LOW
(this register), F-7 LOW (held sessions not on the card). Fixed in `7455426`
and here; probes kept as `tests/test_r3_final_review_probes.py`.

Round 3 (re-review of `7455426`, same reviewer): round-2 fixes confirmed
(9 mutations, all caught); REQUEST CHANGES. N-1 MEDIUM (the completeness check
missed raw transports such as `connectapi`, `garth`, attribute aliases and a
write under the wrong effect operation), N-2 LOW (mutation G is NOT equivalent,
correcting the earlier claim: a file entry left unclear by a read that failed
before the effect has no ledger event, so only the file source holds), N-3 LOW
(a refused foreign removal stopped holding after the proposal TTL), N-4 LOW
(a file kept by cleanup was on no surface), N-5 LOW (the contracts doc
overstated reconciliation). Fixed in `190cb53`; probes kept as
`tests/test_r3_rereview_probes.py`. CTO decision on N-3: a refused or failed
foreign removal holds same-day additions until its day has passed (date
bounded), whatever the proposal TTL.

Round 4 (final review of `c01981b`): N-1..N-5 confirmed (7 of 8 mutations
caught); REQUEST CHANGES, LOW only. L-1 (a kept change with a placed item on a
past day was still on no surface), L-2 (provenance list incomplete), L-3 (the
completeness check's fail-closed default had no test; mutation N1d survived).
Fixed in the commit after `c01981b`; probes kept as
`tests/test_r3_final3_probes.py`. The reviewer's scanner blind-spot probe
(module-level `garth`, `requests`, a non-literal `getattr`) is kept as evidence
only: production code has none of these shapes.

### Rules now in force (R3-02 and the Owner's Option A decision)

- Within one change, a removal and an addition on the same day are a
  replacement even without a link; in a plain swap every item depends on
  every removal. The addition goes on only after every such removal answered
  exactly `True` (or a confirmed event replays from the ledger). No pairing.
- Across proposals, an addition waits for a removal on its day in another
  live proposal that was attempted and is refused, failed or unsettled. A
  removal never attempted holds nothing (Owner §1 wording). Unsettled holds
  come from the writer ledger, so they survive the proposal file's expiry;
  `cleanup` keeps a file that still carries an unsettled outcome.
- A hold known at filing is disclosed in the preview and change lines; one
  that arises after approval is reported at apply (`held_by`, warning, card
  line). Holding executes less than was approved. Approvals sealed before this
  code cannot execute: the policy digest changed.
- Undo refuses, before any write, to put an entry back on a day where another
  change placed a session after that entry's confirmed removal.
- The ledger replay of a confirmed cancellation never clears a later confirmed
  scheduling of the same id.
- A refused or failed removal in another proposal holds until its day has
  passed; `cleanup` keeps that file until then, and `changes_on_calendar`
  lists a kept file with `kept_days`.

### Behaviour changes from this round

- An unknown cancellation is never sent again; the day stays named until
  reconciled.
- A fresh calendar read without the entry no longer records the app's own
  removal when the app's cancellation is unsettled.
- Dependent additions are held instead of placed; the view gains `held`.
- An unsettled removal-only change reports "not complete", never "nothing
  was changed"; the web route answers `ok: false`.

### Existing expectations changed (each previously asserted unsafe behaviour)

- `test_week_changes::test_an_unclear_removal_can_be_tried_again_and_says_so`
  (R1-01A R3-01): asserted a re-send after an unknown answer; now no re-send.
- `test_week_changes::test_an_unclear_removal_that_did_come_off_is_recorded_as_off`
  (R1-01A R3-01): asserted the app's removal from a fresh read alone and a
  later put-back; now not recorded as removed, day named, nothing put back.
- `test_tools::test_undoing_a_swap_whose_removal_failed_does_not_put_the_entry_on_twice`
  (R1-01A R3-02): the replacement went up beside the entry whose removal
  failed; now it waits, and undo has nothing to take off.
- Within the new R3 files (`7455426`): the two `addition-first` split cases
  now place the addition (F-2, never-attempted removal holds nothing); the
  `held` view expectation gains `name`, `title`, `day` (F-7).

### Open, not changed here (Owner questions)

- F-A01: apply verifies, then schedules without a content condition (the
  pinned client has none).
- F-A01b: `_place` requests a device push even when the schedule failed or is
  unknown; the push is not reported.
- No operator tool resolves an unknown `unschedule` (or a proven-no-effect
  upload/schedule) event; such events keep the day named, undo open, and
  policy acceptance refused until reconciled (fail closed).
- `_created_nothing` treats some exception classes and 4xx statuses as proof
  that nothing was sent, with no real-library contract basis.

## Audit of be07cfd (fourth independent audit, 2026-11-14): R4-01, R4-02, R4-03

"R4-0n" name findings of the fourth audit round, not a milestone. The
auditor's own reproduction files were not available. Reconstructed
reproductions on `be07cfd`: 3 failed, 2 passing controls
(`/mnt/project-files/r1/evidence/repro-r4-before-be07cfd.txt`). They are kept
byte-identical in the tree as `tests/reproduce_dependencies.py` and
`tests/reproduce_replay_race.py` (not collected by the default pattern;
re-exported as `test_repro_*`), and all 5 pass on the fix.

| Id | Severity | Invariant | Root cause on be07cfd | Fix | Regression tests | Disposition |
|---|---|---|---|---|---|---|
| R4-01 | HIGH | A dependent replacement proceeds only when its specific removal is positively established. | The dependency guard selected removals with `removed is None`; `removed=False` (target changed or gone, skipped) fell outside it, so the replacement went on beside the changed entry. Other gates had the same negative-state filter. | `4bd9b90`: one helper `plan._removal_established` (removed is True, not restored or put back, a confirmed apply-side `unschedule` by this proposal for the exact schedule id and workout id, no later confirmed or unknown `schedule` of that workout), used by every gate through `_hold_state`. A dependent of a not-removed entry is refused ("file a new change"), never placed. `5c6bb56`, `01d1644`, `8b550d2`: refused sessions are not pending; only an own refusal is final; a foreign one is final only while its holder cannot be undone. | `test_r4_positive_prerequisites`, `test_r4_review_probes`, `test_repro_*` | FIXED (pending hosted CI) |
| R4-02 | HIGH | A relevant unknown placement must not permit an undo that a confirmed one would block. | `_placed_after_removal` counted only confirmed placements with a receipt id. A lost answer, a missing receipt or a crash after send left no schedule id, so undo restored the old session beside it and closed `undone`. | `4bd9b90`: counts confirmed, unknown and in-flight placements by other proposals on the day after the removal; only a confirmed cancellation of that exact receipt supersedes one. `5c6bb56`: a swept claim takes its day from the ledger (no global hold). | `test_r4_undo_unknown_placement`, `test_r4_review_probes`, `test_repro_*` | FIXED (pending hosted CI) |
| R4-03 | HIGH | Stale recovery must not clear a newer association or release a newer claim. | Read-triggered ledger replay decided outside the writer lock, then cleared the schedule association and deleted the claim unconditionally. | `4bd9b90`: `_replay_plan` is a pure decision; replay takes the writer lock non-blocking, re-decides inside it and acts only on that decision (skips when busy); `release_schedule_claim(only_done_for=...)` is a compare-and-delete. | `test_r4_replay_consistency`, `test_r4_process_safety`, `test_repro_*` | FIXED (pending hosted CI) |

The decision point is inside the writer lock (the linearization point for
local state). There is no single transaction across SQLite, the proposal
files and Garmin; ordering across them is by the writer ledger (unknown
first, confirmed only on the operation's contract).

Adapted R4-03 hooks: the original hook paused the reader after its
pre-check. Under the fix that pause is before the lock, so the reader
re-reads and does not replay; the original test passes but no longer reaches
the stale window. The adapted tests pause after the whole decision, inside
the lock (the writer then legitimately blocks until the reader is done; not a
deadlock: the lock is re-entrant per holder and no path holds a SQLite
transaction while waiting for it), with the writer inside the lock (the
reader's replay skips), and with many readers; plus separate processes on the
real flock and SQLite file, and fresh-process restarts after `os._exit(137)`
at each persistence step.

### Existing expectations changed (each previously asserted the R4-01 defect)

- `test_cancellation_contract::test_an_entry_gone_without_any_cancellation_sent_is_not_this_apps_removal`
  (R1-01A R4-01): asserted that the replacement was placed and the undo closed
  `undone`; now the replacement is refused (not removed as approved).
- `test_tools::test_a_swap_is_checked_again_at_apply_time_not_only_when_proposed`
  (R1-01A R4-01): asserted that the easy session was still written beside the
  changed entry; now it is not, and the athlete is told to file a new change.

### Internal review

Fresh contract-adversarial reviewer (not an author), four rounds:
`4bd9b90` REQUEST CHANGES (RV4-01 P1, RV4-02..04 P2, P3 notes), `5c6bb56`
REQUEST CHANGES (RV4-10 P2), `01d1644` REQUEST CHANGES (RV4-13 P2),
`8b550d2` APPROVE FOR PUSH (RV4-15..17 P3). Details per round below.

## Review of 4bd9b90 (R4 candidate, 2026-11-14): RV4-01 .. RV4-07

Tests: `tests/test_r4_review_probes.py` (the reviewer's probes, with
assertions that require the safe behaviour), one added worker check in
`tests/test_r4_process_safety.py`, and one web test in `web-tests/cards.test.mjs`.

### Behaviour changes from this round

- RV4-01: a `sending`/`unknown` scheduling claim whose file was swept no
  longer holds every undo on every day. Its day comes from that proposal's
  `schedule` writer events. `cleanup` keeps a file while it carries an
  eventless such claim. Only a claim with no file AND no event (a file
  deleted outside the app) still counts on every day.
- RV4-04: a session refused by a `NOT_REMOVED` removal is not counted by
  `pending_of`. The summary says "NOT put on Garmin ... file a new change",
  never "apply this proposal again". The card view gains `refused`, and the
  card offers no apply.
- RV4-05: the warning for a restore the provider declined inside the write
  now says that a new undo will not put it back. The refusal itself is
  unchanged.

### Kept as is (decided)

- RV4-06: an eventless claim older than the removal still blocks its day.
  This is kept fail closed by choice. `effect()` commits its event before
  the provider call, so a missing event does show that nothing was sent
  (RV4-12 corrected the earlier rationale). The claim is held because
  nothing resolves it yet; that is a reconciliation matter. The reviewer's
  probe (which asked for the opposite) is kept with the fail-closed
  assertion.
- RV4-11: a file kept for an eventless claim is never released until
  reconciliation exists (documented, unchanged).

### Mutation adequacy (RV4-03)

The reviewer's 13 survivors were re-run with the builder's copy of
`mutate_rv4.py` on scratch copies of the tree, with the worker import fixed.
Results:

- **Killed through reachable states:** e3 (an id reused by a restore), e4
  (an id reused for another workout after a hand deletion), e5 (an in-flight
  claim on another day), h1 (an asyncio sibling task).
- **Killed only at the contract level, on states the API does not reach:**
  - c1, c2, c3 (`_removal_established` clause (c)): an apply-side
    cancellation carries the entry's own (schedule id, workout id); undo
    cancels only items; a complete undo is terminal (D4);
  - g2: through the API, the one route found (a declined restore) is held
    first by `_held_by_unclear_restore`;
  - g3: an `unschedule` the ledger holds with an unchanged file needs a
    crash between a proven no-op and the file save;
  - f4: a row with `workout_id` set is always `done`, see below.
- **Survive:** f2, f3 (the claim release at the replay and undo call sites
  made unconditional). **Correction (final audit of ce7c840, AF-06): f2 is
  NOT equivalent.** A stale reader that decided before the lock, while a
  newer apply recovered, claimed the scheduling (`sending`) and died before
  its `schedule` event existed, still has the step in its in-lock re-plan
  (no later event), and an unconditional release deletes the newer claim.
  The auditor reached that state through the API (probe af11); it is now
  `tests/test_r4_af_final_audit.py::test_af06_stale_replay_never_releases_a_newer_eventless_claim`,
  which kills the f2-equivalent mutant RP-cad. The argument below holds for
  f3 (the undo loop runs under the writer lock with no stale decision) and
  for `done` claims only. In `Store`, the only statement that sets
  `workout_id` also sets `state='done'` (`record_proposal_item`). Every
  other UPDATE requires `workout_id IS NULL` or `state='in_flight'`. A
  schedule association with a calendar id is written (`record_workout`)
  only after that statement. So whenever the undo loop or the replay
  releases the claim of an item it cancelled, the claim is either absent or
  `done` for that item's workout (fixed per item index). A newer placement
  could re-take the claim only after this release, and the replay is
  stopped first by the later-schedule check (f5, f6 killed).
- New mutants for this round (e6a/e6b/e6c, n1-n4): all killed.

### Existing expectations changed

- None. The process-safety workers now import `runspector` from the tree
  the test sits in (RV4-02). Their assertions are unchanged.

## Re-review of 5c6bb56 (2026-11-14): RV4-10 .. RV4-12

- RV4-10: only a session's OWN `NOT_REMOVED` removal refuses it for good
  (`plan._refused`, `refused_items`, server `refused`, card). A session held
  by another change's `NOT_REMOVED` removal stays pending. The card says it
  waits and keeps the apply; the apply warning says "while that change
  stands". While the hold is live, the apply still writes nothing. The
  RV4-04 web test now names the card's own proposal in `held` (an own
  refusal, as it meant); its assertions are unchanged.
- RV4-11, RV4-12: documentation only (see WRITER_CONTRACTS, R4-02).

## Final review of 01d1644 (2026-11-19): RV4-13

- RV4-13: a session held by another change's `NOT_REMOVED` removal stays
  pending only while that change can be undone (`plan.can_be_undone`, the
  predicate factored out of `undo`'s early refusals as `_undo_scope`). If it
  cannot be undone (it placed nothing), the hold lasts until the day has
  passed, so the session is refused: no apply, no "apply this proposal
  again", and the athlete is told to file a new change for another day.
  This is recomputed on every reconciled read (`stuck_by`). The apply's
  hold decision is unchanged.
- RV4-14 (P3, documented, not changed): the held line is the last apply's
  record and is not recomputed on read.
- Existing expectations changed: none. `held_by` and the card's `held`
  view keep their shape; the new state is the separate `stuck_by`.
- Mutation (builder copy of `mutate_rv4.py`, scratch copies): m1-m8 cover
  the new predicate use (`_refused` ignoring `stuck_by`, `can_be_undone`
  always True / ignoring put-backs / ignoring unproven removals, no
  refresh on read, an undone holder counted stuck, the apply wording and
  the status line). All are killed; n1, n2 and n5 were re-run and are
  killed.

## Final review of 8b550d2 (2026-11-19): APPROVE FOR PUSH, RV4-15 .. RV4-17

- The `_undo_scope` refactor is equivalent: same checks in the same order;
  the put-back list is computed earlier under the same lock (a pure read).
- `stuck_by` is advisory only; the apply's hold decision never reads it.
  It is saved only by `_finish` and undo's final save, under the writer lock.
- RV4-15 (P3): a test for two changes that hold each other
  (`test_r4_review_probes::test_two_changes_that_hold_each_other_are_both_refused_and_the_read_terminates`);
  it kills the reviewer's mutant s4 (recursion guard removed).
- RV4-16 (P3): residual later undo refusals documented in WRITER_CONTRACTS.
- RV4-17 (P3): documented, not changed (see WRITER_CONTRACTS).
- No source change after `8b550d2`; the commit after it adds this test,
  documentation and two `R1-01A R4-01` markers only.

## Final audit of ce7c840 (2026-11-20): AF-01 .. AF-07

Internal independent audit of `ce7c840`
(`r1/evidence/r4-final-audit-ce7c840/AUDIT-ce7c840.md`): no P1, three P2,
four P3. The auditor's probes are kept as tests that require the safe and
honest behaviour (`tests/test_r4_af_final_audit.py`; real SIGKILL in
`tests/test_r4_af_sigkill.py`; the card in `web-tests/cards.test.mjs`).

| Id | Severity | Disposition | Change | Tests |
|---|---|---|---|---|
| AF-01 | P2 | FIXED | The replay plan also matches an undo step whose claim is provably orphaned: the ledger's confirmed undo-side cancellation of the workout has no later `schedule` event, the app's record holds no calendar id, and the session's scheduling claim is `done` for that workout, all read from the store under the lock (`plan._orphaned_schedule_claim`, `Store.schedule_claim_holder`). The release is the same compare-and-delete. WRITER_CONTRACTS "Not claimed" corrected. | `test_af01_*` (3), `test_r4_af_sigkill::test_k4_*`, `test_k5_*` |
| AF-02 | P2 | FIXED | `apply` checks every target of a replacement group (`plan._replacement_groups`) before any cancellation; if one is not as approved, the rest of that group is `withheld` (never sent) and its sessions are refused. A target that changes after that check (the conditional cancellation refuses it) is disclosed: `taken_off_list` in the card view for every proposal; the card names what came off and offers the undo whenever the adapter can undo. | `test_af02_*` (8 incl. 2 parametrized ids), `cards.test.mjs` AF-02 case |
| AF-03 | P2 | FIXED | A `NOT_REMOVED` entry holds another change's day unless the change wrote nothing and asked nothing for it: the first look found the approved id empty (`target_gone`), or AF-02 withheld it, and the ledger holds no `unschedule` for it. Refused, failed or changed-target removals still hold (N-3, R4-01 risk). Own sessions are always refused (R4-01). Rule written into WRITER_CONTRACTS. | `test_af03_*` (4, incl. two controls that still hold) |
| AF-04 | P3 | PARTLY FIXED, rest documented | `effect` records `failure{class, nothing_sent}` for `schedule` as for `unschedule`; `nothing_sent` is True only for a `Denied` inside the effect (the provider declined the conditional put-back with exactly `False`). Such an event is no placement for another undo and does not hold another proposal's session; the own proposal keeps RV4-05. Hold text "has not come off" replaced. A refused-connection (class-name hint) scheduling stays an open question: documented limitation, fail closed. | `test_af04_*` (5) |
| AF-05 | P3 | FIXED | Under the lock, before any replay write, `write_guard.refuse_in_recovery` (the `_matched_anchor` check): no read-side replay while the writer is locked for recovery. | `test_af05_*` |
| AF-06 | P3 | FIXED (test gap) | The auditor's af11 adopted; it kills mutant RP-cad. The f2 "equivalent" statement above is corrected. | `test_af06_*` |
| AF-07 | P3 | DOCUMENTED (fails closed) | Limitation added to WRITER_CONTRACTS beside RV4-08; pinned fail closed. | `test_af07_*`, `test_r4_af_sigkill::test_k3_*` |

### Existing expectations changed

- `tests/test_tools.py::test_a_swap_entry_that_changed_is_left_and_the_next_one_is_still_removed`
  (marked `R1-01A R4-AF-02`). It asserted the unsafe AF-02 behaviour: a plain
  swap replacing two entries, the first changed in Connect, and the second
  still taken off (a net removal; the replacement itself is refused since
  R4-01). It now asserts that the second stays on the calendar, is named
  ("did NOT remove ... Tempo 3x10"), and both entries end `removed=False`.
  The first entry's assertions are unchanged. The test keeps its name so the
  inventory id stays stable; its docstring says why.
- Nothing else. No test or assertion was deleted, skipped, xfailed or
  weakened. `tests/reproduce_dependencies.py` and
  `tests/reproduce_replay_race.py` are byte-identical.

### Not changed

- Option A, legitimate same-day doubles, the conservative undo guard (F-4,
  R4-02), RV4-05 (own undo after a declined put-back), the eight earlier
  corrections, M-3, F-A01, F-A01b, the reconciliation tool and
  `_created_nothing`. The `schedule` failure record is an addition in
  `effect` that changes none of their behaviour.

### Mutation (builder, scratch copies, `PYTHONPATH=<copy>/src`)

Subset: the auditor's 462-test set plus `test_r4_af_final_audit.py` and
`test_r4_af_sigkill.py`, `-x`, offline (`unshare -rn`).

- The auditor's `mut/mutants.py` (37 incl. BASE) on `73da76c`: BASE 486
  passed; 34 killed, including RP-cad (by
  `test_af06_stale_replay_never_releases_a_newer_eventless_claim`).
  Survived: CD-undo and CB-undone, both judged equivalent by the auditor
  (f3: the undo loop runs under the writer lock with no stale decision;
  CB-undone: both callers skip undone holders first).
- Builder mutants for the new code (19): all killed. OR-wid, AF2-prev and
  AF3-tried survived the first run on `73da76c` and are killed by the three
  tests added after it (`test_af01_orphan_rule_...` extra assertion,
  `test_af02_an_entry_found_gone_earlier_in_the_same_apply_withholds_its_group`,
  `test_af02_a_withheld_entry_that_was_refused_before_still_holds_its_day`).

## Final audit of 9cff22b (2026-11-20): AG-01 .. AG-04

Internal independent audit of `9cff22b` (`AUDIT-9cff22b.md`): one P1, one
P2, two P3, gate FAIL. The auditor's probes are kept as tests that require
the safe and honest behaviour (`tests/test_r4_ag_final_audit.py`; real
SIGKILL and fresh processes in `tests/test_r4_ag_sigkill.py`).

| Id | Severity | Disposition | Change | Tests |
|---|---|---|---|---|
| AG-01 | P1 | FIXED | The undo's "a later change moved it on" guard is decided from the writer ledger (`plan._moved_on`), not only from the best-effort `taken_off_by` file mark. Moved on: this proposal's CONFIRMED `schedule` receipt (S, W) has an apply-side `unschedule` of exactly (S, W) by another proposal, confirmed or unknown (only an exact decline, `failure{Denied, nothing_sent: true}`, does not count), and no later confirmed scheduling of W is what the app's record holds now. With the record empty, only this proposal's own confirmed undo-side cancellation of that later placement counts as put back (its own crash window). Loss of evidence refuses. The mark still refuses too. | `test_ag01_*` (10 incl. 2 parametrized ids), `test_r4_ag_sigkill::test_g1_*`, `test_g2_*` |
| AG-02 | P2 | FIXED | The day is part of the target. The AF-02 preflight and the apply loop (`plan._target_as_approved`), the undo loop, and `write_guard.owner_target` (raw provider row) compare the entry's day with the approved day. A moved entry is a changed target: never cancelled, its group withheld, the warning names both days, no "Removed from the calendar". | `test_ag02_*` (6 incl. 2 parametrized ids) |
| AG-03 | P3 | DOCUMENTED, pinned; text fixed | Making the apply strict (no claim release on a class-name hint) changes seven established liveness expectations, so the asymmetry is kept and written down precisely in WRITER_CONTRACTS ("AG-03"); the choice is the Owner's. The apply's text no longer contradicts the undo's: only a `Denied` says "apply the proposal again"; a hint says "NOT scheduled as far as this app can confirm ... not proven: look at D". | `test_ag03_a_refused_connection_scheduling_is_retried_but_stays_unconfirmed` |
| AG-04 | P3 | FIXED (test gap) | The auditor's two probes adopted; they kill W3 and W4 (adapted to the AG-02 code). | `test_ag04_gone_target_withholds_its_group_mate`, `test_ag04_past_day_target_withholds_its_group_mate` |

N-1: Owner policy, not changed. N-2: `test_tools.py::test_a_swap_entry_that_changed_is_left_and_the_next_one_is_still_removed`
is NOT renamed. Its docstring and the `R1-01A R4-AF-02` marker say why its
name no longer describes the assertion; the inventory id stays stable.

### Claims corrected (the audit's three contradicted claims)

- WRITER_CONTRACTS "Not claimed": the replay never redoes the other
  proposal's `taken_off_by` mark. The guard no longer depends on it (AG-01).
- AF-02 "a plain swap or a set of moves can no longer become a net removal
  the athlete never approved": true only once "as approved" includes the
  day (AG-02). The AF-02 row above is read with that correction.
- AF-04 "the hints have no contract basis, so they never grant ...": true for
  the undo side only. The apply side retries a scheduling and re-sends a
  cancellation on the same hints (AG-03).

### Existing expectations changed

- None. No test or assertion was deleted, skipped, xfailed or weakened.
  `tests/reproduce_dependencies.py` and `tests/reproduce_replay_race.py` are
  byte-identical.

### Not changed

- Option A, legitimate same-day doubles, the conservative undo guard (F-4,
  R4-02), RV4-05, the eight earlier corrections, AF-01..AF-07, M-3, F-A01,
  F-A01b, the reconciliation tool and `_created_nothing`.
- The auditor's `af04` and `test_af04_refused_connection_does_not_hold_another_undo_after_it_was_resolved`
  probes still fail, by the documented AG-03 asymmetry (fail closed).

### Mutation (builder, scratch copy of the AG candidate, `PYTHONPATH=<copy>/src`)

Subset: the 462-test set used for AF, plus `test_r4_af_*`, `test_r4_ag_*`
and `tests/test_tools.py`, `-x`, offline (`unshare -rn`); 669 tests on the
unmutated control. Builder mutants (`mutants_ag.py`, 24 plus BASE) on the
AG candidate before its last three tests were added:

- Killed (15): MO-mark-only, MO-unknown, MO-denied, MO-later, MO-empty,
  MO-empty-never (liveness), AG2-day, AG2-loop, AG2-ot, AG2-undo, AG2-text,
  AG3-qual, AG3-proven, and the auditor's W3 and W4 (adapted to
  `_target_as_approved`: killed by `test_ag04_past_day_*` and
  `test_ag04_gone_*`).
- Survived, then killed by a test added after the run (2): AG2-pre (the
  preflight without the day) by `test_ag02_moved_target_withholds_its_group_mate`;
  MO-rec (the record id not compared) by
  `test_ag01_a_record_that_disagrees_with_the_last_put_back_counts_as_moved_on`.
  Each re-checked on a scratch copy: the new test fails on the mutant.
- Survived, judged equivalent or stricter only (7), never more permissive in
  a reachable state:
  - MO-mine-any, MO-mine-unk: counting other proposals' or unknown receipts
    as this proposal's only adds cancellations that count as "off" (stricter);
    an unknown `schedule` event carries no receipt id in the app's paths.
  - MO-own, MO-action: an apply-side cancellation of a proposal's own
    receipt, or another proposal's undo-side cancellation of it, is not
    reachable (a proposal cannot replace its own session; an undo takes off
    only what its own file and receipts name, `owner_target`); counting them
    would only refuse more.
  - MO-sid: counting a cancellation of W under any calendar id only refuses
    more; every such cancellation by another change is a real move-on.
  - MO-last-unc: an unknown last scheduling with a receipt id cannot match
    the record (the record is written only after a confirmed receipt).
  - MO-empty-own: an undo-side cancellation of W's last put-back by a
    proposal other than this one is not reachable (the put-back is restored
    into this proposal's file; the other proposal is `undone`).

## Final audit of 883b215 (2026-11-21): AH-01 .. AH-06

Internal independent audit of `883b215` (`AUDIT-883b215.md`): two P1, three
P2, one P3, gate FAIL. The auditor's probes are kept as tests that require
the safe behaviour (`tests/test_r4_ah_final_audit.py`; the real
requests/urllib3 TLS probe in `tests/test_r4_ah_real_stack.py`).

| Id | Severity | Disposition | Change | Tests |
|---|---|---|---|---|
| AH-01 | P1 (regression of 883b215) | FIXED | "Moved on" (mark or ledger, `plan._moved_on_by`) is a PREFLIGHT of `undo` and refuses the whole undo with nothing written; the text names the change and says when its cancellation's outcome is unknown. An unknown foreign cancellation that only a class-name hint calls harmless counts as "may have come off" for both readings: `_moved_on_by` and the undo's own cancellation (`write_guard.foreign_cancellation_open` in `owner_target`). | `test_ah01_p08_*`, `test_ah01_an_undo_never_takes_its_own_session_off_*`, `test_ah01_moved_on_refuses_the_whole_undo_before_any_take_off` (kills the timing mutant) |
| AH-04 | P1 (pre-existing; supersedes AG-03) | FIXED, fail closed | `_place` releases a scheduling claim only for a `Denied`; any other failure keeps it `unknown` (`schedule_unknown`, not pending, never sent again). Before claiming, an open `schedule` event of the workout in the ledger refuses (`plan._open_scheduling_of`). Summary, warning and `doctor` text no longer promise "will not be written twice" for an unclear step. `_created_nothing` is unchanged. | `test_ah04_p03_*`, `test_ah04_an_open_scheduling_holds_*`, `test_ah04_a_proven_no_op_scheduling_is_still_retried` (control), `test_r4_ah_real_stack::test_ah04_p04_*` (2), `test_ag03_ah04_*` |
| AH-02 | P2 | FIXED | A group member whose cancellation outcome is open spoils its group in the AF-02 preflight (rest withheld). One unclear and not re-read in this apply holds the rest back for this apply. | `test_ah02_p02_*` (incl. the control) |
| AH-03 | P2 | FIXED | In the loop, once a member did not come off, the rest of its group is not sent: withheld if it was refused for good, waiting (unflagged) if it is retryable. | `test_ah03_*` (3) |
| AH-05 | P2 (pre-existing) | FIXED | `_placed_after_removal` does not count this proposal's own session that another change's undo put back and that this undo takes off first (ledger identity: this proposal's confirmed apply-side scheduling of the workout). Genuine foreign sessions still refuse; when every named change is undone the text says so instead of "undo that change first". | `test_ah05_p05_*`, `test_ah05_p06_*`, `test_ah05_p07_*` (control), `test_ah05_a_foreign_put_back_still_refuses_*` |
| AH-06 | P3 | DOCUMENTED | WRITER_CONTRACTS, "Known limitations": RV4-09, reads waiting behind a running apply, and the AH-01 refusal that waits for reconciliation. | - |

### Existing expectations changed

Each line is marked in the code with `R1-01A R4-AH-nn`.

- `tests/test_week_changes.py::test_a_change_moved_on_again_is_not_undone_into_a_double`
  (R4-AH-01): "later change moved it on" was a warning after the undo's
  take-off loop; it is now the error of a whole refusal. The test also
  asserts the change stays `applied`. The calendar assertion is unchanged.
- `tests/test_r4_ag_final_audit.py::_refused_undo` (used by the AG-01
  tests) and `tests/test_r4_ag_sigkill.py::_undo_refused` (g1, g2)
  (R4-AH-01): the same text moved from `warnings` to `error`; the
  calendar, restore and status assertions are unchanged.
- `tests/test_r4_ag_final_audit.py::test_ag03_a_refused_connection_scheduling_is_retried_but_stays_unconfirmed`
  renamed `test_ag03_ah04_a_refused_connection_scheduling_is_never_sent_again`
  (R4-AH-04): it pinned the retry after a hint; it now pins the safe
  behaviour (no second scheduling, unclear text, not pending, both undos as
  before).
- `tests/test_tools.py::test_a_refused_scheduling_call_is_still_retried`
  renamed `test_a_refused_scheduling_call_is_not_sent_again_on_a_status_hint`
  (R4-AH-04): a 400 is a hint, not proof; one call, never a second.
- `tests/test_tools.py::test_uploaded_but_never_scheduled_is_not_done_and_is_finished_by_a_resume`
  renamed `test_uploaded_with_an_unclear_scheduling_is_not_done_and_is_not_sent_again`
  (R4-AH-04): after a `ConnectionError` it is not done, not pending,
  "unclear", and a resume sends no second scheduling (no second upload, as
  before).
- `tests/test_tools.py::test_the_summary_drops_the_claim_whose_step_failed[schedule refused]`
  (R4-AH-04): the reported fragment is "is unclear" (was "NOT
  scheduled"); the affirmative claim must still be gone.
- `tests/test_tools.py::test_a_resume_gives_every_uploaded_session_its_day`
  and `test_every_claimed_step_of_an_apply_happens_exactly_once[scheduling]`
  (R4-AH-04): their SETUP now leaves the sessions uploaded with NO
  scheduling sent (the read-back before the day fails), the state a resume
  may finish; a refused connection is no longer that state. Their
  assertions (every session gets its day; exactly one scheduling call in
  the race) are unchanged.
- `tests/test_writer_response_matrix.py::test_schedule_response_classes[exception-before-send]`
  (R4-AH-04): the claim is kept (`unknown`), never released; a second apply
  sends nothing (was: released and retried).
- `tests/test_r4_review_probes.py::_RefuseSchedule`
  (`test_an_own_removal_the_ledger_contradicts_holds_its_replacement`,
  `test_a_holder_that_becomes_undoable_puts_the_session_back_in_reach`)
  (R4-AH-04): the "placed nothing, pending" premise is now made by a failed
  read-back before the scheduling (no request sent); a refused connection
  no longer gives that state. Assertions unchanged.
- `tests/test_r4_af_final_audit.py::test_af02_a_withheld_entry_that_was_refused_before_still_holds_its_day`
  (R4-AH-03): W2 is listed first so that it is the entry attempted and
  refused; listed second it is no longer sent at all after W1's refusal in
  the same apply. Assertions unchanged (index of W2 adjusted).
- No test or assertion was deleted, skipped, xfailed or weakened.
  `tests/reproduce_dependencies.py` and `tests/reproduce_replay_race.py` are
  byte-identical.

### Earlier auditors' probes that still fail, by decision

- `audit-9cff22b/probes::test_af04_refused_connection_does_not_hold_another_undo_after_it_was_resolved`
  and `audit-fable/probes::test_af04_proven_noop_foreign_schedule_holds_undo_forever`
  asked the app to trust the hint; AH-04 decides the opposite (fail closed).
- `audit-883b215/probes::test_p04_*` asserts `_created_nothing(exc) is
  False`; directive 11 keeps `_created_nothing` unchanged. The repo test
  pins the observation (`_created_nothing` says True) and requires that the
  scheduling path does not act on it.

### Not changed

- Option A, legitimate same-day doubles, F-4 for genuine foreign sessions,
  RV4-05, the eight earlier corrections, AF-01..AF-07, AG-01/02/04, M-3,
  F-A01, F-A01b, the reconciliation tool and `_created_nothing`.

### Mutation (builder, scratch copy of the AH candidate, `PYTHONPATH=<copy>/src`)

Subset: the AF set plus `test_r4_af_*`, `test_r4_ag_*`, `test_r4_ah_*`,
`tests/test_tools.py`, `test_week_changes.py` and
`test_writer_response_matrix.py`, `-x`, offline (`unshare -rn` with the
loopback interface up, which the real-stack test needs); 801 tests on the
unmutated control. Builder mutants (`mutants_ah.py`, 21 plus BASE, a
mutant may edit several places). A first run without the loopback
interface failed BASE on the real-stack test; the six results it decided
were run again with loopback up (below). The other 15 were killed by other
tests and stand.

- Killed (15): AH1-timing (the moved-on decision moved after the take-off
  loop, the 883b215 order: killed by `test_ag01_control_*`, and also by
  `test_ah01_p08_*` and `test_ah01_moved_on_refuses_the_whole_undo_before_any_take_off`,
  re-checked), AH1-ot, AH1-fco-hint, AH1-mo-hint, AH1-text, AH4-release,
  AH4-pre, AH4-pre-nothing (liveness), AH4-warn, AH2-unres, AH3-off,
  AH3-final, AH3-open (liveness), AH5-off, AH5-text.
- Survived, then killed by an assertion added after the run (1): AH4-summary
  (the old "will not be written twice" line), by the summary assertions in
  `test_ah04_a_proven_no_op_scheduling_is_still_retried` (re-checked on a
  scratch copy).
- Survived, judged equivalent by construction (5):
  - AH1-fco-own: an undo cancels only its own placed items; its own
    apply-side cancellations target its replaces entries, never those ids.
  - AH1-fco-super: after a later confirmed cancellation the entry is off;
    `owner_target`'s raw read refuses it as missing - nothing is sent either
    way (only the warning wording differs).
  - AH1-mark: the mark is written only after a confirmed foreign
    cancellation, which the ledger rule reads; `_untake` clears both.
  - AH2-defer: with the calendar unreadable, `owner_target`'s raw read
    refuses every cancellation, so no mate can be sent in that apply.
  - AH5-mine: an item holds a schedule id only after a confirmed placement
    of its workout, first by its own apply; the ledger condition is defence
    in depth.

## Final audit of e720a7e (2026-11-21): AI-01 .. AI-07

Internal independent audit of `e720a7e` (`AUDIT-e720a7e.md`): one P1, one
P2, five P3, gate FAIL. The auditor's probes are kept as tests that require
the safe behaviour (`tests/test_r4_ai_final_audit.py`; the real-SIGKILL
probes in `tests/test_r4_ai_sigkill.py`).

### Two durable writes that must agree, in separate transactions

Listed BEFORE the fix, for `plan.py`, `store.py` and `write_guard.py`. One
`Store._conn` block is one SQLite transaction; a proposal file and the
external anchor are separate durable writes. "Kill between" = the process
dies after the first write is durable and before the second. "Fail closed"
= every reader treats the state left as "may have happened" (no resend, no
put-back beside it, never `undone`), or recovers it from the ledger.

| # | Where | First write -> second write | A kill between leaves | Readers | Verdict |
|---|---|---|---|---|---|
| 1 | `write_guard.effect` | external anchor (highwater) -> `writer_state.highwater` + `writer_events` INSERT `unknown` (one transaction) | anchor ahead of the database | `_matched_anchor` | fail closed: recovery lock until an operator acts |
| 2 | `write_guard.effect` | event INSERT `unknown` -> provider call -> outcome UPDATE (`confirmed`, or the `failure` record) | an `unknown` event, with or without a request sent | every ledger reader (`_open_scheduling_of`, `cancellation_unresolved`, `_placed_after_removal`, `_removal_established` (d), `uncertain_effects`) | fail closed: open question, never resent (RV4-06/12) |
| 3 | `write_guard.controlled` | the effect(s) -> grant `used` | a grant still `ready` after its run | `controlled` | fail closed for the calendar: a re-run of the same approval re-validates revision and digest, and the claims and the ledger stop every second write |
| 4 | `write_guard.initialize` / `accept_policy` | anchor -> database row | anchor ahead of the database | `_matched_anchor` | fail closed (recovery lock) |
| 5 | `plan.apply` upload | ledger `upload` confirmed -> claim `done` | claim `sending` | reaper -> `unknown`; `upload_unknown` | fail closed: never uploaded again |
| 6 | `plan.apply` upload | claim `done` -> `record_workout` (record row) | **was:** a `done` claim with no record row | `_reconcile` fills the item's workout; the next apply's `_place` writes the row | fail closed (nothing on the calendar yet); **now one transaction** (`Store.record_claimed_workout`) |
| 7 | `plan.apply` upload | record -> proposal file (`_finish`) | file without the workout | `_reconcile` (claims -> item) | recovers |
| 8 | `plan._place` | ledger `schedule` confirmed -> claim `done` | claim `sending`, receipt confirmed (RV4-08) | `_uncertain_items`, `_open_schedule_claims`, undo P1-01 rule | fail closed |
| 9 | `plan._place` | claim `done` -> record `schedule_id` | **AI-01:** claim `done`, receipt confirmed, record and file without the calendar id | `_reconcile` copied the empty id; `_undo_scope` did not count it placed; `_uncertain_items` ignored a `done` claim; `_placed_after_removal` ignores own events | **NOT fail closed** (put back beside it, closed `undone`). FIXED: one transaction, plus the reader rule `_placed_unrecorded` |
| 10 | `plan._place` | ledger `schedule` unknown / failure -> claim `unknown` or released | claim `sending` | as #8; `_open_scheduling_of` (AH-04) | fail closed |
| 11 | `plan._place` | claim released/`unknown` -> `record_workout(schedule_id=None)` | claim settled, record unchanged (no id) | - | consistent: both say "not placed / unknown" |
| 12 | `plan._place` | record -> proposal file | file without `schedule_id` | `_reconcile` (record -> item) | recovers |
| 13 | `plan.apply` cancellation | ledger `unschedule` confirmed -> `set_workout_schedule(None)` -> `_mark_taken_off` (other file) -> own file | each prefix | `_replay_confirmed_cancellations` (R4-03); `_moved_on_by` reads the ledger, not the mark (AG-01) | recovers / fail closed |
| 14 | REPLACES claim | claim -> cancellations -> file -> release | claim `in_flight`/`sending` | `uncertain_claims` names the days | fail closed |
| 15 | `plan.undo` loop | ledger `unschedule` confirmed -> record `None` -> release scheduling claim -> file | record `None` with the claim `done` (AF-01) | `_orphaned_schedule_claim` + replay; `_placed_unrecorded` excludes it (confirmed undo cancellation) | recovers |
| 16 | `plan._restore_replaced` | restore claim `sending` -> ledger `schedule` -> `set_workout_schedule` -> `_untake` (other file) -> REPLACES/RESTORE claim release -> file | restore claim `sending` with the put-back done | `_put_back_unresolved`, `_held_by_unclear_restore`, `_removal_established` (d) | fail closed (AF-07, stuck: AI-04) |
| 17 | `plan._restore_replaced` failure | ledger `schedule` unknown -> claim released on a hint | **AI-05:** claim released, "nothing was written" while it may be back | `_removal_established` (d) still refuses a resend | safe for the calendar, wrong for the athlete; FIXED: only `Denied` releases |
| 18 | `plan._rewrite_items` | one proposal file -> the next | some files marked, others not | `_moved_on_by` (ledger), AG-01 | fail closed |
| 19 | `apply`, `_place`, `_restore_replaced` | `claim_proposal_item` -> `mark_proposal_item_sending` | claim `in_flight`, nothing sent | `reap_stale_claims` deletes it | recovers (nothing was sent: the request goes out only after both) |

### Dispositions

| Id | Severity | Disposition | Change | Tests |
|---|---|---|---|---|
| AI-01 | P1 | FIXED | `Store.record_claimed_workout`: the claim `done` and the app's record (with the calendar id for a scheduling) in ONE transaction, used by `_place` and the upload (rows 6 and 9). Reader rule `plan._placed_unrecorded` (computed in `_reconcile` as the transient item flag `placed_unrecorded`): a confirmed apply-side receipt with no later confirmed cancellation of it, or a `done` scheduling claim with no confirmed cancellation after this proposal's last scheduling, while no calendar id is on record. Such a session is an uncertain day (`_uncertain_items`), never pending, never resent (`_place` stops with its own text), and reported unclear by `describe_result`. | `test_ai01_claim_and_record_are_one_transaction`, `test_ai01_upload_claim_and_record_are_one_transaction`, `test_ai01_death_inside_the_placement_transaction_never_restores_beside[swap,change]`, `test_ai01_lost_record_after_a_confirmed_placement_never_restores_beside[swap,change]`, `test_ai01_addition_is_told_truthfully[inside-transaction,lost-record]`, `test_ai01_not_pending_not_sent_again_named_on_the_card[...]`, `test_ai01_control_neighbouring_crash_points[...]`, `test_ai01_reader_rule_counts_no_settled_session`, `test_ai01_a_done_claim_without_any_ledger_receipt_still_counts`; real SIGKILL + fresh process: `test_r4_ai_sigkill::test_ai01_sigkill_after_a_confirmed_scheduling_then_a_fresh_undo[swap,change,addition x inside,lost-record]` (6) |
| AI-05 | P2 | FIXED | `_restore_replaced`: only a `Denied` is "nothing was written"; any other failure sets `restored='unknown'`, keeps the restore claim `unknown`, never asks the athlete to put it back. A day whose only open question is a put-back is worded as the athlete's own session (`_uncertain_sources`, `_put_back_only_days`, `_BACK_WORDS`), never "take it off". | `test_ai05_put_back_hint_after_filing_is_unclear_never_redo_it_yourself`, `test_ai05_control_an_exact_decline_still_says_nothing_was_written`, `test_writer_response_matrix::test_restore_response_classes[exception-before-send]` |
| AI-06 | P3 | PINNED | No code change. | `test_ai06_unclear_member_not_re_read_holds_its_group_mate` (kills AH2-defer) |
| AI-07 | P3 | PINNED | No code change. | `test_r4_ag_final_audit::test_ag04_past_day_target_listed_last_withholds_its_group_mate` (kills W3-no-day-check) |
| AI-02 | P3 | FIXED | `_moved_on_by` also counts receipts another change's undo put back into this session; a mover whose own undo handed it back is named only when no other is left. The refusal decision is only stricter. | `test_ai02_moved_on_chain_names_the_live_mover[mark-kept,mark-lost]` |
| AI-03 | P3 | FIXED | `cards.js renderProposal`: "Unclear on Garmin · check <days>" (`pill-warn`) instead of the green pill while `uncertain_days` is non-empty. | `web-tests/cards.test.mjs` "no On Garmin pill while a day is uncertain (AI-03)" |
| AI-04 | P3 | DOCUMENTED | WRITER_CONTRACTS "Final audit of e720a7e", AI-04: each stuck state and what it blocks. No in-app reconciliation (scope). | - |
| AH1-fco-super, AH1-mark | (builder "equivalent", contradicted) | PINNED | No code change; the stricter (original) behaviour is pinned. | `test_ah1_fco_super_a_later_confirmation_settles_a_reused_calendar_id`, `test_ah1_mark_refuses_after_a_crash_in_the_movers_untake` |

### Existing expectations changed

Each line is marked in the code with `R1-01A R4-AI-nn`.

- `tests/test_writer_response_matrix.py::test_restore_response_classes[exception-before-send]`
  (R4-AI-05): a refused connection is a hint, not proof. Was "proven"
  (claim released, "nothing was written"); now "kept": `restored='unknown'`,
  restore claim `unknown`, no "nothing was written" and no "yourself" in
  the text, and a second undo sends no put-back. Stricter.
- `tests/test_writer_response_matrix.py::test_upload_crash_after_the_receipt_before_the_save`,
  `::test_schedule_crash_after_the_receipt_before_the_save`,
  `tests/test_r4_review_probes.py::test_pr6_receipt_then_crash_never_duplicates_and_is_never_undone`
  and `tests/test_r4_process_safety.py::apply_b_die('receipt')` (used by
  `test_hardkill_of_a_foreign_placement_holds_the_undo_in_a_fresh_process[receipt]`)
  (R4-AI-01): the injected crash replaced `Store.record_proposal_item`,
  which the claim/record write no longer calls; it now replaces
  `Store.record_claimed_workout`, the same point (after the confirmed
  receipt, before the claim and the record). Assertions unchanged.
- No test or assertion was deleted, skipped, xfailed or weakened.
  `tests/reproduce_dependencies.py` and `tests/reproduce_replay_race.py` are
  byte-identical.

### Not changed

- Option A, same-day doubles, the conservative undo guard, the earlier
  corrections, AF-01..AF-07, AG-01..AG-04, AH-01..AH-06, M-3, F-A01,
  F-A01b, the reconciliation tool and `_created_nothing`. The undo loop's
  record-then-claim write (row 15) stays two transactions: it is recovered
  by the AF-01 replay and excluded by `_placed_unrecorded`.

### Mutation (builder, scratch copy of the AI candidate, `PYTHONPATH=<copy>/src`)

Subset: the AH subset plus `test_r4_ai_final_audit.py`,
`test_r4_ai_sigkill.py`, `test_receipt_and_content.py` and
`test_undo_integrity.py`, `-x`, offline with the loopback interface up;
948 tests on the unmutated control (BASE survived, as it must). Builder
mutants (`mutants_ai.py`, 20 plus BASE, several places per mutant allowed).

- Killed in the first run (18): AI1-split-store (THE WRITE-ORDER MUTANT: the
  claim committed `done` in its own transaction, then the record - killed by
  `test_ai01_claim_and_record_are_one_transaction`, and on a separate run of
  `test_r4_ai_sigkill.py` by the three `-inside` SIGKILL cases),
  AI1-split-place, AI1-split-upload, AI1-reader-off (also kills all six
  SIGKILL cases, separate run), AI1-reader-receipt-off,
  AI1-reader-cancel-ignored (liveness), AI1-uncertain-ignores, AI1-pending,
  AI1-place-guard, AI1-reconcile-off, AI5-hint, AI5-back-words, AI5-text,
  AI2-mine-off, AH2-defer (AI-06), W3-no-day-check (AI-07), AH1-fco-super,
  AH1-mark.
- Survived, then killed by a test added after the run (2): AI2-handed-back
  (an undone mover named as well), by the `q["id"] not in err` assertion in
  `test_ai02_moved_on_chain_names_the_live_mover`; AI1-reader-claim-off (the
  `done` claim half of the reader rule ignored), by
  `test_ai01_a_done_claim_without_any_ledger_receipt_still_counts`. Both
  re-run on the scratch copy: KILLED.
- AI-03 (JavaScript, separate copy of `cards.js` and `web-tests/`): the
  "unclear" pill branch disabled - killed by the AI-03 web test (158 pass,
  1 fail).
- No mutant survives.

## Final audit of 3a55300 (2026-11-21): AJ-01 .. AJ-08, with the Codex diagnostic T1 .. T5

Internal independent audit of `3a55300` (`AUDIT-3a55300.md`): one P1, two
P2, five P3, gate FAIL. Folded into the same round: the Owner's external
Codex diagnostic of `3a55300` (T1 .. T5; T1 raised to P1; T4 approved by the
Owner on 2026-11-21, Option A). Scope kept as directed: no new table, no
new column, no new persisted state, no second state authority, no
reconciliation subsystem. The auditor's and Codex's scenarios are kept as
tests that require the safe behaviour (`tests/test_r4_aj_final_audit.py`;
fresh-process SIGKILL / `os._exit` tests in `tests/test_r4_aj_sigkill.py`;
AJ-01 reachability in `tests/test_r4_aj01_unresolved.py`; T4 in
`tests/test_r4_t4_upload_hint.py`; the card in `web-tests/cards.test.mjs`).

**AJ-01 / T3 is UNRESOLVED.** It is NOT fixed. Owner decision 2026-11-21:
Option A - left open, disclosed and bounded (Option B, a durable row, and
Option C, changing the reproduction, not authorized). See "AJ-01 / T3:
UNRESOLVED" below for the evidence the decision requires.

### T <-> AJ map

| Codex | AJ | Severity | Disposition |
|---|---|---|---|
| T1 | AJ-02 | P1 (raised from P3) | FIXED |
| T2 | AJ-06 | P1 | FIXED |
| T3 | AJ-01 | P2 | **UNRESOLVED** (Owner: Option A, open, disclosed, bounded) |
| T4 | - | (Owner decision) | FIXED, Option A |
| T5 | AJ-03 | P2 | FIXED (per-effect facts, one derived classification) |
| - | AJ-04, AJ-05, AJ-07, AJ-08 | P3 | FIXED / documented (below) |

### Two durable writes that must agree: the corrected table

The AI table (above, rows 1-19) stands, with these corrections and
additions. Re-checked for `plan.py`, `store.py`, `write_guard.py`, `cli.py`,
`profile.py` and the web routes; every file write goes through
`paths.write_authority_json` (temp file + `os.replace`, one atomic write
per file) except the writer anchor (`write_guard`, also `os.replace`).
Method per operation: (A) at the first possibly irreversible effect, were
all known prerequisites satisfied; (B) after an interruption, what does the
next decision permit.

| # | Where | First write -> second write | A kill between leaves | Readers | Verdict |
|---|---|---|---|---|---|
| 3 (corrected, T1) | `write_guard.controlled` | the effect(s) -> grant `used` (in `finally`) | **was:** a grant still `ready` after a dead run; the SAME approval ran again in a new process and scheduled (Codex: `os._exit(78)` after a confirmed upload) | `controlled` | single use NOT kept. **FIXED:** the grant leaves `ready` (existing `state` column -> `used`) in the SAME transaction, under the writer lock, that validates it (owner, action, proposal, revision, epoch, digest) - before the permit is handed out and before the first effect. The run completes its own authorized sequence under its permit; after a restart the old grant continues nothing; a new grant goes only as far as the claims and the ledger allow |
| 9c (new, T3) | `plan.undo` -> `_finish` | the undo's confirmed effects (ledger) -> ONE file save with outcome and `undone_at`/`status` | **AJ-01/T3, UNRESOLVED:** a complete undo killed at that save reads `applied`, `pending_of` 1; an addition is put back by a fresh owner apply (the R4-03 re-apply `reproduce_replay_race` requires); a change's replacement is held | every reader of the file | **NOT terminal, UNRESOLVED (Owner: Option A).** Changed this round: one save instead of two (a kill can no longer land between the outcome and `undone_at`). Not changed: the completion is not derived from the ledger - without new persisted state it cannot be told apart from the crashed-undo state the reproduction requires to stay re-appliable. Bounded: unreachable with the pinned adapter (no conditional cancellation); a write after it needs a fresh owner grant; no duplicate, no false terminal (evidence below) |
| 20 (new) | `plan.propose_change` | `_file` (proposal) -> second write adding `filed_by` | a coach's change filed as the athlete's own | `changes_on_calendar`, the strip | wrong label, no calendar effect. FIXED: one write |
| 21 (new) | `plan._file` | `write_guard.seal` (SQLite) -> proposal file | a seal row with no proposal | none | harmless |
| 22 (new, T4) | `plan.apply` upload | ledger `upload` unknown -> claim released on a class-name hint | **was:** claim released after `SSLError` when Garmin had created the workout; the next apply uploaded a second one | the next apply | **FIXED:** only a `Denied` releases; any other failure keeps the claim `unknown`, `upload_unknown`, never uploaded again |
| 23 (T5) | `plan._place` | claim `sending` + ledger `schedule` `unknown` -> (killed) | **was:** `pending_of` 1, "NOT scheduled", the card's "Put the remaining 1 on watch", `doctor` "schedule them" -> a second entry | every surface | **FIXED:** `item_effects` / `_derive_item_evidence` read the claims and the ledger on every reconciled read; `item_state` = unknown remote outcome on every surface; nothing offered, nothing resent |
| T14 (audit, not a crash; T2) | `plan.undo` | decision -> take-off loop -> "put back only whole" | a confirmed replacement taken off, the replaced session not put back, no later undo can (AJ-06) | a second undo | **NOT fail closed.** FIXED: every per-session decision before the first write; refusal of the whole undo, nothing changed - also when nothing would be put back |
| 24 (checked) | `profile.write` | profile file -> `chmod` | the right content | - | consistent |
| 25 (checked) | web `apply_proposal` / `undo_proposal`, CLI `apply` / `undo` / `doctor` | - | - | - | write nothing themselves; every write is inside `plan` / `write_guard`. The web job and card files are not writer state |

Remaining window (T2, by design): an undo whose per-call revalidation fails
AFTER some take-offs (a cancellation refused or lost at the call) is a
partial undo: what came off is off, the rest stays `applied`, the day is
named, and a later undo can complete it (P1-03).

### AJ-01 / T3: UNRESOLVED - the evidence for Option A

The Owner chose Option A on the condition that each point below is shown by
running code. Each is a test in the gate; none is certified here - the
final audit checks them independently.

1. **Unreachable with the pinned adapter and the approved Stage 1 paths.**
   AJ-01 needs an undo whose cancellation Garmin CONFIRMED (an addition),
   or a confirmed cancellation plus a confirmed put-back (a change). The
   pinned `garminconnect` has neither `conditional_unschedule_workout` nor
   `conditional_schedule_workout`, and `garmin.unschedule` /
   `garmin.restore_schedule` - the only two sites that write either - refuse
   such a client before the write guard records anything.
   `test_r4_aj01_unresolved::test_aj01_unresolved_pinned_adapter_an_undo_never_confirms_a_cancellation[addition,change_filed_now,change_applied_earlier]`
   runs the undo against the pinned adapter: addition refused before any
   remote call; a change refused when filed (`ValueError`, "no safe way to
   take a calendar entry off"); a change applied earlier under a capable
   adapter and undone with the pinned one: refused before any remote call.
   No cancellation, no put-back, no new `unschedule` event, never `undone`.
   `::test_aj01_unresolved_the_write_sites_refuse_a_pinned_client_before_any_record`:
   both write sites, the real class, no calendar read, ledger unchanged.
2. **The window cannot lead to an unsafe duplicate, a false terminal
   completion or an unauthorized replay.** Reached only through a capable
   test double: `test_r4_aj_sigkill::test_aj01_unresolved_window_no_false_terminal_no_replay_no_duplicate[addition,change]`
   (real SIGKILL at the terminal save, fresh process): not `undone`, no
   `undone_at`; the dead undo's grant is `used` - reused as an undo and as
   an apply it writes nothing, and an apply with no grant writes nothing;
   only a FRESH owner grant writes again (T1). Addition: the fresh apply
   puts the session back exactly once (one scheduling, no upload) - the
   limitation; a fresh undo takes that one off and closes. Change: the fresh
   apply and a fresh undo write nothing (replacement held, the old session
   alone on its day). In-process, both kinds:
   `test_r4_aj_final_audit::test_aj01_unresolved_a_complete_undo_killed_at_its_save_is_not_terminal[addition,change]`.
   Killed AFTER the save: terminal -
   `test_r4_aj_sigkill::test_t3_complete_undo_interrupted_after_its_terminal_save_stays_terminal[addition,change x exception,sigkill]`.
3. **Called UNRESOLVED** here, in `docs/WRITER_CONTRACTS.md` (AJ-01) and in
   the `tests/TITAN_TEST_INVENTORY.txt` header.
4. **Guard.** `test_r4_aj01_unresolved::test_aj01_unresolved_guard_the_pinned_adapter_has_no_capability_that_reaches_it`
   loads the production `adapter_class` (not the suite's patched one) and
   fails, with "reopen AJ-01 ... BEFORE relying on this capability", the
   moment the pinned class, or an instance of it, gains a conditional
   cancellation or a conditional scheduling, or `can_cancel_safely` /
   `can_restore_safely` turn true. `::test_aj01_unresolved_guard_fires_when_the_adapter_gains_a_cancellation`
   proves the guard fires.
5. **Surfaces.** No test name calls it fixed (`test_aj01_unresolved_*`).
   At `a4f8ef7` the surfaces described the window as a partly applied
   proposal ("Still NOT on Garmin: 1 session(s) - apply this proposal
   again", `doctor` "applied only in part -> apply them again"). Corrected
   by the Owner-approved R4-T3-notice (below): the card, the API and
   `doctor` name the unfinished undo and the session it took off, and none
   advises applying or undoing again. With the pinned adapter the window is
   never entered (1, 4), so nothing changes there.

### R4-T3-notice: the unfinished undo is named (Owner-approved, 2026-11-22)

AJ-01 stays UNRESOLVED. `plan.interrupted_undo` derives, on every
reconciled read and from existing evidence only, the sessions an undo of
this proposal took off while it stays `applied`: the last confirmed
calendar event of the session's workout in the ledger is that undo's
confirmed `unschedule`, and the session is not placed now. It is transient
(`_finish` never saves it, like `effects`); no row, column, flag or file
field; `apply`, `undo`, the guard and every write path are unchanged
(`pending_of` too - an apply would still put the session back). The
surfaces: `describe_result` and `doctor` say "An undo of this change did not
finish: it took <day> "<name>" off Garmin ... (R1-01A AJ-01, an open
finding) ... not offered again. Check Garmin Connect"; `doctor` adds that
nothing in the app repairs it and points to the Owner's decision and the
reconciliation path; the API view carries `interrupted_undo`,
`interrupted_undo_text` and `offered_pending` (`pending_of` without those
sessions); the card shows the line and a "Undo did not finish · open
finding" pill, no apply and no undo button. `doctor` no longer counts such a
proposal as "applied only in part" and does not list its workout as
"schedule it in Garmin Connect". It also names a partial undo (an undo that
ended part way), which the same evidence cannot tell apart. Tests:
`test_r4_aj_sigkill::test_aj01_unresolved_window_no_false_terminal_no_replay_no_duplicate[addition,change]`
(all three surfaces, no retry advice),
`test_r4_aj_final_audit::test_aj01_unresolved_the_interrupted_undo_notice_writes_nothing[addition,change]`
(every table and proposal file byte-identical across `plan.read`, the view,
`describe_result` and `doctor`; the file never carries it),
`::test_aj01_unresolved_no_notice_after_a_complete_undo_or_a_re_apply`, the
pinned-adapter test (no notice), web `renderProposal: an unfinished undo is
named and nothing is offered (R4-T3-notice, AJ-01)`. Changed expectation
(marked `R1-01A R4-T3-notice`): the window test's surface assertions (was:
"Still NOT on Garmin: 1 session(s)", "applied only in part"). Mutants, one
per surface and the derivation, all killed: see the mutation list.

### T1: the crash boundaries

| Boundary | Test | Result |
|---|---|---|
| (A) killed after the grant is consumed, before the first provider call | `test_r4_aj_sigkill::test_t1_a_killed_after_the_grant_is_consumed_before_any_provider_call[claimed,sending x sigkill,exit78]` | the same grant: zero effects (`used`). A fresh grant at once: zero effects (the dead claim holds the session). After `CLAIM_STALE_MINUTES`: `claimed` (no request could have left) - one upload, one scheduling; `sending` (the request may have left) - the claim turns `unknown`, zero effects, never a duplicate |
| (B) killed after a confirmed upload (SIGKILL / `os._exit(78)`) | `test_t1_a_dead_apply_leaves_no_reusable_grant_and_a_fresh_grant_continues[sigkill,exit78]`, `test_aj02_k2_sigkill_inside_apply_leaves_no_reusable_approval` | the same grant: zero additional effects; a fresh grant schedules the uploaded workout, no second upload. Late-consume mutant (`T1-late-consume`): killed by (B) |
| (C) control with open unknowns | `test_t1_c_a_fresh_grant_with_an_open_unknown_continues_only_safely` | three sessions: 1 complete, 2 scheduling filed and killed (unknown), 3 not started. The dead grant: zero. A fresh grant: session 3 uploaded and scheduled once; session 1 untouched; session 2's scheduling never re-sent, its claim stays `sending`, its ledger event `unknown` |

### Policy upgrade on a historical database

`test_r4_aj_final_audit::test_policy_upgrade_on_a_historical_db_is_refused_while_an_effect_is_unresolved[unknown_scheduling,clean]`:
a database written under the previous policy digest, then this commit's
code. With an unresolved effect (a scheduling whose answer was lost)
`accept_policy` is **refused** - "external outcome uncertain; reconciliation
required before upgrade": policy, sequence and outstanding grants
untouched, the writer stays disabled ("accepted policy changed"). The gate
is not bypassed. Clean control: accepted, sequence + 1, every outstanding
grant `invalidated_by_policy`. Consequence for an existing installation:
one with an unresolved effect cannot accept this commit's policy until
the effect is reconciled (the reconciliation tool, unchanged).

### Dispositions

| Id | Severity | Disposition | Change | Tests |
|---|---|---|---|---|
| T1 / AJ-02 | P1 | FIXED | `write_guard.controlled`: `UPDATE writer_grants SET state='used' WHERE token=? AND state='ready'` inside the validating transaction, under `lock_for`, before `_permit` is set. The `finally` update stays (idempotent). | `test_aj02_the_grant_is_used_before_the_run_starts`; fresh process: the T1 table above |
| T2 / AJ-06 | P1 | FIXED | `plan.undo`: every per-session decision (`_left_alone`: past day, not ours, the calendar id holds another workout, moved day, an open cancellation of it, an unresolved earlier cancellation) is made for every session BEFORE the first cancellation; the loop acts on it and never decides again. Any session that cannot be taken off (uncertain, left alone) or an unsettled earlier put-back refuses the WHOLE undo, nothing written - also when nothing would be put back (Owner directive 17:22Z: zero preventable cancellations). Already before the first write, unchanged: `can_cancel_safely`, `restore_refusal` (native decision, check-in), `_placed_after_removal`, moved-on (`_moved_on_by`), `_restore_content_refusal` (content and the conditional scheduling). After the preflight only the per-call write-guard revalidation remains; its failures are reported as partial outcomes. Consequence: an undo with an unknown session (upload or scheduling) is refused until that outcome is settled. | `test_aj06_p08_an_uncertain_session_refuses_the_whole_undo_before_any_write[filed,not-filed]`, `test_aj06_a_lost_record_in_a_two_session_change_refuses_whole`, `test_aj06_a_session_moved_in_connect_refuses_the_whole_undo`, `test_aj06_an_unsettled_earlier_put_back_refuses_the_whole_undo`, `test_aj06_control_a_complete_two_session_undo_still_works`, `test_t2_three_replacements_one_unknown_scheduling_refuses_whole[first,last x filed,not-filed]`, `test_t2_cross_day_move_one_moved_in_connect_refuses_whole`, `test_t2_cross_day_move_confirmed_control_completes`, `test_t2_a_failure_after_the_first_effect_is_partial_then_a_second_undo_completes`, `test_t2_every_left_alone_decision_is_made_before_the_first_write` |
| T3 / AJ-01 | P2 | **UNRESOLVED** (Owner: Option A) | Row 9c and the evidence above. Changed: one file save carries outcome and `undone_at`; `propose_change` writes `filed_by` in its one save. Not changed: completion is not derived from the ledger (an earlier draft of this round did; it broke `reproduce_replay_race` and 21 other tests and was reverted; a SQLite "undone" row was removed under the no-new-state directive). | `test_aj01_unresolved_a_complete_undo_killed_at_its_save_is_not_terminal[addition,change]`, `test_aj01_the_undone_state_is_written_once`, `test_aj01_an_incomplete_undo_never_reads_terminal`, `test_aj01_a_change_filed_by_the_coach_is_written_once`, `test_r4_aj01_unresolved` (6), `test_r4_aj_sigkill::test_aj01_unresolved_window_no_false_terminal_no_replay_no_duplicate[addition,change]`, `::test_t3_complete_undo_interrupted_after_its_terminal_save_stays_terminal[addition,change x exception,sigkill]` |
| T4 | Owner | FIXED (Option A) | `plan.apply` upload call site: only a `write_guard.Denied` (raised by the guard before any request) releases the claim and says "apply again"; any other failure keeps the claim `unknown`, sets `upload_unknown` (classification: unknown remote outcome), never uploads again, and says "it is unclear whether Garmin created it; it is not uploaded again". `_created_nothing` unchanged. | `test_r4_t4_upload_hint::test_t4_codex_created_then_ssl_error_stays_unknown_everywhere`, `::test_t4_real_tls_error_after_the_upload_post_is_never_uploaded_again` (real requests/urllib3 loopback TLS), `::test_t4_control_a_denied_upload_releases_and_a_retry_uploads_once`; `test_writer_response_matrix::test_upload_response_classes[exception-before-send,denied-before-send]`; `test_week_changes::test_a_move_whose_upload_answer_is_unknown_is_not_put_back_on_a_guess`; web `renderProposal: an unknown outcome is never offered or counted (T5/T4)` |
| T5 / AJ-03 | P2 | FIXED | Per-EFFECT facts, `plan.item_effects` (pure: claims, ordered ledger, record): `upload` confirmed/unknown/none, `schedule` confirmed/unknown/superseded/none, `association` complete/lost/none, `cancelled_by` (proposals whose confirmed cancellation came after the last confirmed scheduling), `dependent` permitted/blocked/unresolved. `_derive_item_evidence` only ADDS the unknown flags from them (fail closed) and carries them as the transient `effects` (never saved). The projection `plan.item_state` (confirmed placed / confirmed refused / unknown remote outcome / safe to continue / terminally complete) feeds `pending_of`, `describe_result`, the API (`pending`, new `unknown`, `placed`, `item_states`, `effects`; `ok` also false while anything is unknown or a day uncertain), the card (no apply offer for an unknown session, "N of M on Garmin" from `placed`, a "no settled answer" line) and `doctor` (`may_be_on_calendar`; an unanswered calendar step is never "an upload ... propose it again"). Option A same-day additions unchanged. | `test_t5_an_upload_killed_in_flight_is_unknown_from_its_claim`, `test_t5_one_item_a_confirmed_upload_and_an_unknown_scheduling` (purity: ledger, claims and file byte-identical; a removed file flag changes nothing), `test_t5_a_placement_superseded_by_another_changes_confirmed_cancellation`, `test_t5_a_killed_scheduling_is_unknown_on_every_surface` (SIGKILL, fresh process), `test_aj03_p06_doctor_never_tells_to_schedule_a_session_that_may_be_on_the_calendar[placed_unrecorded,schedule_unknown]`, `test_aj03_the_ledger_decides_when_the_proposal_file_is_gone[placed_unrecorded,schedule_unknown]`, `test_aj03_control_an_undone_session_is_still_listed_as_without_a_day`; web: `renderProposal: an unknown outcome is never offered or counted (T5/T4)` |
| AJ-04 | P3 | FIXED | `_declined_put_back`: an undo-side scheduling the provider declined exactly (`_scheduled_nothing`) is not "may be back". The removal stays not established (RV4-05). An apply after it says what happened and writes nothing. | `test_aj04_p02_an_exactly_declined_put_back_is_not_called_unconfirmed`, `test_aj04_a_new_apply_after_the_decline_says_why_it_waits`, `test_r4_review_probes::test_a_declined_restore_keeps_the_replacement_off_on_a_new_apply` |
| AJ-05 | P3 | FIXED (text) + DOCUMENTED | Only a `Denied` is "still on the calendar"; an entry gone after this change's own unproven cancellation is "may have taken it off", never "remove it yourself" or "not taken off by this app". `write_guard`'s `nothing_sent` for `unschedule` still follows `_created_nothing` (WRITER_CONTRACTS AJ-05). | `test_aj05_p07_a_hint_failed_cancellation_is_never_called_still_there` |
| AJ-07 | P3 | FIXED | A `placed_unrecorded` day is said as CONFIRMED with the record lost, in every undo text. | `test_aj07_a_lost_record_is_never_called_unconfirmed_in_the_undo`, `test_r4_ai_final_audit::test_ai01_addition_is_told_truthfully` |
| AJ-08 | P3 | FIXED (test) | No code change. | `test_aj08_moved_on_with_an_empty_record_after_a_movers_lost_put_back` |

### Changed expectations (marked at the change)

Every changed test keeps the safety assertion it was written for.

| Test | Marker | Was | Now | Why |
|---|---|---|---|---|
| `test_tools::test_a_claim_is_given_back_when_the_upload_created_nothing` | `R1-01A R4-T4` | `ConnectionError` upload, claim handed back | the failure is a `Denied`; claim handed back, retry goes through (unchanged) | only a `Denied` proves nothing was created; a `ConnectionError` is now unknown (covered by `test_r4_t4_upload_hint`) |
| `test_tools::test_a_half_applied_week_is_finished_by_applying_it_again` | `R1-01A R4-T4` | `ConnectionError` hiccup | `Denied` hiccup; the missing day picked up, the others not re-uploaded (unchanged) | same |
| `test_tools::test_an_unschedule_that_happened_is_not_attempted_twice` | `R1-01A R4-T4` | `ConnectionError` first upload | `Denied`; the removal not attempted twice (unchanged) | same |
| `test_tools::test_a_week_that_stops_in_the_middle_is_not_reported_as_done` | `R1-01A R4-T4` | `ConnectionError` 2nd upload | `Denied`; 3 up, 1 pending, not "verified" (unchanged) | same |
| `test_tools::test_the_click_reports_a_half_written_week_as_half_written` | `R1-01A R4-T4` | `ConnectionError` | `Denied`; `ok` false, pending 1 (unchanged) | same |
| `test_tools::test_the_click_answers_502_when_nothing_reached_garmin[every upload refused]` | `R1-01A R4-T4` | `ConnectionError` | `Denied`; 502, retryable (unchanged) | same; an unknown upload is not "nothing reached Garmin" |
| `test_tools::test_a_partial_write_carries_no_error_field_over_http` | `R1-01A R4-T4` | `ConnectionError` | `Denied`; no `error` field (unchanged) | same |
| `test_writer_response_matrix::test_upload_response_classes[exception-before-send]` | `R1-01A R4-T4` | `released` | `unknown`, never uploaded again; new row `[denied-before-send]` keeps `released` | a refused connection is a class-name hint, not proof |
| `test_week_changes::test_a_move_whose_upload_fails_says_the_old_day_is_off_and_can_be_undone` | `R1-01A R4-T4` | `ConnectionRefusedError` | `Denied`; the old day is put back by the undo (unchanged); new variant with the refused connection pins the conservative refusal | same |
| `test_tools::test_undo_of_a_week_leaves_the_one_session_it_must_and_takes_off_the_rest[not ours,calendar id reused]` | `R1-01A R4-T2` | the other three taken off | refused whole, nothing taken off; the guarded session stays, its reason said (unchanged). `[unschedule refused]` (revalidation at the call) unchanged | AJ-06 whole preflight, also without a put-back |
| `test_undo_integrity::test_p1_01_lost_schedule_answer_is_named_and_its_claim_kept` | `R1-01A R4-T2` | undone 2, pending 2 | refused whole, undone 0, pending 0; the uncertain day named, claim and event kept unknown, never terminal (unchanged) | same |
| `test_undo_integrity::test_p1_01_undo_after_uncertain_upload_is_not_terminal` | `R1-01A R4-T2` | undone 1 | refused whole; not terminal, day named, "NOT complete", claim kept (unchanged) | same |
| `test_undo_integrity::test_review_c_web_undo_names_the_uncertain_day_and_is_not_complete` | `R1-01A R4-T2` | day 1 taken off | day 1 stays; `complete` false, the day named, "NOT complete" (unchanged) | same |
| `test_undo_integrity::test_review_j_the_card_and_strip_keep_an_incomplete_undo_in_view` | `R1-01A R4-T2` | first day off, pending 1 | refused whole, pending 0; the uncertain day in view and in the strip (unchanged) | same |
| `test_adversarial_review::test_j2_card_render_after_uncertain_undo` | `R1-01A R4-T2` | pending 3 | pending 0; never undone, the uncertain day named (unchanged) | same: the 3 others are no longer taken off, so the card has nothing to put back |
| `test_r4_aj_sigkill::test_aj01_unresolved_window_no_false_terminal_no_replay_no_duplicate[addition,change]` | `R1-01A R4-T3-notice` | describe "Still NOT on Garmin: 1 session(s)" (addition), doctor "applied only in part" | the notice on the view, describe and doctor; `offered_pending` 0; no "apply again" / "schedule them"; `pending_of` 1 and every grant/effect assertion unchanged | Owner-approved notice |
| `test_r4_ai_final_audit::test_ai01_addition_is_told_truthfully` | `R1-01A R4-AJ-07` | (as in the AJ-07 row) | | AJ-07 |
| `test_receipt_and_content::test_r2_02_...` | `R1-01A R4-AJ-04` | (as in the AJ-04 row) | | AJ-04 |

Not changed, though they failed during the round:
- `test_r4_ah_final_audit::test_ah01_an_undo_never_takes_its_own_session_off_while_another_cancellation_is_open`
  failed on its text only: the open foreign cancellation is now decided in
  the preflight, and its reason said "another change's cancellation of it
  has no confirmed outcome - it is not taken off" instead of the loop's
  "unclear whether it came off". The reason now begins "unclear whether it
  came off" (true: that cancellation's outcome is unknown); the test passes
  unchanged. The cancellation was never sent either way.
- `test_adversarial_review::test_c_web_undo_route_says_nothing_is_on_the_calendar_while_a_day_is_uncertain`,
  `test_undo_integrity::test_review_c_...` (first half): the whole refusal
  says "this undo is NOT complete" (it is not), so their text holds.
- `reproduce_replay_race` and the 21 other tests the reverted
  ledger-derived T3 broke: pass unchanged.

### Mutation (scratch copies of the tree; never in the repository)

Runner: each mutant applied to a copy of the tree, then `pytest -x` over
`test_r4_aj_final_audit`, `test_r4_aj_sigkill`, `test_r4_aj01_unresolved`,
`test_r4_t4_upload_hint`, `test_adversarial_review`, the AI/AH/AG/AF
round files, both reproductions, `test_cancellation_contract`,
`test_same_day_dependency`, `test_r3_*`, `test_final_review_probes`,
`test_tools`, `test_week_changes`, `test_writer_response_matrix`,
`test_receipt_and_content`, `test_undo_integrity` (1038 tests unmutated:
1038 passed). 27 mutants + BASE: all 27 KILLED.

- T1: `T1-late-consume` (the grant used only in `finally`) - killed; run
  alone against `test_r4_aj_sigkill` it fails all 8 T1 tests: (A) x4, (B)
  `test_t1_a_dead_apply_...[sigkill,exit78]` and
  `test_aj02_k2_...`, (C).
- T2: `T2-only-with-putback` (whole refusal only with a put-back),
  `T2-no-left-alone`, `T2-loop-ignores-preflight`, `AJ6-no-unsure`,
  `AJ6-restore-claim` - killed.
- T3 (what changed): `T3-second-save` (`undone_at` in a second save),
  `AJ1-filed-by-two-writes` - killed.
- T4: `T4-hint-release` (`_created_nothing` releases the upload claim
  again) - killed by `test_t4_codex_created_then_ssl_error_stays_unknown_everywhere`.
- T5: `T5-sched-unknown-off`, `T5-upload-unknown-off`, `T5-superseded-off`,
  `T5-cancelled-by-order`, `T5-derive-off`, `T5-effects-saved`,
  `T5-flag-trusted`, `T5-server-ok-ignores-unknown` - killed.
  `T5-upload-unknown-off` first SURVIVED; it is killed by the then-added
  `test_t5_an_upload_killed_in_flight_is_unknown_from_its_claim`.
- AJ-03/04/05/07/08: `AJ3-maybe-off`, `AJ3-confirmed-off`,
  `AJ3-steps-as-upload`, `AJ4-declined-counts`, `AJ4-no-error`,
  `AJ5-hint-still-there`, `AJ5-gone-text`, `AJ5-own-lost`,
  `AJ7-unrec-words`, `MO-putback-any` - killed.
- JavaScript (separate copy of `cards.js` and `web-tests/`): the card
  ignores `unknown` (`unknownN = 0`) - killed by "renderProposal: an
  unknown outcome is never offered or counted (T5/T4)" (159 pass, 1 fail).
- Removed with the reverted ledger-derived T3 (their code no longer
  exists): `AJ1-no-mark`, `AJ1-reconcile-mark-off`, `AJ1-pending-undone`,
  `AJ1-restored-fill-off`, `AJ1-second-write` (replaced by
  `T3-second-save`), `AJ6-after-loop` / `AJ6-no-left-alone` (replaced by
  the T2 mutants).
- R4-T3-notice (same runner, plus the JavaScript copy): `N-derive-off`
  (derivation returns nothing), `N-api-drops-notice`, `N-api-offers`
  (`offered_pending` = `pending_of`), `N-describe-drops-notice`,
  `N-describe-offers` (the "Still NOT on Garmin ... apply again" line back),
  `N-doctor-drops-notice`, `N-doctor-offers` ("applied only in part" counts
  it), `N-doctor-schedule-advice` (its workout listed as "schedule it in
  Garmin Connect"); card: the notice line and pill dropped, and the card
  offering `pending` - 8 Python + 2 JavaScript mutants, all KILLED.

## R4-FA: bounded correction of the final audit of daccbf7 (Owner-approved, 2026-11-27)

Findings: `final-audit-daccbf7/PHASE1.md`, `PHASE2.md`. In scope, exactly:
F1, F2, F3, F6 and F9. AJ-01 / T3 stays **UNRESOLVED** (Owner: Option A).
No new table, column, row kind, file field or persisted state; no change
to the semantics of `apply` or `undo` beyond the checks below; the
reproductions are byte-identical and pass.

| Id | Severity (audit) | Disposition | Change | Tests |
|---|---|---|---|---|
| F1 | P1, reachable | FIXED | What is offered comes from the per-item projection (`item_state`), never from `status`. `plan.offered_pending_of` is 0 while any session of the proposal is `ITEM_UNKNOWN` (`apply` unchanged; `pending_of` unchanged). The card (`cards.js`) offers an apply only while `offered_pending` > 0 and `unknown` is 0, for an `open` proposal too ("Unclear on Garmin" pill; a removal-only change stays offered while open; a view with no counts renders as before); with nothing offerable and nothing unknown it shows "Nothing left to put on Garmin"; the "only what is listed goes" note only beside a live apply. `doctor`: a proposal with an unknown session is listed as "unresolved - an outcome Garmin did not settle", not counted "waiting for a yes" nor "applied only in part"; `Store.unresolved_claims(sending=True)` lists a `sending` claim as an upload without an answer (the default, used by `recovery_status`, unchanged). The API view carries the same `offered_pending`; the apply answer was already never `ok` with an unknown. | `test_r4_fa::test_fa_f1_an_open_proposal_whose_upload_answer_was_lost_offers_no_apply` (ReadTimeout, the real `open` view, doctor, the API click uploads nothing), `::test_fa_f1_sigkill_inside_the_upload_offers_no_apply_and_doctor_names_it` (real SIGKILL, fresh process, `sending` claim), `::test_fa_f1_a_pending_session_is_not_offered_beside_an_unknown_one`, `::test_fa_f1_control_...`; web `renderProposal: an open proposal with an unknown upload offers no apply (R4-FA F1)` |
| F2 | P1, latent | FIXED | `plan._left_alone` (the whole-undo preflight) makes `write_guard.owner_target`'s local checks for every placed session before the first write: every upload claim of a session on that calendar entry names the workout ("proposal item identity conflicts with durable native claim"), and `write_guard.removable(sid, wid)` holds (ownership + Garmin's confirmed receipt for exactly that pair; "no durable schedule association receipt"). A failure is a known blocker: the whole undo is refused, zero cancellations. `owner_target` unchanged (still per call). | `test_r4_fa::test_fa_f2_a_locally_known_blocker_refuses_the_whole_undo[receipt_missing,claim_identity]`, `::test_fa_f2_control_without_a_blocker_both_sessions_come_off`; `safety/harness/test_p0::test_p03_mutable_proposal_ids_cannot_override_native_claim` unchanged (its "durable native claim" text now comes from the preflight) |
| F3 | P1 → P2 (Phase 2), latent | FIXED | `plan._reconcile` accepts a stored `undone_at` as terminal only while `_uncertain_days` is empty (no unknown upload, scheduling, cancellation or put-back of the proposal). Otherwise it reads the proposal as NOT terminal: status `applied`, `uncertain_days` kept; `item_state` gives such a closed record's placed and unknown sessions as such and every other session `ITEM_COMPLETE` (nothing offered, `pending_of` 0). Still closed to every write: `write_guard._validate` refuses on `undone_at` (unchanged) - no approval is issued, apply and undo write nothing. | `test_r4_fa::test_fa_f3_a_legacy_undone_record_with_an_unknown_scheduling_is_not_terminal`, `::test_fa_f3_control_a_legacy_undone_record_with_nothing_open_stays_terminal` |
| F6 | P1 → P2 (Phase 2), reachable | FIXED | `write_guard.initialize` runs the same uncertainty queries as `accept_policy` (one helper, `_external_uncertain`: a `sending`/`unknown`/`in_flight` claim, an `unknown` writer event) and refuses with the same `Denied('external outcome uncertain; reconciliation required before upgrade')`, before the anchor or the writer state is written. | `test_r4_fa::test_fa_f6_initialize_on_a_historical_db_is_refused_like_accept_policy[claim_sending,claim_unknown,claim_in_flight,event_unknown]`, `::test_fa_f6_control_initialize_on_a_clean_db_succeeds` |
| F9 | P2 | FIXED (tests) | One direct test per surviving auditor mutant. M22b: the check reads the object `garmin.login()` builds (network stubbed), as `plan.undo` decides on `type(client)`. | M03 `test_fa_f9_m03_an_apply_approval_never_runs_an_undo`; M05/M24 `test_fa_f9_m05_m24_an_open_cancellation_of_the_second_session_refuses_the_whole_undo[foreign_apply_hint,own_earlier]`; M16/M17 `test_fa_f9_m16_m17_accept_policy_refuses_on_one_open_outcome_alone[event_unknown,claim_in_flight,clean]`; M22b `test_fa_f9_m22b_the_client_login_builds_has_no_capability_that_reaches_aj01` (+ its control `..._the_check_fires_for_a_capable_client_from_login`) |

### Changed expectations (marked `R1-01A R4-FA` at the change)

| Test | Was | Now | Why |
|---|---|---|---|
| web `renderProposal: an unknown outcome is never offered or counted (T5/T4)` (the week: 1 placed, 1 unknown, 1 pending) | "Put the remaining 1 on watch" | no apply; "Unclear on Garmin" pill; "1 of 3 on Garmin" kept; new control without the unknown one still offers "Put the remaining 1 on watch" | F1: never an apply beside an unknown outcome |
| web `renderProposal: an unfinished undo is named and nothing is offered (R4-T3-notice, AJ-01)` (control fixture) | control view `offered_pending: 0` offered "Put the remaining 1" from `pending` | control view carries the server's `offered_pending: 1`; same assertion | F1: the card reads `offered_pending`, never `pending`; the old fixture was inconsistent with what the server sends |

No Python test expectation changed. Every safety assertion is kept.

### Residual (said, not changed - outside the five items)

- A closed but not terminal record (F3) is `applied` on the card with its
  "Unclear on Garmin" pill; the card's undo button follows the adapter's
  `can_undo` as for every applied proposal, and an undo of it is refused
  ("proposal was undone and is closed") with nothing written. Same family
  as F5 (`can_undo` vs. what the card offers).
- An `unknown` upload event whose failure is a `Denied` still names "a day
  of this proposal" in `uncertain_days` (unchanged). F1 is decided on the
  per-item projection, so such a session (`ITEM_CONTINUE`) stays offered.

### Backlog (NOT in scope of R4-FA; open)

| Id | Severity (audit) | What |
|---|---|---|
| F4 | P2, latent | T3 change window: `taken_off_list` / "Removed from the calendar" for a session the interrupted undo had already put back; the notice says nothing of the put-back. |
| F5 | P2, latent | The R4-T3-notice also covers a partial undo (a refused second cancellation): no apply, no undo on the card though a later undo completes it; the API says `can_undo: true`. |
| F7 | P2 | `tests/safety/harness` children (and the MCP `initialize` subprocess in `test_tools`) set no `PYTHONPATH`: they may import another checkout. |
| F8 | P3 | `test_r4_aj_sigkill` narrowed `"undone" not in describe` to `"undone and closed" not in describe` (the original still holds). |
| O1 | P3, reachable | After a crash a fresh apply warns "another apply of this proposal is already handling it" - false. |
| O2 | P3, latent | The AJ-01 re-apply window is documented as the terminal save only; any undo crash after a confirmed cancellation leaves the session re-appliable (R4-03 `reproduce_replay_race`). |
| O3 | info, latent | Remote move with a stale mirror: the second cancellation is refused after the first (documented T2 residual). |

### Mutation (scratch copies; never in the repository)

Each mutant applied to a copy of the tree, then `tests/test_r4_fa.py`
(24 tests; unmutated: 24 passed). All KILLED; the failing tests are the
direct ones:

- Auditor (F9): M03 by `test_fa_f9_m03_...`; M05 by
  `test_fa_f9_m05_m24_...[foreign_apply_hint]`; M24 by `[own_earlier]`;
  M16 (unknown events ignored, in the shared helper) by
  `test_fa_f9_m16_m17_...[event_unknown]` and `test_fa_f6_...[event_unknown]`;
  M17 (`in_flight` ignored) by `[claim_in_flight]` of both; M22b by
  `test_fa_f9_m22b_the_client_login_builds_...`.
- F6: the gate off in `initialize` (4 tests), off in `accept_policy` (2).
- F2: no identity check, no receipt check, claims not passed to the
  preflight.
- F3: `undone_at` always terminal; the status left `undone` (first
  SURVIVED - killed by the then-added
  `test_fa_f3_a_legacy_undone_record_with_only_an_unknown_upload_is_not_terminal`);
  `item_state` complete first; closed items read `ITEM_CONTINUE`.
- F1: `offered_pending_of` ignores unknown; doctor's unresolved list off;
  doctor counts it "waiting for a yes"; doctor without `sending`; the store
  ignores `sending`.
- Card (copy of `cards.js` + `web-tests`, unmutated 162 pass): the old
  `applied && unknown` branch; "Nothing left" off; `pending` instead of
  `offered_pending`; `offerable` ignores unknown (first SURVIVED - killed by
  the then-added "no proposal-net" assertion in the T5/T4 week case);
  removal-only change not offered; the safety note shown with no apply.

## R4-FA2: the last small fix on top of 65c1510 (Owner-approved, 2026-11-27)

Findings: `final-audit-daccbf7/RECHECK-65c1510.md` (N1, N2; N3 context
only). The final code change of Stage 1. AJ-01 / T3 stays **UNRESOLVED**.
No new persisted state; `apply`, `undo` and the guard unchanged; the
reproductions byte-identical.

| Id | Severity (recheck) | Disposition | Change | Tests |
|---|---|---|---|---|
| N1 | P1, latent (present in daccbf7) | FIXED | A replaced entry with an unknown outcome - its cancellation (`cancel_unresolved`, per entry) or its put-back (`put_back_unresolved`, the proposal) - counts as unknown in exactly the three places F1 covers: `plan.offered_pending_of` (0 beside one; new read-only count `plan.unsettled_replaces_of`), the card's `offerable` (from the view's new `unsettled_replaces`; the "Unclear on Garmin" pill instead of an apply, for an `open` proposal too) and `doctor`'s unresolved list (never "waiting for a yes"). The API view carries `unsettled_replaces` and the same `offered_pending`. `item_state` / `pending_of` unchanged (what an apply would do is unchanged; it sends nothing beside an open cancellation, as before). | `test_r4_fa::test_fa2_n1_a_lost_cancellation_is_never_offered_on_the_api_or_doctor[removal,move]` (real views, doctor on the app database, an API press writes nothing), `::test_fa2_n1_an_unclear_put_back_counts_as_unknown`; web `renderProposal: no apply beside a lost cancellation (R4-FA2 N1)` |
| N2 | P3, latent (F3 side path) | FIXED by N1 | A removal-only change stored `undone` by an earlier build with its cancellation open is not terminal (F3) and reads `open` (a removal-only change's status follows its entries); with N1 nothing is offered, no approval is issued, nothing is written. | `test_r4_fa::test_fa2_n2_a_closed_removal_only_change_with_an_open_cancellation_offers_nothing` |

Changed expectations: none (no Python or web test expectation changed;
marker `R1-01A R4-FA2` reserved).

Note on the recheck's doctor reading for N1: its probe ran `doctor` on the
app database while the proposal's ledger lived in the test fixture's
database, so the ledger facts were absent there. The R4-FA2 tests run
`doctor` on the database that holds the ledger.

### Backlog (open; NOT in scope of R4-FA2)

F4, F5, F7, F8, O1, O2, O3 (above, R4-FA), and from the recheck:

| Id | Severity | What |
|---|---|---|
| N3 | P3, latent | An `unknown` upload event with no failure record (a `Denied` raised inside the provider call - no real path produces it) never settles: `_external_uncertain` stays true, the card keeps "a day of this proposal may still hold a session", an undo of it never closes. |
| N1 (rest) | P3 | `item_state` of a session held by an open cancellation still reads "safe to continue" (the recheck's fourth suggestion; outside the three places). |
| F1 note | P3, reachable | After a lost first upload with a pending second session, doctor says "nothing of it is sent again" while a fresh apply does upload the never-attempted second session once (correct; the wording is too broad). |

### Mutation (scratch copies; never in the repository)

Each mutant on a copy of the tree, then `tests/test_r4_fa.py` (28 tests;
unmutated 28 passed) or the web tests (unmutated 163 pass). All 8 KILLED by
the new direct tests:

- `offered_pending_of` ignores the replaced entries - killed by
  `test_fa2_n1_..._api_or_doctor[move]`; the cancellation count dropped -
  `[removal]`, `[move]` and `test_fa2_n2_...`; the put-back count dropped -
  `test_fa2_n1_an_unclear_put_back_counts_as_unknown`; doctor ignores the
  replaced entries - `[removal]`, `[move]`; the view's field zero -
  `[removal]`, `[move]`, `test_fa2_n2_...`.
- Card: `offerable` without the count, the Unclear branch without it, the
  count read as 0 - each killed by "renderProposal: no apply beside a lost
  cancellation (R4-FA2 N1)".
