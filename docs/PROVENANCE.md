# Source provenance — R1-01A

## Upstream foundation

| Field | Value |
|---|---|
| Repository | https://github.com/edxleon/runspector |
| Commit | `4692dbd6235639d9971703f51f585fe2d0f22aad` |
| Tree | `d3f2d0ae507a15b0a292328564952120e1439b1e` |
| Licence | MIT, copied unchanged to `third_party/runspector/LICENSE` |
| How acquired | `git fetch --depth 1` of the exact commit from GitHub; commit and tree ids checked against the TITAN foundation ADR |

### Imported unchanged (commit `Import the runspector foundation subset…`)

`src/`, `tests/`, `web-tests/`, `scripts/` (upstream scripts), `pyproject.toml`, `uv.lock`,
`biome.jsonc`, `.python-version`. Each directory was compared byte-for-byte with the
pinned checkout after copying.

### Not imported

| Path | Reason |
|---|---|
| `.github/` | Upstream workflows hold upstream secrets, GitHub-hosted runners and release jobs. TITAN CI is written fresh (see CI below). |
| `.claude/`, `.githooks/`, `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md` | Upstream maintainer process; not TITAN governance. |
| `docs/`, `README.md`, `server.json` | Promotional pages, media, fonts and registry metadata: excluded pending a rights decision (handoff ARCHITECTURE-CONTRACTS, import classification). |
| `evals/` | Drives live AI-provider calls; out of R1 scope. |

Book-transcribed VDOT tables: none present in the imported subset (searched `src`, `tests`, `scripts`).

## Experimental hardening patch (commit `Apply the reviewed cumulative hardening patch…`)

| Field | Value |
|---|---|
| File | `runspector-hardening-from-baseline.patch` (TITAN handoff, `support/patches/`) |
| SHA-256 | `fa5c8380fbdb873cc832ad52521b4fdef62b28cf2c7c15a207e297ebacc8fac1` (matches R1 directive §6) |
| Applied to | the pinned baseline, once (not on top of the P0 patch) |
| Check | `git apply --check` PASS; all 51 files in `frozen-source.json` match their recorded SHA-256 after applying |

The patch is a reviewed **candidate**, not a production-ready implementation.

## TITAN adaptations (commit `Adapt the import to TITAN…`)

| Change | Why |
|---|---|
| `requires-python = ">=3.15,<3.16"`, `.python-version` = `3.15` | R1 §10: CPython 3.15.x, standard GIL build |
| `readme = "README.md"` | upstream `docs/pypi.md` is not imported |
| `uv.lock` re-resolved on CPython 3.15.2 | only change from upstream: `pyyaml-ft` 8.0.0 dropped (its marker applies to free-threaded builds only); every other package version is identical to upstream |
| `scripts/titan_offline.sh` | fail-closed offline runner: new network namespace with only loopback, cleared environment, throw-away state |
| test-collection adjustments | see below |

## Runtime

CPython 3.15.2 built locally from the official python.org source.

| Field | Value |
|---|---|
| Source | https://www.python.org/ftp/python/3.15.2/Python-3.15.2.tar.xz |
| Size | 27,960,396 bytes |
| SHA-256 | `8b5536d280142ecf6cdfe15d12a21ba1c65e300bbf7b28a8d0cdb849575797de`, equal to the value published by the python.org downloads API for this file |
| Sigstore | `Python-3.15.2.tar.xz.sigstore` verified with sigstore-python 4.5.1: identity `hugo@python.org`, issuer `https://github.com/login/oauth`. Run with `--offline`, using the trust root bundled in sigstore 4.5.1, because the Sigstore TUF host is not reachable from this environment |
| Build | `./configure --prefix=<prefix> --with-ensurepip=install`, then `make -j4 && make install` |
| Compiler / platform | GCC 13.3.0 (Ubuntu 24.04), glibc 2.39, x86_64 |
| Result | `Python 3.15.2 (main, Nov 12 2026, 21:25:07) [GCC 13.3.0]`; `Py_GIL_DISABLED=0`, GIL enabled, JIT off |
| Optional modules not built | `_decimal` C accelerator (pure-Python `decimal` fallback is used), `_tkinter`, `_zstd`: their system headers are absent |
| Executable SHA-256 | `a3d2b02e…08ff3f` for this local build only. The source checksum verifies the source, not this executable |

A python-build-standalone binary with a matching publisher digest was also downloaded during intake. It was **not** used and is not part of the evidence: it is not a python.org artifact.

