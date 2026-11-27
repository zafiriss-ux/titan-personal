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
import sys
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "runspector"
DOC = ROOT / "docs" / "WRITER_CONTRACTS.md"

#: R3 re-review N-1: FAIL CLOSED. A public method of the pinned
#: `garminconnect.Garmin` is a READ only when its name matches this pattern or
#: it is on `_READ_ALLOWLIST`; every other public method is a WRITE - the raw
#: transports (`connectapi`, `connectwebproxy`, `query_garmin_graphql`)
#: and `request_report` included.
_READ_NAME = re.compile(r"^(get|download|search|count)_")

#: Reads whose names do not match `_READ_NAME`, each with its reason.
_READ_ALLOWLIST = {
    "download": "fetches a file from Garmin; changes nothing on the account",
    "login": "opens the authenticated session; changes no account data",
    "resume_login": "completes the MFA step of the login; changes no account data",
    "logout": "drops the local session; changes no account data",
    "now": "local clock helper; no request",
    "today": "local date helper; no request",
}

#: Every write the pinned client offers today, named explicitly so a NEW
#: pinned method fails `test_every_pinned_method_is_classified` until someone
#: decides what it is. The scanner does not depend on this list: anything not
#: a read is a write.
_KNOWN_WRITES = frozenset({
    "add_body_composition", "add_gear_to_activity", "add_hydration_data", "add_jetlag_trip",
    "add_weigh_in", "add_weigh_in_with_timestamps", "confirm_menstrual_period_start",
    "connectapi", "connectwebproxy", "convert_activity_to_course", "copy_workout",
    "create_calendar_event", "create_calendar_note", "create_course", "create_gear",
    "create_manual_activity", "create_manual_activity_from_json", "delete_activity",
    "delete_blood_pressure", "delete_calendar_event", "delete_calendar_note", "delete_course",
    "delete_gear", "delete_jetlag_trip", "delete_training_plan", "delete_weigh_in",
    "delete_weigh_ins", "delete_workout", "import_activity", "import_course",
    "init_menstrual_cycle_setup", "move_calendar_item", "push_workout_to_device",
    "query_garmin_graphql", "remove_gear_from_activity", "request_reload", "request_report",
    "reschedule_workout", "schedule_training_plan", "schedule_workout",
    "send_scheduled_workouts_to_devices", "set_activity_description",
    "set_activity_exercise_sets", "set_activity_favorite", "set_activity_name",
    "set_activity_type", "set_blood_pressure", "set_course_favorite", "set_daily_goal",
    "set_gear_default", "set_gear_status", "set_primary_training_device", "set_steps_goal",
    "unschedule_workout", "update_activity", "update_blood_pressure", "update_calendar_event",
    "update_calendar_note", "update_course", "update_device_settings", "update_gear",
    "update_heart_rate_zones", "update_jetlag_trip", "update_menstrual_calendar",
    "update_menstrual_daily_log", "update_menstrual_settings", "update_power_zones",
    "update_user_settings", "update_workout", "upload_activity", "upload_cycling_workout",
    "upload_hiking_workout", "upload_running_workout", "upload_strength_workout",
    "upload_swimming_workout", "upload_walking_workout", "upload_workout",
})

#: N-1 (c): the only operation each write may run under. A write that is not
#: here fails inside ANY effect.
EXPECTED_OP = {
    "upload_workout": "upload", "upload_running_workout": "upload",
    "schedule_workout": "schedule", "conditional_schedule_workout": "schedule",
    "conditional_unschedule_workout": "unschedule",
    "push_workout_to_device": "device_push_request",
}

#: N-1 (b): raw HTTP verbs on a garth or session object.
_RAW_VERBS = frozenset({"post", "put", "patch", "delete", "request"})
_RAW_HOLDERS = frozenset({"garth", "session", "sess", "_session", "client_session"})


def _pinned_public_methods() -> set[str]:
    from garminconnect import Garmin

    return {n for n, _ in inspect.getmembers(Garmin, predicate=inspect.isfunction)
            if not n.startswith("_")}


def _is_read(name: str) -> bool:
    return bool(_READ_NAME.match(name)) or name in _READ_ALLOWLIST


def provider_write_methods() -> frozenset[str]:
    from runspector import garmin

    names = {n for n in _pinned_public_methods() if not _is_read(n)}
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


def _effect_op(node: ast.Call) -> str:
    """The literal operation of an `effect(...)` call; "?" when it is not one."""
    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
        return node.args[0].value
    return "?"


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


def _raw_transport(node: ast.AST) -> str | None:
    """N-1 (b): an attribute chain through `.garth`, or a raw HTTP verb
    called on a garth or session object."""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute) \
            and node.value.attr == "garth":
        return f"garth.{node.attr}"
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
            and node.func.attr in _RAW_VERBS:
        holder = node.func.value
        name = holder.attr if isinstance(holder, ast.Attribute) else \
            holder.id if isinstance(holder, ast.Name) else None
        if name in _RAW_HOLDERS:
            return f"{name}.{node.func.attr}"
    return None


