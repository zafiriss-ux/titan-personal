"""Contract completeness, derived from the production code (Owner decision,
process item 3).

Two sets are read from the code itself, never from a registry:

- every `effect(...)` / `write_guard.effect(...)` call under `src/runspector`
  and its operation literal;
- every call to a provider WRITE method, on any object. The method list is
  introspected from the installed pinned `garminconnect.Garmin` (public
  methods whose names say they write), plus the fake-only conditional
  capabilities (`garmin.OPTIONAL_CLIENT_CAPABILITIES`). A callable fetched
  with `getattr(obj, "<write name>")` and called later counts as well.

It fails when a write call sits outside a `with effect(...)` block in its own
function, when an operation has no section in `docs/WRITER_CONTRACTS.md`, or
when the document has a section for an operation the code no longer has. The
negative tests run the same scanner on synthetic modules with a bypass.
"""
from __future__ import annotations

import ast
import inspect
import re
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "runspector"
DOC = ROOT / "docs" / "WRITER_CONTRACTS.md"

#: A public provider method whose name says it changes something.
_WRITE_NAME = re.compile(r"^(upload|schedule|unschedule|reschedule|delete|add|set|update|create|"
                         r"remove|push|send|request_reload|import|copy|move|confirm|"
                         r"conditional)(_|$)")


def provider_write_methods() -> frozenset[str]:
    from garminconnect import Garmin

    from runspector import garmin

    names = {n for n, _ in inspect.getmembers(Garmin, predicate=inspect.isfunction)
             if not n.startswith("_") and _WRITE_NAME.match(n)}
    return frozenset(names | set(garmin.OPTIONAL_CLIENT_CAPABILITIES))


@dataclass
class Scan:
    effects: list[tuple[str, int, str | None]] = field(default_factory=list)   # (file, line, op)
    bypasses: list[tuple[str, int, str]] = field(default_factory=list)       # (file, line, method)
    guarded: list[tuple[str, int, str]] = field(default_factory=list)


def _is_effect_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    f = node.func
    return (isinstance(f, ast.Name) and f.id == "effect") or \
        (isinstance(f, ast.Attribute) and f.attr == "effect")


def _getattr_write(node: ast.AST, writes: frozenset[str]) -> str | None:
    """`getattr(obj, "<write name>", ...)` -> that name."""
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "getattr" and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant) and node.args[1].value in writes):
        return node.args[1].value
    return None


def _wrapper_names() -> frozenset[str]:
    """Functions defined in `runspector/garmin.py` itself: `garmin.upload_workout`
    is OUR wrapper (which runs the provider call inside its effect), not the
    provider's method of the same name."""
    tree = ast.parse((SRC / "garmin.py").read_text(encoding="utf-8"))
    return frozenset(n.name for n in tree.body if isinstance(n, ast.FunctionDef))


def _garmin_aliases(tree: ast.AST) -> set[str]:
    """Names under which a module imports `runspector.garmin`."""
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in (None, "runspector"):
            # `from . import garmin`, `from .. import garmin`, `from runspector import garmin`
            out |= {a.asname or a.name for a in node.names if a.name == "garmin"}
        elif isinstance(node, ast.Import):
            out |= {a.asname for a in node.names if a.name == "runspector.garmin" and a.asname}
    return out


def scan_source(source: str, filename: str, writes: frozenset[str], out: Scan,
                wrappers: frozenset[str] = frozenset()) -> None:
    tree = ast.parse(source, filename)
    ours = _garmin_aliases(tree)

    def walk(node: ast.AST, in_effect: bool, aliases: dict[str, str]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            # A function body runs in its own context: an enclosing `with
            # effect` does not cover a function merely defined inside it.
            local: dict[str, str] = {}
            for child in ast.iter_child_nodes(node):
                walk(child, False, local)
            return
        if isinstance(node, (ast.With, ast.AsyncWith)):
            inside = in_effect or any(_is_effect_call(i.context_expr) for i in node.items)
            for i in node.items:
                walk(i, in_effect, aliases)
            for stmt in node.body:
                walk(stmt, inside, aliases)
            return
        if isinstance(node, ast.Assign):
            name = _getattr_write(node.value, writes)
            if name:
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        aliases[t.id] = name
        if isinstance(node, ast.Call):
            if _is_effect_call(node):
                op = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) \
                    else None
                out.effects.append((filename, node.lineno, op))
            f, called = node.func, None
            wrapper = (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                       and f.value.id in ours and f.attr in wrappers)
            if isinstance(f, ast.Attribute) and f.attr in writes and not wrapper:
                called = f.attr
            elif isinstance(f, ast.Name) and f.id in aliases:
                called = aliases[f.id]
            elif _getattr_write(f, writes):
                called = _getattr_write(f, writes)
            if called:
                (out.guarded if in_effect else out.bypasses).append((filename, node.lineno, called))
        for child in ast.iter_child_nodes(node):
            walk(child, in_effect, aliases)

    walk(tree, False, {})