## Owner decisions D1–D7 (2026-11-13)

Commits on top of the CI hardening, one per concern:

| Commit | Decision | What |
|---|---|---|
| `e9bc652` | D2, D4, D6 | Refuse unsupported removals when filed; terminal `undone` state; writer lock and effect approval bound to their real holder. Register: BC-1, BC-3, BC-5 in `tests/TITAN_BEHAVIOUR_CHANGES.md` |
| `7fbf805` | D5 | The 98 recorded safety-harness cases in `tests/safety/`, run by the gate. Origin, hashes and the path-only changes: `tests/safety/README.md`. CI checks out full history (`fetch-depth: 0`) so the harness can rebuild the P0 source from `91270b5` |
| `b902a47` | D1, D3 | Cancellation limit recorded (BC-1); `docs/adr/0001-weekly-plan-authorization.md` records the BC-2 direction, not authorized |

`tests/safety/data/runspector-p0.patch` is test data, not product source. It
is applied only to a temporary copy of the pinned import, never to `src/`.

The policy digest covers `write_guard.py` and `plan.py`, so these commits
change it. An existing installation must accept the new policy before it
writes again (fail closed, by design).

## Audit remediation of 335888c (2026-11-13)

Owner directive "Targeted Audit Remediation and Final Verification". Source
and test changes only inside the undo path, the proposal card and the tests:

- `b80daf2` P2-04: the card says before approval that this Garmin connection
  cannot take a session off (`server.py`, `cards.js`, `web-tests/cards.test.mjs`).
- `0a32d72` P1-01, P1-02, P1-03 (`plan.py`, `write_guard.py`, `store.py`).
- `3392da4` writer-lock exception test cleanup (`tests/test_writer_context.py`).
- `78f5b8b` matrix clarifications (LF-36, LF-12/LF-27, LF-52).
- `98caddf` fixes for the internal adversarial review (rounds 2 and 3).
- `0fb9503` the internal adversarial probes, kept as permanent tests.
- The commit adding this note: inventory (+56 ids) and the findings register
  in `tests/TITAN_BEHAVIOUR_CHANGES.md`.

These commits change the policy digest again (`plan.py`, `write_guard.py`).

## Second audit remediation, 75a43f6 (2026-11-13)

- `b852444` R2-01, R2-02 (`garmin.py`, `plan.py`, `write_guard.py`,
  `web/server.py`; fake-only `conditional_schedule_workout` and
  `ACCOUNT_LIBRARY` in `tests/conftest.py`; `tests/test_receipt_and_content.py`).
- `2dfa04f` review G1 (`garmin.verify` enum ids).
- `e17f96d`, `c9b6852`, `477e61a` internal final review probes.
- The commit adding this note: inventory (+309 ids) and the register.

These commits change the policy digest again.

## Third audit remediation, 97b22fe (2026-11-13/14)

- `1055bab` R3-01, R3-02 (`garmin.py`, `plan.py`, `write_guard.py`;
  `tests/test_cancellation_contract.py`; three changed expectations in
  `tests/test_tools.py`, `tests/test_week_changes.py`).
- `ebb58ee` internal review round 1, F1-F3 (`plan.py`, `web/server.py`,
  `tests/test_cancellation_contract.py`).
- `3ec89df` internal review probes (`tests/test_r3_review_probes.py`).
- `68dbc17` Owner decision Option A, same-day dependency (`plan.py`,
  `web/server.py`; `tests/test_same_day_dependency.py`).
- `f2db1e0`, `f591a6e`, `3b11b05`, `c51874a` Owner-approved process items:
  `docs/WRITER_CONTRACTS.md`, `tests/test_writer_response_matrix.py`,
  `tests/test_writer_contract_completeness.py`, `tests/dependency_check.py`
  and `tests/test_dependency_checker.py`.
- `7455426` internal review round 2, F-1..F-5 and F-7 (`plan.py`,
  `web/server.py`, `web/static/cards.js`, `web-tests/cards.test.mjs`,
  `docs/WRITER_CONTRACTS.md`, `tests/dependency_check.py`,
  `tests/test_dependency_checker.py`, `tests/test_same_day_dependency.py`;
  new `tests/test_r3_final_review_probes.py`, `tests/test_r3_final_fixes.py`).
