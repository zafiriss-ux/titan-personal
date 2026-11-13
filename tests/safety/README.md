# Recorded safety harness (R1-01A, Owner decision D5)

These 98 test cases are the recorded safety harness that the V8 package carried
as evidence. Owner decision D5 approved moving them into this repository and
into the hosted offline gate. They run in every `offline-tests` run, under the
same isolation as the rest of the suite (loopback-only network namespace,
`no_new_privs`, cleared environment).

## Origin

- Package: V8 `HANDOFF/support/tests/recorded-tests-and-harness.zip`
  (sha256 `d3c050b4eabdfd217f0c15794aa6e530b32228f8596ec96327bff313c7a98cbd`),
  folder `current/harness/`.
- The zip's `TRANSFER-NOTICE.txt` says the files are an evidence transfer copy of
  earlier review work that the Owner commissioned (origin
  `TITAN-runspector-final-hardening-evidence.zip`), with no live credentials and
  only synthetic marker strings.
- Reuse: authorized by the Owner in D5. The files carry no licence header; they
  are the Owner's commissioned work, not third-party code.
- Scan before import: no credentials, no personal data, no network endpoints
  other than loopback. The only external dependency is the runspector source
  in this repository.
- `data/runspector-p0.patch` (sha256 `2daec833…1bedd4`, origin recorded in the
  V8 `exact-copy-origins.json`) is the earlier "P0" hardening generation. One
  test (`test_hardening.py::test_legacy_P0_installation_has_explicit_upgrade_path`)
  needs it to prove an old P0 installation needs an explicit upgrade and an old binary cannot resume the new writer.

## Files and changes

| File | Original sha256 (MANIFEST.sha256) | Changed? |
|---|---|---|
| `test_p0.py` | `4edac88e…` | no |
| `test_native_p0.py` | `ae625e29…` | no |
| `test_hardening.py` | `d85df5c6…` | path plumbing only |
| `test_operations.py` | `b9c7e7db…` | path plumbing only |
| `p0_support.py` | `9573ff8e…` | path plumbing only |
| `fake_remote.py` | `294655ec…` | no |
| `p0_worker.py` | `558eecbc…` | no |
| `operation_worker.py` | `f10a6a12…` | no |
| `baseline_source.py` | new | builds the P0 source tree |

The changes, all marked `TITAN R1-01A D5` in the code:

1. `p0_support.ROOT` pointed at the reviewer's lab folder. It now points at
   `tests/safety`, so `ROOT/'harness'` is this folder.
2. Observation logs (`*.jsonl`) were written into the lab's `evidence/` folder.
   They now go to `$TMPDIR/titan-safety-evidence`, never into the repository.
   They are logs only; no assertion reads them.
3. The legacy test put `ROOT/baseline-p0/src` on `PYTHONPATH`. That tree is now
   rebuilt by `baseline_source.py`: `git archive` of `src/` at the pinned import
   commit `91270b5` (tree `046e5942…` checked, fail-closed), then
   `git apply` of `data/runspector-p0.patch` limited to `src/`. Any mismatch
   raises, so the test fails rather than skips. CI checks out full history
   (`fetch-depth: 0`) so the commit is present.

No assertion, expected value, timeout or test was changed, removed, skipped or
marked xfail.

## How they meet the D5 conditions

- Fixtures do not bypass production authorization: `p0_support.grant` calls
  the production `write_guard.authorize` with the current revision, epoch and
  sealed digest, and effects run through `write_guard.effect` against the branch
  source (`runspector` resolves to `src/`).
- Duplicates: no harness test shares a name with a test elsewhere in `tests/`.
  Several overlap in purpose with tests the hardening patch added (writer lock,
  grant replay, recovery anchor). They are kept as they are; none was deleted.
- Inventory: all 98 ids are in `tests/TITAN_TEST_INVENTORY.txt`, so a missing
  harness test fails CI.
- The suite-wide autouse fixture in `tests/conftest.py` sets a recovery anchor
  folder and replaces the Garmin adapter class with the fake one. Neither
  changes what these tests assert: the harness uses its own remote
  (`fake_remote.py`) and its own state folders.
