"""The P0 generation of runspector, rebuilt for the one safety test that runs
it (test_hardening.py::test_legacy_P0_installation_has_explicit_upgrade_path).

TITAN R1-01A D5. The reviewer's lab built `baseline-p0` from the pinned
upstream archive plus the P0 patch. Here the same source comes from this
repository: `src/` of the pinned import commit 91270b5 (byte-identical to
upstream 4692dbd, checked by its git tree id) plus
tests/safety/data/runspector-p0.patch (sha256 recorded below, the copy in the
V8 handoff, HANDOFF/support/patches). Anything missing or different raises:
the test fails, it is never skipped.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import tarfile
import io
from pathlib import Path

IMPORT_COMMIT = "91270b5"
#: git tree id of src/ at the pinned import commit (== upstream 4692dbd src/).
SRC_TREE = "046e59424afc74180b56d7e7d5255e2176858e4e"
P0_PATCH_SHA256 = "2daec83354aeed61c1b8ac3fc11c788bb3b0c9b5c56bf60b1c00941425fddc80"

REPO = Path(__file__).resolve().parents[3]
PATCH = Path(__file__).resolve().parents[1] / "data" / "runspector-p0.patch"


def _git(*args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(REPO), *args],
                          input=data, capture_output=True, check=True).stdout


def baseline_p0_src() -> Path:
    dest = Path(os.environ.get("TMPDIR") or "/tmp") / "titan-baseline-p0"
    src = dest / "src"
    if (src / "runspector" / "write_guard.py").is_file():
        return src
    if hashlib.sha256(PATCH.read_bytes()).hexdigest() != P0_PATCH_SHA256:
        raise RuntimeError("runspector-p0.patch does not match its recorded sha256")
    tree = _git("rev-parse", f"{IMPORT_COMMIT}:src").decode().strip()
    if tree != SRC_TREE:
        raise RuntimeError(f"src/ of {IMPORT_COMMIT} is tree {tree}, expected {SRC_TREE}")
    work = dest.with_name(dest.name + f".{os.getpid()}")
    work.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(_git("archive", IMPORT_COMMIT, "src"))) as t:
        t.extractall(work, filter="data")
    subprocess.run(["git", "apply", "--include=src/*", str(PATCH)], cwd=work, check=True,
                   capture_output=True)
    if not (work / "src" / "runspector" / "write_guard.py").is_file():
        raise RuntimeError("the P0 patch did not produce src/runspector/write_guard.py")
    try:
        work.rename(dest)
    except OSError:                      # another worker finished first: use theirs
        pass
    return src