- `1118681` register, provenance, inventory (+233), R1-01A markers.
- `190cb53` internal review round 3, N-1 and N-3..N-5 (`plan.py`,
  `web/server.py`, `docs/WRITER_CONTRACTS.md`, `tests/dependency_check.py`,
  `tests/test_writer_contract_completeness.py`; new
  `tests/test_r3_rereview_probes.py`, `tests/test_r3_rereview_fixes.py`).
- `c01981b` register, inventory (+18), stable id for the `object()` case in
  `tests/test_cancellation_contract.py`.
- The commit adding this list: review round 4, L-1 (`plan.py`
  `changes_on_calendar`), L-2 (this list), L-3 (completeness test);
  `tests/test_r3_final3_probes.py`; register; inventory. Then one
  documentation-only commit narrowing the kept-file sentence in
  `docs/WRITER_CONTRACTS.md` (coach swaps are held through the ledger only).

Every commit above that changes `src/` changes the policy digest; approvals
sealed before them cannot execute.

## Fourth audit remediation, be07cfd (2026-11-14/19)

- `4bd9b90` R4-01, R4-02, R4-03 (`src/runspector/plan.py`, `store.py`,
  `write_guard.py`, `docs/WRITER_CONTRACTS.md`, `tests/dependency_check.py`;
  two changed expectations in `tests/test_cancellation_contract.py` and
  `tests/test_tools.py`; reconstructed reproductions kept byte-identical as
  `tests/reproduce_dependencies.py`, `tests/reproduce_replay_race.py`; new
  `tests/test_r4_positive_prerequisites.py`,
  `tests/test_r4_undo_unknown_placement.py`,
  `tests/test_r4_replay_consistency.py`, `tests/test_r4_process_safety.py`).
- `5c6bb56` internal review round 1, RV4-01..RV4-07 (`plan.py`,
  `web/server.py`, `web/static/cards.js`, `web-tests/cards.test.mjs`,
  `docs/WRITER_CONTRACTS.md`; new `tests/test_r4_review_probes.py`;
  `tests/test_r4_process_safety.py`; register; inventory).
- `01d1644` round 2, RV4-10..RV4-12 (`plan.py`, `cards.js`,
  `web-tests/cards.test.mjs`, `tests/test_r4_review_probes.py`, docs,
  register, inventory).
- `8b550d2` round 3, RV4-13 (`plan.py`, `web/server.py`, `cards.js`,
  `web-tests/cards.test.mjs`, `tests/test_r4_review_probes.py`, docs,
  register, inventory).
- The commit adding this list: round 4 (APPROVE FOR PUSH) P3 items RV4-15
  (test), RV4-16 and RV4-17 (documentation); `R1-01A R4-01` markers; the
  register section for be07cfd; inventory. No `src/` change.
- `73da76c` final independent audit of `ce7c840`, AF-01..AF-07
  (`src/runspector/plan.py`, `store.py`, `write_guard.py`, `web/server.py`,
  `web/static/cards.js`, `web-tests/cards.test.mjs`,
  `docs/WRITER_CONTRACTS.md`; new `tests/test_r4_af_final_audit.py` and
  `tests/test_r4_af_sigkill.py`; one changed expectation in
  `tests/test_tools.py`, marked `R1-01A R4-AF-02`; register).
- The commit after it: one more contract-level assertion and two tests in
  `tests/test_r4_af_final_audit.py` (kill the builder mutants OR-wid,
  AF2-prev, AF3-tried), the inventory, this entry, and the register's
  mutation results. No `src/` change.

- The commit after `9cff22b`: final independent audit of `9cff22b`,
  AG-01..AG-04 (`src/runspector/plan.py`: `_moved_on`, `_target_as_approved`,
  `_scheduled_day`, the undo loop's day check, the AG-03 text;
  `src/runspector/write_guard.py`: the day check in `owner_target`;
  `docs/WRITER_CONTRACTS.md`; new `tests/test_r4_ag_final_audit.py` and
  `tests/test_r4_ag_sigkill.py`; register; inventory). No changed
  expectation. Three earlier claims corrected in WRITER_CONTRACTS and the
  register: "Not claimed" (the `taken_off_by` mark is not replayed), the
  AF-02 "no net removal" claim (holds once the day is compared) and the
  AF-04 hints rationale (true for the undo side only).