def scan_source(source: str, filename: str, writes: frozenset[str], out: Scan,
                wrappers: frozenset[str] = frozenset(),
                expected: dict[str, str] | None = None) -> None:
    """Fail closed (N-1): a write is flagged when it is REFERENCED outside an
    effect (called or not - `send = client.schedule_workout` counts), when it
    runs inside an effect whose operation is not the one `EXPECTED_OP` names
    for it, or when it has no expected operation at all; raw transports
    (`.garth.` chains, HTTP verbs on a garth or session object) always."""
    expected = EXPECTED_OP if expected is None else expected
    tree = ast.parse(source, filename)
    ours = _garmin_aliases(tree)

    def judge(node: ast.AST, op: str | None, method: str) -> None:
        if op is None:
            out.bypasses.append((filename, node.lineno, method))
        elif expected.get(method) != op:
            out.bypasses.append((filename, node.lineno,
                                 f"{method} under effect({op!r}), expected "
                                 f"{expected.get(method)!r}"))
        else:
            out.guarded.append((filename, node.lineno, method))

    def walk(node: ast.AST, op: str | None, aliases: dict[str, str]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            # A function body runs in its own context: an enclosing `with
            # effect` does not cover a function merely defined inside it.
            local: dict[str, str] = {}
            for child in ast.iter_child_nodes(node):
                walk(child, None, local)
            return
        if isinstance(node, (ast.With, ast.AsyncWith)):
            inner = op
            for i in node.items:
                if _is_effect_call(i.context_expr):
                    inner = _effect_op(i.context_expr)
            for i in node.items:
                walk(i, op, aliases)
            for stmt in node.body:
                walk(stmt, inner, aliases)
            return
        raw = _raw_transport(node)
        if raw:
            out.bypasses.append((filename, node.lineno, raw))
        if isinstance(node, ast.Assign):
            name = _getattr_write(node.value, writes)
            if name:
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        aliases[t.id] = name
        if isinstance(node, ast.Call):
            if _is_effect_call(node):
                lit = _effect_op(node)
                out.effects.append((filename, node.lineno, None if lit == "?" else lit))
            f = node.func
            called = None
            if isinstance(f, ast.Name) and f.id in aliases:
                called = aliases[f.id]
            elif _getattr_write(f, writes):
                called = _getattr_write(f, writes)
            if called:
                judge(node, op, called)
        if isinstance(node, ast.Attribute) and node.attr in writes:
            wrapper = isinstance(node.value, ast.Name) and node.value.id in ours \
                and node.attr in wrappers
            if not wrapper:
                # Any reference, called or not: an alias of the bound method
                # is the same write (N-1 b).
                judge(node, op, node.attr)
        for child in ast.iter_child_nodes(node):
            walk(child, op, aliases)

    walk(tree, None, {})


def scan_tree(root: Path, writes: frozenset[str]) -> Scan:
    out, wrappers = Scan(), _wrapper_names()
    for path in sorted(root.rglob("*.py")):
        scan_source(path.read_text(encoding="utf-8"), str(path.relative_to(ROOT)), writes, out,
                    wrappers)
    return out


def documented_operations(text: str) -> set[str]:
    return set(re.findall(r"^## Effect `([a-z_]+)`", text, flags=re.M))


# ── against the production code ─────────────────────────────────────────────

def test_every_pinned_method_is_classified():
    """N-1 (a): a public method the pinned client gains is neither a known
    read nor a known write until someone classifies it here. (The scanner
    already treats it as a write: fail closed.)"""
    unclassified = sorted(n for n in _pinned_public_methods()
                          if not _is_read(n) and n not in _KNOWN_WRITES)
    assert unclassified == [], f"classify these pinned methods: {unclassified}"
    assert set(_READ_ALLOWLIST) <= _pinned_public_methods() | {"resume_login"}
    assert all(why for why in _READ_ALLOWLIST.values())
    stale = sorted(_KNOWN_WRITES - _pinned_public_methods())
    assert stale == [], f"no longer in the pinned client: {stale}"
    for raw in ("connectapi", "connectwebproxy", "query_garmin_graphql", "request_report"):
        assert raw in provider_write_methods(), raw


def test_every_expected_operation_is_a_write_and_a_documented_effect():
    writes = provider_write_methods()
    assert set(EXPECTED_OP) <= writes
    assert set(EXPECTED_OP.values()) == {"upload", "schedule", "unschedule",
                                         "device_push_request"}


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
                     "upload_workout", "connectapi"})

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
    # R3 re-review N-1 (d): the reviewer's four shapes, and an unmapped write.
    "raw-connectapi": """
        def place(client):
            client.connectapi("/workout-service/schedule/1", method="POST", json={})
    """,
    "garth-post": """
        def place(client):
            client.garth.post("connectapi", "/workout-service/schedule/1", json={})
    """,
    "attribute-alias": """
        def place(client):
            send = client.schedule_workout
            return send(1, "2026-01-01")
    """,
    "wrong-operation": """
        def place(client):
            with effect("device_push_request", {}):
                client.schedule_workout(1, "2026-01-01")
    """,
    "unmapped-write-inside-an-effect": """
        def place(client):
            with effect("schedule", {}):
                client.delete_workout(7)
    """,
    "session-verb": """
        def place(client):
            with effect("schedule", {}):
                client.session.post("https://example.invalid/x")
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


@pytest.mark.parametrize("name", ["frobnicate_workout", "connect_everything", "workout"])
def test_an_unknown_provider_method_defaults_to_a_write(monkeypatch, name):
    """R3 final review L-3: the classification fails closed - a pinned method
    that is neither a read pattern nor on the read allowlist is a write, even
    when no one has listed it in _KNOWN_WRITES."""
    real = _pinned_public_methods()
    monkeypatch.setattr(sys.modules[__name__], "_pinned_public_methods", lambda: set(real) | {name})
    assert not _is_read(name)
    assert name in provider_write_methods()