def scan_tree(root: Path, writes: frozenset[str]) -> Scan:
    out, wrappers = Scan(), _wrapper_names()
    for path in sorted(root.rglob("*.py")):
        scan_source(path.read_text(encoding="utf-8"), str(path.relative_to(ROOT)), writes, out,
                    wrappers)
    return out


def documented_operations(text: str) -> set[str]:
    return set(re.findall(r"^## Effect `([a-z_]+)`", text, flags=re.M))


# ── against the production code ─────────────────────────────────────────────

def test_the_write_method_list_comes_from_the_pinned_client():
    writes = provider_write_methods()
    for name in ("upload_running_workout", "schedule_workout", "unschedule_workout",
                 "delete_workout", "push_workout_to_device", "conditional_unschedule_workout",
                 "conditional_schedule_workout"):
        assert name in writes, name
    assert not any(n.startswith("get_") for n in writes)


def test_every_provider_write_runs_inside_an_effect():
    scan = scan_tree(SRC, provider_write_methods())
    assert not scan.bypasses, f"provider write outside `with effect(...)`: {scan.bypasses}"
    # The scan sees the real boundaries (so an empty bypass list means something).
    called = {m for _, _, m in scan.guarded}
    assert {"upload_running_workout", "schedule_workout", "conditional_schedule_workout",
            "conditional_unschedule_workout", "push_workout_to_device"} <= called, called


def test_every_effect_operation_has_a_contract_and_the_contract_no_extra():
    scan = scan_tree(SRC, provider_write_methods())
    ops = {op for _, _, op in scan.effects if op is not None}
    assert all(op is not None for _, _, op in scan.effects), \
        f"effect(...) without a literal operation: {scan.effects}"
    assert ops == {"upload", "schedule", "unschedule", "device_push_request"}, ops
    documented = documented_operations(DOC.read_text(encoding="utf-8"))
    assert ops - documented == set(), f"no contract in {DOC.name}: {ops - documented}"
    assert documented - ops == set(), f"{DOC.name} names operations the code lacks: " \
                                      f"{documented - ops}"


def test_the_contract_document_defers_to_the_governing_sources():
    text = DOC.read_text(encoding="utf-8")
    assert "no authority of its own" in text and "D1–D7" in text
    assert "no contract basis in the real library" in text
    assert "A replacement must not be scheduled while the required removal of the\n> superseded " \
           "entry remains refused, failed or unresolved, unless an explicitly\n> authorized " \
           "contract permits that outcome." in text


# ── the scanner bites ───────────────────────────────────────────────────────

_WRITES = frozenset({"schedule_workout", "conditional_unschedule_workout", "delete_workout",
                     "upload_workout"})

_BYPASSES = {
    "direct": """
        def place(client):
            return client.schedule_workout(1, "2026-01-01")
    """,
    "getattr-alias": """
        def take_off(client, sid, wid):
            cancel = getattr(client, "conditional_unschedule_workout")
            return cancel(sid, wid)
    """,
    "getattr-direct": """
        def take_off(client):
            getattr(client, "delete_workout")(7)
    """,
    "other-with": """
        from contextlib import nullcontext
        def place(client):
            with nullcontext():
                client.schedule_workout(1, "2026-01-01")
    """,
    "after-the-effect": """
        def place(client):
            with effect("schedule", {}):
                pass
            client.schedule_workout(1, "2026-01-01")
    """,
    "nested-function": """
        def place(client):
            with effect("schedule", {}):
                def later():
                    client.schedule_workout(1, "2026-01-01")
            return later
    """,
    "module-level": """
        client.delete_workout(1)
    """,
    "provider-method-named-like-a-wrapper": """
        from . import garmin
        def place(client):
            return client.upload_workout({})
    """,
}


@pytest.mark.parametrize("case", sorted(_BYPASSES))
def test_the_scanner_flags_a_bypass(case):
    out = Scan()
    scan_source(textwrap.dedent(_BYPASSES[case]), f"<{case}>", _WRITES, out,
                frozenset({"upload_workout"}))
    assert out.bypasses, f"{case}: not flagged"


def test_the_scanner_accepts_a_guarded_write_and_reads_its_operation():
    out = Scan()
    scan_source(textwrap.dedent("""
        def take_off(client, sid, wid):
            conditional = getattr(client, "conditional_unschedule_workout", None)
            with write_guard.effect("unschedule", {}) as ev:
                return conditional(sid, wid)
        def can(cls):
            return callable(getattr(cls, "conditional_unschedule_workout", None))
    """), "<ok>", _WRITES, out)
    assert out.bypasses == [] and [m for _, _, m in out.guarded] == ["conditional_unschedule_workout"]
    assert [op for _, _, op in out.effects] == ["unschedule"]


def test_our_wrapper_is_not_a_provider_call():
    out = Scan()
    source = "from . import garmin\ndef f(client, spec):\n    return garmin.upload_workout(client, spec)\n"
    scan_source(source, "<wrapper>", _WRITES, out, frozenset({"upload_workout"}))
    assert out.bypasses == []


def test_a_documented_operation_the_code_lacks_is_caught():
    extra = "## Effect `upload`\n## Effect `delete`\n"
    assert documented_operations(extra) - {"upload"} == {"delete"}