- The commit after `883b215`: final independent audit of `883b215`,
  AH-01..AH-06 (`src/runspector/plan.py`: the moved-on preflight and
  `_moved_on_by`, `_open_scheduling_of` and the scheduling claim rule in
  `_place`, the AF-02 preflight and in-loop group rules,
  `_placed_after_removal(taking_off=...)`, summary and refusal texts;
  `src/runspector/write_guard.py`: `foreign_cancellation_open`, checked in
  `owner_target` for an undo; `src/runspector/cli.py`: the `doctor` text;
  `docs/WRITER_CONTRACTS.md`, AG-03 superseded by AH-04; new
  `tests/test_r4_ah_final_audit.py` and `tests/test_r4_ah_real_stack.py`;
  changed expectations marked `R1-01A R4-AH-01/03/04` in
  `tests/test_tools.py`, `test_week_changes.py`,
  `test_writer_response_matrix.py`, `test_r4_review_probes.py`,
  `test_r4_af_final_audit.py`, `test_r4_ag_final_audit.py`,
  `test_r4_ag_sigkill.py`; register; inventory). This commit also removes a
  copy of the `9cff22b` entry that 883b215 had put into the third-audit
  section by mistake.

- The commit after `e720a7e`: final independent audit of `e720a7e`,
  AI-01..AI-07 (`src/runspector/store.py`: `record_claimed_workout`, the
  claim and the record in one transaction; `src/runspector/plan.py`: its
  use in `_place` and the upload, `_placed_unrecorded` read in
  `_reconcile`, `_uncertain_items`, `pending_of`, `_place` and
  `describe_result`; `_restore_replaced` trusts only a `Denied`;
  `_uncertain_sources` / `_put_back_only_days` and the put-back wording;
  `_moved_on_by` names the live mover; `src/runspector/web/static/cards.js`:
  no green pill while a day is uncertain; `web-tests/cards.test.mjs`;
  `docs/WRITER_CONTRACTS.md`; new `tests/test_r4_ai_final_audit.py` and
  `tests/test_r4_ai_sigkill.py`; one new test in
  `tests/test_r4_ag_final_audit.py`; changed expectations marked
  `R1-01A R4-AI-nn`, listed in the register; inventory).
- The commit after `3a55300`: final independent audit of `3a55300`,
  AJ-01..AJ-08, with the Codex diagnostic T1..T5 (T4 by Owner decision
  2026-11-21, Option A). AJ-01/T3 is UNRESOLVED by Owner decision (Option
  A: open, disclosed, bounded; evidence in the register). Changes:
  `src/runspector/plan.py`: the undo decides every session before its
  first write (`_left_alone`) and refuses whole, also without a put-back;
  `_finish` closes a complete undo in one save; `item_effects` (per-effect
  facts, pure), `_derive_item_evidence`, `item_state` and the counts
  derived from it; `propose_change` files `filed_by` in its one write; the
  upload releases only on a `Denied`; `_declined_put_back`; the apply-side
  cancellation and hold wording; `_unrecorded_words`;
  `may_be_on_calendar`; `src/runspector/write_guard.py`: the grant is used
  before the run; `src/runspector/cli.py`: `doctor`;
  `src/runspector/web/server.py`: the view's
  `placed`/`unknown`/`item_states`/`effects` and `ok`;
  `src/runspector/web/static/cards.js`; `web-tests/cards.test.mjs`;
  `docs/WRITER_CONTRACTS.md`; new `tests/test_r4_aj_final_audit.py`,
  `tests/test_r4_aj_sigkill.py`, `tests/test_r4_aj01_unresolved.py` and
  `tests/test_r4_t4_upload_hint.py`; changed expectations marked
  `R1-01A R4-AJ-nn` / `R1-01A R4-T2` / `R1-01A R4-T4`, listed in the
  register; inventory.

- The commit after `a4f8ef7`: R4-T3-notice (Owner-approved, one targeted
  correction; AJ-01 stays UNRESOLVED): `plan.interrupted_undo` (read-only,
  derived from the ledger, never saved), `describe_result`,
  `offered_pending_of`, `cli.py` `doctor`, the view in
  `web/server.py`, `web/static/cards.js`, `web-tests/cards.test.mjs`;
  tests in `tests/test_r4_aj_final_audit.py`, `tests/test_r4_aj_sigkill.py`,
  `tests/test_r4_aj01_unresolved.py`; register, WRITER_CONTRACTS,
  inventory.
- The commit after `daccbf7`: R4-FA (Owner-approved bounded correction of
  the final audit of daccbf7: F1, F2, F3, F6, F9; AJ-01 stays UNRESOLVED):
  `plan.py` (`offered_pending_of`, `_left_alone`, `_reconcile`,
  `item_state`), `write_guard.py` (`_external_uncertain`, `initialize`),
  `cli.py` `doctor`, `store.py` `unresolved_claims`,
  `web/static/cards.js`, `web-tests/cards.test.mjs`; new
  `tests/test_r4_fa.py`; register, WRITER_CONTRACTS, inventory.
