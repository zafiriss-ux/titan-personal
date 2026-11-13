"""Fail closed on a quieter gate (R1-01A).

    python -I ci/check_test_inventory.py <junit.xml>

Compares one JUnit report with two reviewed lists in tests/:

  TITAN_TEST_INVENTORY.txt  every test the gate is expected to collect and run.
                            A test missing from the report fails the check: a
                            removed, renamed or no-longer-collected test needs
                            a reviewed change to this file in the same PR.
                            A NEW test not yet listed is allowed and printed,
                            so legitimate additions never turn the gate red.
  TITAN_EXPECTED_SKIPS.txt  every test that may be skipped, with its reason.
                            The skipped set must match it exactly: a new skip
                            fails, and so does an expected skip that ran.

It also fails if a test listed in TITAN_NOT_RUN.txt appears in the report
(the deselection did not happen), or if anything failed or errored.

Ids are "<classname>::<name>" as JUnit writes them. Line numbers inside
parametrize ids (e.g. "garmin.py:951") are replaced by "N", so moving code
does not count as a renamed test.
"""
from __future__ import annotations

import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent / "tests"
LINE = re.compile(r"(\.(?:py|js|ts)):\d+")


def norm(test_id: str) -> str:
    return LINE.sub(r"\1:N", test_id)


def listed(name: str) -> set[str]:
    out = set()
    for line in (TESTS / name).read_text(encoding="utf-8").splitlines():
        entry = line.split("  #", 1)[0].strip()
        if entry and not entry.startswith("#"):
            out.add(norm(entry))
    return out


def not_run() -> tuple[set[str], set[str]]:
    """TITAN_NOT_RUN.txt as (junit classname prefixes for files, junit ids)."""
    files, ids = set(), set()
    for line in (TESTS / "TITAN_NOT_RUN.txt").read_text(encoding="utf-8").splitlines():
        entry = line.split("#", 1)[0].strip()
        if not entry:
            continue
        path, _, name = entry.partition("::")
        cls = path.removesuffix(".py").replace("/", ".")
        (ids.add(f"{cls}::{name}") if name else files.add(cls))
    return files, ids


def main(report: str) -> int:
    ran, skipped, broken = set(), set(), []
    for case in ET.parse(report).getroot().iter("testcase"):
        test_id = norm(f"{case.get('classname')}::{case.get('name')}")
        ran.add(test_id)
        if case.find("skipped") is not None:
            skipped.add(test_id)
        if case.find("failure") is not None or case.find("error") is not None:
            broken.append(test_id)

    inventory, expected_skips = listed("TITAN_TEST_INVENTORY.txt"), listed("TITAN_EXPECTED_SKIPS.txt")
    nr_files, nr_ids = not_run()
    problems = []
    if not ran:
        problems.append("the report holds no tests")
    problems += [f"failed or errored: {t}" for t in sorted(broken)]
    problems += [f"missing from this run (removed, renamed or not collected): {t}"
                 for t in sorted(inventory - ran)]
    problems += [f"skipped but not in TITAN_EXPECTED_SKIPS.txt: {t}" for t in sorted(skipped - expected_skips)]
    problems += [f"expected to skip but did not: {t}" for t in sorted(expected_skips - skipped)]
    problems += [f"listed in TITAN_NOT_RUN.txt but ran: {t}" for t in sorted(ran)
                 if t in nr_ids or t.split("::", 1)[0] in nr_files]
    for t in sorted(ran - inventory):
        print(f"new test, not yet in TITAN_TEST_INVENTORY.txt: {t}")

    print(f"ran {len(ran)}, skipped {len(skipped)} (expected {len(expected_skips)}), "
          f"inventory {len(inventory)}, not-run entries {len(nr_files) + len(nr_ids)}")
    for p in problems:
        print(f"::error::{p}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