- The commit after `65c1510`: R4-FA2 (Owner-approved, the last small fix of
  Stage 1: N1, N2 of the recheck; AJ-01 stays UNRESOLVED): `plan.py`
  (`unsettled_replaces_of`, `offered_pending_of`), `cli.py` `doctor`, the
  view in `web/server.py`, `web/static/cards.js`, `web-tests/cards.test.mjs`;
  tests in `tests/test_r4_fa.py`; register, WRITER_CONTRACTS, inventory.
Every commit above that changes `src/` changes the policy digest; approvals
sealed before them cannot execute.

## Legacy TITAN feature matrix

`docs/LEGACY_TITAN_FEATURE_RETENTION_MATRIX.md` is a documentation deliverable
from a read-only review of `zafiriss-ux/project-mayhem` at `b697add`. No code
was copied from that repository. It does not change R1-01A scope.

## CI

Runner history (all decisions kept; later ones amend earlier ones):

1. **V8 execution package (original):** an ephemeral self-hosted runner inside the CTO execution environment. Not feasible: the environment cannot register a runner (report: `CI-RUNNER-FEASIBILITY.md`, Owner files).
2. **Owner approval, 2026-11-13:** standard GitHub-hosted runner pinned to `ubuntu-24.04`, only while the repository is public. First run: 43361334959.
3. **Owner amendment, 2026-11-13 (current):** the `ubuntu-latest` label. Because the label moves, the step "Runner environment" records the image, distribution, kernel, architecture, GCC, glibc and CPython of every run. The CPython source stays fixed at 3.15.2. This applies to development CI only, not to any production environment.

   First run under the label: 43366201590 on `687c01c`. `ubuntu-latest` resolved to the **ubuntu-26.04** image (`ubuntu26 20261101.186.1`, Ubuntu 26.04.1 LTS, kernel 7.0.0-1019-azure, x86_64), so GCC 15.2.0 and glibc 2.43, against GCC 13.3.0 and glibc 2.39 on the 24.04 run. The CPython source checksum and signature are unchanged; the built executable differs per toolchain (`4b5d2e0b…09cd` on that run).

| Property | How |
|---|---|
| Triggers | `pull_request` (opened, synchronize, reopened) and `push` to `main`. No `pull_request_target`, `workflow_run`, schedule or manual dispatch |
| Token | `permissions: contents: read`; checkout with `persist-credentials: false`; no secrets |
| Actions | pinned by commit SHA |
| Runtime | CPython 3.15.2 built in the job from the python.org tarball; SHA-256 above; Sigstore verified **online** for `hugo@python.org` / `https://github.com/login/oauth` |
| Tooling | `sigstore` and `uv` from `ci/tools-requirements.txt` (`--require-hashes`); project dependencies from `uv.lock` (`uv sync --frozen`). The build packages from the Ubuntu archive are not version-pinned |
| Isolation | `sudo` creates the network namespace only; `scripts/titan_offline.sh` sets `no_new_privs` (so `sudo` and other setuid programs cannot raise it again), drops to the runner uid with the `nogroup` gid and no supplementary groups before any test code, refuses to run if a docker or containerd socket is still writable, proves outbound connects fail and clears the environment. A separate self-test step checks all of this before the tests |
| Visibility | The job is not started while the repository is private. A job queued earlier fails on an anonymous visibility check. A fork pull request fails at the first step. That is a convenience, not a security boundary: a fork's run uses the fork's own copy of the workflow. What bounds it is GitHub's approval for outside contributors, the read-only token and the absence of secrets |
| Test inventory | `ci/check_test_inventory.py` fails the run if a test in `tests/TITAN_TEST_INVENTORY.txt` is missing, if the skipped set differs from `tests/TITAN_EXPECTED_SKIPS.txt` (21 node-dependent tests), or if a `tests/TITAN_NOT_RUN.txt` entry ran. New tests pass and are printed until they are listed |

**A skipped, cancelled, queued or missing run is never a pass.** GitHub reports a job skipped by its `if:` as successful for required checks, so R1 acceptance requires a *completed* run of `offline-tests` with every step executed and conclusion `success` on the exact candidate commit, plus the JUnit counts from that run.
