"""Deterministic Uypocode v6.1 AST evaluator for Uypocessor.

Supports v6.0 constructs (Dictionaries, Structures, Relations, Functions,
strict lexical scoping, Snapshots/Diff/Restore, Transaction rollback, effect
checking, Stall vs. Productive_Stall immunity) plus v6.1 imprecision primitives
(Approx, Range, Spread, Band, and deferred Sketch with .Crystallize()).
"""

from __future__ import annotations

import argparse
import copy
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import count
import hashlib
import json
import math
import string
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping, Sequence

if TYPE_CHECKING:
    from uypocessor.relation_discovery import Discovery

# Support direct execution as `python uypocessor/evaluator.py --selftest`
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from uypocessor.constraint_solver import problem_from_uypo, result_to_uypo_record, solve_constraints
from uypocessor.invariant_engine import InvariantEngine, InvariantRule, violation_to_stall
from uypocessor.relation_resolver import RelationResolver, Resolution
from uypocessor.uypo_parser import (
    ASTNode,
    ApproxExpr,
    AssignStmt,
    AttrAccess,
    BinaryOp,
    BindStmt,
    Block,
    BoolLit,
    BreakStmt,
    CallExpr,
    DictionaryDecl,
    FieldDecl,
    FunctionDecl,
    IfExpr,
    ImportStmt,
    IndexAccess,
    ListLit,
    Modifier,
    MustStmt,
    NullLit,
    NumberLit,
    Param,
    Program,
    RangeExpr,
    RecordLit,
    RefExpr,
    RelationDecl,
    ReturnStmt,
    SketchDecl,
    SketchLit,
    SkipStmt,
    SpreadExpr,
    StringLit,
    StructureDecl,
    TrailingBlockExpr,
    TransactionExpr,
    TryExpr,
    UnaryOp,
    UypoParser,
    VarRef,
    WhenExpr,
    WhenPatternAtom,
    WhileExpr,
)


# ----------------------------------------------------------------------
# Internal Control-Flow Signals
# ----------------------------------------------------------------------


_id_stream = ContextVar("uypo_id_stream", default=None)


@contextmanager
def stable_ids(seed: str):
    """Each committed program replays the same allocation sequence, including snapshots."""
    token = _id_stream.set((uuid.UUID(seed), count()))
    try:
        yield
    finally:
        _id_stream.reset(token)


def _new_id():
    stream = _id_stream.get()
    if stream is None:
        return uuid.uuid4().hex
    namespace, counter = stream
    return uuid.uuid5(namespace, str(next(counter))).hex


class _ReturnSignal(Exception):
    def __init__(self, value: Any) -> None:
        super().__init__()
        self.value = value


class _BreakSignal(Exception):
    def __init__(self, value: Any = None) -> None:
        super().__init__()
        self.value = value


class _SkipSignal(Exception):
    pass


class _StallSignal(Exception):
    def __init__(self, stall: UypoStall) -> None:
        super().__init__(stall.reason)
        self.stall = stall


# ----------------------------------------------------------------------
# Epistemic, Imprecision & Runtime Value Types
# ----------------------------------------------------------------------


@dataclass
class UypoStall:
    reason: str
    source: str = "Evaluator"
    detail: str = ""
    resume_hint: str = ""
    record_id: str = field(default_factory=lambda: f"stl-{_new_id()}")
    # Host-only. Keep the v6 value, equality and serialized stall unchanged.
    resolution: Resolution | None = field(default=None, repr=False, compare=False)
    discovery: Discovery | None = field(default=None, repr=False, compare=False)
    violation: Any = field(default=None, repr=False, compare=False)

    def to_plain(self) -> dict[str, Any]:
        out = {
            "__uypo__": "Stall",
            "record_id": self.record_id,
            "reason": self.reason,
            "source": self.source,
            "detail": self.detail,
            "resume_hint": self.resume_hint,
        }
        if self.violation is not None:
            out["violation"] = self.violation.to_dict()
        return out


@dataclass
class UypoProductiveStall:
    reason: str
    yield_note: str = ""
    record_id: str = field(default_factory=lambda: f"pstl-{_new_id()}")

    def to_plain(self) -> dict[str, Any]:
        return {
            "__uypo__": "Productive_Stall",
            "record_id": self.record_id,
            "Reason": self.reason,
            "Yield": self.yield_note,
        }


@dataclass
class UypoSemanticProposal:
    content: Any
    confidence: float | str = 0.0
    rationale: str = ""
    record_id: str = field(default_factory=lambda: f"prop-{_new_id()}")
    source_text: str = ""

    def to_plain(self) -> dict[str, Any]:
        return {
            "__uypo__": "Semantic_Proposal",
            **({"source_text": self.source_text} if self.source_text else {}),
            "record_id": self.record_id,
            "content": to_plain_data(self.content),
            "confidence": self.confidence,
            "rationale": self.rationale,
        }


@dataclass(frozen=True)
class UypoApprox:
    """v6.1 bounded numeric interval representing `~x`, `a..b`, or `c +- s`."""

    low: float
    high: float
    center: float
    spread: float

    @classmethod
    def from_range(cls, lo: float, hi: float) -> UypoApprox:
        if lo > hi:
            lo, hi = hi, lo
        center = (lo + hi) / 2.0
        spread = (hi - lo) / 2.0
        return cls(low=lo, high=hi, center=center, spread=spread)

    @classmethod
    def from_spread(cls, center: float, spread: float) -> UypoApprox:
        s = abs(spread)
        return cls(low=center - s, high=center + s, center=center, spread=s)

    @classmethod
    def from_approx(cls, value: float, rel_spread: float = 0.10) -> UypoApprox:
        s = abs(value) * rel_spread if value != 0 else 0.1
        return cls.from_spread(value, s)

    def to_plain(self) -> dict[str, Any]:
        return {
            "__uypo__": "Approx",
            "low": self.low,
            "high": self.high,
            "center": self.center,
            "spread": self.spread,
        }


@dataclass(frozen=True)
class UypoBand:
    """v6.1 named qualitative gradient: `Band("Dim", Low = 0.1, High = 0.35)`."""

    label: str
    low: float
    high: float

    @property
    def center(self) -> float:
        return (self.low + self.high) / 2.0

    def to_plain(self) -> dict[str, Any]:
        return {
            "__uypo__": "Band",
            "label": self.label,
            "low": self.low,
            "high": self.high,
        }


@dataclass
class UypoSketch:
    """v6.1 deferred loose object; missing fields evaluate to Null."""

    name: str
    fields: dict[str, Any]
    docstring: str | None = None
    sketch_id: str = field(default_factory=lambda: f"sk-{_new_id()}")
    created_frame_depth: int = field(default=0, repr=False, compare=False)

    def to_plain(self) -> dict[str, Any]:
        return {
            "__uypo__": "Sketch",
            "sketch_id": self.sketch_id,
            "name": self.name,
            "fields": {k: to_plain_data(v) for k, v in self.fields.items()},
        }


@dataclass
class UypoRecord:
    """Immutable value-semantic named tuple `(A = 1, B = "x")`."""

    fields: dict[str, Any]

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, UypoRecord):
            return False
        if set(self.fields.keys()) != set(other.fields.keys()):
            return False
        return all(uypo_equals(self.fields[k], other.fields[k]) for k in self.fields)

    def to_plain(self) -> dict[str, Any]:
        return {k: to_plain_data(v) for k, v in self.fields.items()}


@dataclass(frozen=True)
class UypoReference:
    target_path: tuple[str, ...]

    @property
    def path_str(self) -> str:
        return ".".join(self.target_path)

    def to_plain(self) -> dict[str, Any]:
        return {"__uypo__": "Reference", "target": self.path_str}


@dataclass
class UypoLogic:
    block: Block
    env: Env
    resolver: RelationResolver = field(default_factory=RelationResolver, compare=False, repr=False)

    def to_plain(self) -> dict[str, Any]:
        return {"__uypo__": "Logic", "statements": len(self.block.statements)}


@dataclass(frozen=True)
class UypoSnapshot:
    snapshot_id: str
    instance_id: str
    structure_name: str
    schema_version: str
    label: str
    fields: dict[str, Any]
    checksum: str

    def to_plain(self) -> dict[str, Any]:
        return {
            "__uypo__": "Snapshot",
            "snapshot_id": self.snapshot_id,
            "instance_id": self.instance_id,
            "structure_name": self.structure_name,
            "schema_version": self.schema_version,
            "label": self.label,
            "checksum": self.checksum,
        }


# ----------------------------------------------------------------------
# Lexical Scopes, Declarations, Modules & Instances
# ----------------------------------------------------------------------


class Env:
    """Lexically scoped variable environment with snapshot/rollback support."""

    def __init__(self, parent: Env | None = None, *, label: str = "", frame_depth: int = 0) -> None:
        self.parent = parent
        self.label = label
        self.frame_depth = frame_depth
        self.bindings: dict[str, Any] = {}

    def declare(self, name: str, value: Any) -> None:
        self.bindings[name] = value

    def locate(self, name: str) -> Env | None:
        cur: Env | None = self
        while cur is not None:
            if name in cur.bindings:
                return cur
            cur = cur.parent
        return None

    def lookup(self, name: str) -> tuple[bool, Any]:
        owner = self.locate(name)
        if owner is not None:
            return True, owner.bindings[name]
        return False, None

    def assign(self, name: str, value: Any) -> bool:
        owner = self.locate(name)
        if owner is not None:
            owner.bindings[name] = value
            return True
        return False

    def snapshot_chain(self) -> list[tuple[Env, dict[str, Any]]]:
        chain: list[tuple[Env, dict[str, Any]]] = []
        cur: Env | None = self
        while cur is not None:
            chain.append((cur, dict(cur.bindings)))
            cur = cur.parent
        return chain


@dataclass
class StructureDef:
    name: str
    module_name: str
    qualified_name: str
    decl: StructureDecl
    env: Env
    schema_version: str = "1.0.0"
    parent_name: str | None = None
    extensible: bool = False
    read_only: bool = False
    abstract: bool = False
    mode: str = "Guided"
    fields: dict[str, FieldDecl] = field(default_factory=dict)


@dataclass
class FunctionDef:
    name: str
    module_name: str
    qualified_name: str
    decl: FunctionDecl
    env: Env
    effects: tuple[str, ...] = ("Pure",)
    external_caps: tuple[str, ...] = ()


@dataclass
class RelationDef:
    target_type: str
    name: str
    module_name: str
    decl: RelationDecl
    env: Env
    effects: tuple[str, ...] = ("Pure",)
    external_caps: tuple[str, ...] = ()


@dataclass
class UypoModule:
    name: str
    version: str
    language: str
    mode: str
    docstring: str | None
    depends: tuple[str, ...]
    requires: tuple[str, ...]
    exports: tuple[str, ...]
    boundary: dict[str, Any]
    env: Env
    structures: dict[str, StructureDef] = field(default_factory=dict)
    functions: dict[str, FunctionDef] = field(default_factory=dict)
    relations: list[RelationDef] = field(default_factory=list)

    def allows_external_access(self, symbol: str) -> bool:
        return symbol in self.exports


@dataclass
class UypoInstance:
    instance_id: str
    struct_def: StructureDef
    fields: dict[str, Any]
    created_frame_depth: int = 0

    def checksum(self) -> str:
        raw = json.dumps(
            {
                "structure": self.struct_def.qualified_name,
                "version": self.struct_def.schema_version,
                "fields": to_plain_data(self.fields),
            },
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def to_plain(self, *, _seen: set[str] | None = None) -> dict[str, Any]:
        seen = set() if _seen is None else set(_seen)
        if self.instance_id in seen:
            return {
                "__uypo__": "InstanceRef",
                "instance_id": self.instance_id,
                "structure": self.struct_def.qualified_name,
            }
        seen.add(self.instance_id)
        out = {k: to_plain_data(v, _seen=seen) for k, v in self.fields.items()}
        out["__uypo__"] = "Instance"
        out["__structure__"] = self.struct_def.qualified_name
        out["__instance_id__"] = self.instance_id
        return out


@dataclass(frozen=True)
class BoundMethod:
    receiver: Any
    name: str


@dataclass(frozen=True)
class BuiltinCallable:
    name: str
    fn: Callable[[list[Any], dict[str, Any]], Any]


# ----------------------------------------------------------------------
# Host Bridge & Live Workspace State
# ----------------------------------------------------------------------


@dataclass
class HostBridge:
    """Allowlisted Host capability boundary (`Host.Emit`, `Host.Invoke_Tool`, etc.)."""

    profile: str = "Local_Microkernel"
    granted_capabilities: set[str] = field(default_factory=lambda: {"Emit"})
    tool_handlers: dict[str, Callable[[dict[str, Any]], Any]] = field(default_factory=dict)
    emit_sink: Callable[[Any], None] | None = None
    emitted: list[Any] = field(default_factory=list)

    def has_capability(self, cap: str) -> bool:
        return cap in self.granted_capabilities


@dataclass
class WorkspaceState:
    """Authoritative Registry + Workspace container inspectable by the Observatory."""

    root_env: Env = field(default_factory=lambda: Env(label="workspace"))
    modules: dict[str, UypoModule] = field(default_factory=dict)
    structures: dict[str, StructureDef] = field(default_factory=dict)
    relations: dict[tuple[str, str], RelationDef] = field(default_factory=dict)
    instances: dict[str, UypoInstance] = field(default_factory=dict)
    snapshots: dict[str, UypoSnapshot] = field(default_factory=dict)
    stalls: list[UypoStall] = field(default_factory=list)
    productive_stalls: list[UypoProductiveStall] = field(default_factory=list)
    proposals: list[UypoSemanticProposal] = field(default_factory=list)
    host: HostBridge = field(default_factory=HostBridge)
    invariant_engine: InvariantEngine = field(default_factory=InvariantEngine)
    event_sink: Callable[[str, dict[str, Any]], None] | None = None

    def emit_event(self, event_type: str, payload: dict[str, Any]) -> None:
        if self.event_sink is not None:
            self.event_sink(event_type, payload)

    def register_structure(self, sdef: StructureDef) -> None:
        self.structures[sdef.qualified_name] = sdef
        if sdef.module_name == "__workspace__":
            self.structures[sdef.name] = sdef

    def register_relation(self, rdef: RelationDef) -> None:
        self.relations[(rdef.target_type, rdef.name)] = rdef

    def resolve_structure(self, name: str, module_name: str | None = None) -> StructureDef | None:
        if module_name:
            qual = f"{module_name}.{name}"
            if qual in self.structures:
                return self.structures[qual]
        return self.structures.get(name)

    def resolve_relation(self, sdef: StructureDef, rel_name: str) -> RelationDef | None:
        cur: StructureDef | None = sdef
        visited: set[str] = set()
        while cur is not None and cur.qualified_name not in visited:
            visited.add(cur.qualified_name)
            hit = self.relations.get((cur.qualified_name, rel_name))
            if hit is not None:
                return hit
            hit_short = self.relations.get((cur.name, rel_name))
            if hit_short is not None:
                return hit_short
            if cur.parent_name:
                cur = self.resolve_structure(cur.parent_name, cur.module_name)
            else:
                cur = None
        return None


# ----------------------------------------------------------------------
# Value Equality, Serialization & Snapshot Helpers
# ----------------------------------------------------------------------


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def uypo_equals(a: Any, b: Any) -> bool:
    """Strict Uypocode equality (distinguishes Boolean from Number; identity for Instances)."""
    if a is b:
        return True
    if a is None or b is None:
        return a is b
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a is b
    if _is_number(a) and _is_number(b):
        return a == b
    if isinstance(a, UypoInstance) or isinstance(b, UypoInstance):
        return (
            isinstance(a, UypoInstance)
            and isinstance(b, UypoInstance)
            and a.instance_id == b.instance_id
        )
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(uypo_equals(x, y) for x, y in zip(a, b))
    if isinstance(a, UypoRecord) and isinstance(b, UypoRecord):
        return a == b
    if isinstance(a, UypoReference) and isinstance(b, UypoReference):
        return a.target_path == b.target_path
    if isinstance(a, UypoBand) and isinstance(b, UypoBand):
        return a.label == b.label and a.low == b.low and a.high == b.high
    if isinstance(a, UypoStall) and isinstance(b, UypoStall):
        return a.reason == b.reason and a.detail == b.detail and a.source == b.source
    if isinstance(a, UypoProductiveStall) and isinstance(b, UypoProductiveStall):
        return a.reason == b.reason and a.yield_note == b.yield_note
    return type(a) is type(b) and a == b


def _snapshot_encode(
    val: Any,
    scopes: dict[Env, dict[str, Any]] | None = None,
    sketches: dict[int, tuple[UypoSketch, dict[str, Any]]] | None = None,
) -> Any:
    """Copy fields, retaining instance handles and transaction-local closure/sketch identity."""
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(
        val,
        (UypoModule, StructureDef, FunctionDef, RelationDef, WorkspaceState, HostBridge),
    ):
        return val
    if isinstance(val, UypoLogic) and scopes is not None:
        # A copied closure would read a detached workspace after rollback.
        # Save captured bindings once, including scopes outside the caller's chain.
        scope: Env | None = val.env
        while scope is not None and scope not in scopes:
            scopes[scope] = dict(scope.bindings)
            scope = scope.parent
        return val
    if isinstance(val, list):
        return [_snapshot_encode(x, scopes, sketches) for x in val]
    if isinstance(val, UypoRecord):
        return UypoRecord({k: _snapshot_encode(v, scopes, sketches) for k, v in val.fields.items()})
    if isinstance(val, UypoSketch):
        if sketches is not None:
            key = id(val)
            if key not in sketches:
                saved_fields: dict[str, Any] = {}
                sketches[key] = (val, saved_fields)
                for k, v in val.fields.items():
                    saved_fields[k] = _snapshot_encode(v, scopes, sketches)
            return val
        return UypoSketch(
            name=val.name,
            fields={k: _snapshot_encode(v, scopes, sketches) for k, v in val.fields.items()},
            docstring=val.docstring,
            sketch_id=val.sketch_id,
            created_frame_depth=val.created_frame_depth,
        )
    if isinstance(val, UypoInstance):
        return val
    return copy.deepcopy(val)


def _scan_tx_handles(
    val: Any,
    scopes: dict[Env, dict[str, Any]],
    sketches: dict[int, tuple[UypoSketch, dict[str, Any]]],
    seen: set[int],
) -> None:
    """Capture closure scopes and sketch fields reachable from transaction roots."""
    if val is None or isinstance(val, (bool, int, float, str)):
        return
    obj_id = id(val)
    if obj_id in seen:
        return
    seen.add(obj_id)
    if isinstance(val, UypoLogic):
        scope: Env | None = val.env
        while scope is not None and scope not in scopes:
            saved = dict(scope.bindings)
            scopes[scope] = saved
            for bound_val in saved.values():
                _scan_tx_handles(bound_val, scopes, sketches, seen)
            scope = scope.parent
        return
    if isinstance(val, UypoSketch):
        if obj_id not in sketches:
            saved_fields: dict[str, Any] = {}
            sketches[obj_id] = (val, saved_fields)
            for k, v in val.fields.items():
                saved_fields[k] = _snapshot_encode(v, scopes, sketches)
                _scan_tx_handles(v, scopes, sketches, seen)
        return
    if isinstance(val, list):
        for item in val:
            _scan_tx_handles(item, scopes, sketches, seen)
    elif isinstance(val, UypoRecord):
        for item in val.fields.values():
            _scan_tx_handles(item, scopes, sketches, seen)
    elif isinstance(val, UypoInstance):
        for item in val.fields.values():
            _scan_tx_handles(item, scopes, sketches, seen)


def to_plain_data(val: Any, *, _seen: set[str] | None = None) -> Any:
    """Convert any Uypocode runtime value into JSON-friendly Python dicts/lists."""
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, (list, tuple)):
        return [to_plain_data(x, _seen=_seen) for x in val]
    if isinstance(val, UypoInstance):
        return val.to_plain(_seen=_seen)
    if isinstance(
        val,
        (
            UypoRecord,
            UypoStall,
            UypoProductiveStall,
            UypoSemanticProposal,
            UypoApprox,
            UypoBand,
            UypoSketch,
            UypoSnapshot,
            UypoReference,
            UypoLogic,
        ),
    ):
        return val.to_plain()
    if isinstance(val, UypoModule):
        return {"__uypo__": "Module", "name": val.name, "version": val.version}
    if isinstance(val, StructureDef):
        return {"__uypo__": "Structure", "name": val.qualified_name}
    if isinstance(val, FunctionDef):
        return {"__uypo__": "Function", "name": val.qualified_name}
    if isinstance(val, RelationDef):
        return {"__uypo__": "Relation", "name": f"{val.target_type}.{val.name}"}
    if isinstance(val, BoundMethod):
        return {"__uypo__": "Method", "name": val.name}
    if isinstance(val, BuiltinCallable):
        return {"__uypo__": "Builtin", "name": val.name}
    if isinstance(val, (WorkspaceState, HostBridge)):
        return {"__uypo__": type(val).__name__}
    if isinstance(val, dict):
        return {str(k): to_plain_data(v, _seen=_seen) for k, v in val.items()}
    return str(val)


# ----------------------------------------------------------------------
# Uypocode v6.1 Evaluator
# ----------------------------------------------------------------------


class UypoEvaluator:
    """Deterministic Uypocode v6.1 AST interpreter."""

    def __init__(
        self,
        workspace: WorkspaceState | None = None,
        *,
        parser: UypoParser | None = None,
        import_resolver: Callable[[ImportStmt, Env], Any] | None = None,
        max_steps: int = 50_000,
        resolver: RelationResolver | None = None,
    ) -> None:
        self.workspace = workspace or WorkspaceState()
        self.parser = parser or UypoParser()
        self.import_resolver = import_resolver
        self.max_steps = max_steps
        self.resolver = resolver or RelationResolver()

        self._steps: int = 0
        self._frame_depth: int = 0
        self._frame_seq: int = 0
        self._in_transaction: bool = False
        self._tx_depth: int = 0
        self._checking_invariants: bool = False
        self._top_level_rollback: Callable[[], None] | None = None
        self._effect_stack: list[tuple[str, int]] = [("Write", 0)]
        self._current_module_name: str = "__workspace__"
        self._builtins: dict[str, Any] = self._build_builtins()

    # ------------------------------------------------------------------
    # Public Entry Points
    # ------------------------------------------------------------------

    def eval_source(
        self,
        source: str,
        *,
        mode: str = "Guided",
        env: Env | None = None,
        source_name: str = "<eval>",
    ) -> Any:
        """Parse and evaluate Uypocode source text; returns value or UypoStall."""
        parsed = self.parser.parse(source, mode=mode, source_name=source_name)
        if not parsed.ok or parsed.program is None:
            ps = parsed.stall
            stall = UypoStall(
                reason=ps.reason if ps else "Syntax_Error",
                source="Parser",
                detail=ps.detail if ps else "Parse failed",
                resume_hint=ps.resume_hint if ps else "",
            )
            self.workspace.stalls.append(stall)
            return stall
        return self.eval_program(parsed.program, env=env)

    def eval_program(
        self,
        program: Program,
        *,
        env: Env | None = None,
        module_name: str = "__workspace__",
        reset_steps: bool = True,
    ) -> Any:
        """Execute a parsed Program AST."""
        if reset_steps:
            self._steps = 0
        target_env = env if env is not None else self.workspace.root_env
        prev_mod = self._current_module_name
        self._current_module_name = module_name
        last_val: Any = None
        active_dict_module: UypoModule | None = None

        inv_engine = self.workspace.invariant_engine
        manage_top_invariants = (
            module_name == "__workspace__"
            and env is None
            and self._tx_depth == 0
            and not self._checking_invariants
        )
        top_rollback: Callable[[], None] | None = None
        top_baselines: dict[str, Any] | None = None
        prev_top_rb = self._top_level_rollback
        if manage_top_invariants:
            if inv_engine.has_commit_rules():
                top_rollback = self._begin_atomic_snapshot(target_env)
            top_baselines = inv_engine.push_baselines(self)
            self._top_level_rollback = top_rollback

        try:
            for stmt in program.statements:
                if isinstance(stmt, DictionaryDecl):
                    active_dict_module = self._eval_dictionary_decl(stmt, target_env)
                    last_val = active_dict_module
                    continue
                if active_dict_module is not None and isinstance(
                    stmt, (StructureDecl, RelationDecl, FunctionDecl)
                ):
                    self._current_module_name = active_dict_module.name
                    last_val = self._eval_stmt(stmt, active_dict_module.env, attach_module=active_dict_module)
                    self._current_module_name = module_name
                    continue
                last_val = self._eval_stmt(stmt, target_env)
                if isinstance(last_val, UypoStall) and not isinstance(stmt, (BindStmt, AssignStmt)):
                    if manage_top_invariants and self._top_level_rollback is not None:
                        self._top_level_rollback()
                    return last_val
            if manage_top_invariants and inv_engine.has_commit_rules():
                violations = inv_engine.check_commit_invariants(
                    self, baselines=top_baselines, operation="Program_Commit"
                )
                if violations:
                    if self._top_level_rollback is not None:
                        self._top_level_rollback()
                    stall = violation_to_stall(violations[0])
                    self.workspace.stalls.append(stall)
                    return stall
        except _StallSignal as sig:
            if manage_top_invariants and self._top_level_rollback is not None:
                self._top_level_rollback()
            self.workspace.stalls.append(sig.stall)
            return sig.stall
        except _ReturnSignal as sig:
            if manage_top_invariants and inv_engine.has_commit_rules() and not isinstance(sig.value, UypoStall):
                violations = inv_engine.check_commit_invariants(
                    self, baselines=top_baselines, operation="Program_Commit"
                )
                if violations:
                    if self._top_level_rollback is not None:
                        self._top_level_rollback()
                    stall = violation_to_stall(violations[0])
                    self.workspace.stalls.append(stall)
                    return stall
            return sig.value
        except (_BreakSignal, _SkipSignal):
            if manage_top_invariants and self._top_level_rollback is not None:
                self._top_level_rollback()
            return UypoStall("Invalid_Control_Flow", "Evaluator", "Break and Skip require a loop.")
        finally:
            if manage_top_invariants:
                inv_engine.pop_baselines()
                self._top_level_rollback = prev_top_rb
            self._current_module_name = prev_mod
        return last_val

    def call_callable(
        self,
        target: Any,
        pos_args: Sequence[Any] = (),
        named_args: Mapping[str, Any] | None = None,
        *,
        reset_steps: bool = True,
    ) -> Any:
        """Invoke a Uypocode FunctionDef, BoundMethod, or Builtin from Python."""
        if reset_steps:
            self._steps = 0
        try:
            return self._invoke_resolved(
                target, list(pos_args), dict(named_args or {}), {}, self.workspace.root_env
            )
        except _StallSignal as sig:
            self.workspace.stalls.append(sig.stall)
            return sig.stall

    # ------------------------------------------------------------------
    # Built-Ins
    # ------------------------------------------------------------------

    def _build_builtins(self) -> dict[str, Any]:
        return {
            "Stall": BuiltinCallable("Stall", self._builtin_stall),
            "Productive_Stall": BuiltinCallable("Productive_Stall", self._builtin_productive_stall),
            "Semantic_Proposal": BuiltinCallable("Semantic_Proposal", self._builtin_semantic_proposal),
            "Approx": BuiltinCallable("Approx", self._builtin_approx),
            "Band": BuiltinCallable("Band", self._builtin_band),
            "Format": BuiltinCallable("Format", self._builtin_format),
            "Min": BuiltinCallable("Min", self._builtin_min),
            "Max": BuiltinCallable("Max", self._builtin_max),
            "Abs": BuiltinCallable("Abs", self._builtin_abs),
            "Round": BuiltinCallable("Round", self._builtin_round),
            "Len": BuiltinCallable("Len", self._builtin_len),
            "Str": BuiltinCallable("Str", self._builtin_str),
            "Num": BuiltinCallable("Num", self._builtin_num),
            "Type_Of": BuiltinCallable("Type_Of", self._builtin_type_of),
            "Host": self.workspace.host,
            "Workspace": self.workspace,
        }

    def _builtin_stall(self, pos: list[Any], named: dict[str, Any]) -> UypoStall:
        reason = str(named.get("Reason", pos[0] if len(pos) > 0 else "Stall"))
        source = str(named.get("Source", pos[1] if len(pos) > 1 else self._current_module_name))
        detail = str(named.get("Detail", pos[2] if len(pos) > 2 else ""))
        hint = str(named.get("Resume_Hint", pos[3] if len(pos) > 3 else ""))
        stall = UypoStall(reason=reason, source=source, detail=detail, resume_hint=hint)
        self.workspace.stalls.append(stall)
        return stall

    def _builtin_productive_stall(self, pos: list[Any], named: dict[str, Any]) -> UypoProductiveStall:
        reason = str(named.get("Reason", pos[0] if len(pos) > 0 else "Open_Boundary"))
        yield_note = str(named.get("Yield", pos[1] if len(pos) > 1 else ""))
        ps = UypoProductiveStall(reason=reason, yield_note=yield_note)
        self.workspace.productive_stalls.append(ps)
        return ps

    def _require_number(self, val: Any, source: str) -> int | float:
        if not _is_number(val) or not math.isfinite(val):
            raise _StallSignal(UypoStall("Type_Error", source, f"{source} requires a finite Number."))
        return val

    def _require_int(self, val: Any, source: str) -> int:
        if not _is_number(val) or not math.isfinite(val) or int(val) != val:
            raise _StallSignal(UypoStall("Type_Error", source, f"{source} requires an integer Number."))
        return int(val)

    def _require_orderable(self, items: Sequence[Any], source: str) -> Sequence[Any]:
        if not items:
            raise _StallSignal(UypoStall("Invalid_Arguments", source, f"{source} requires at least one value."))
        if all(_is_number(x) for x in items) or all(isinstance(x, str) for x in items):
            return items
        raise _StallSignal(UypoStall("Type_Error", source, f"{source} requires comparable Numbers or Texts."))

    def _builtin_semantic_proposal(self, pos: list[Any], named: dict[str, Any]) -> UypoSemanticProposal:
        # Older proposal records carry a quoted Candidate and a confidence
        # label. Preserve the label without treating it as an approval score.
        content = named.get("Content", named.get("Candidate", pos[0] if pos else None))
        conf = named.get("Confidence", pos[1] if len(pos) > 1 else 0.0)
        if not (isinstance(conf, str) and conf.lower() in ("low", "medium", "high")):
            conf = float(self._require_number(conf, "Semantic_Proposal"))
        rationale = str(named.get("Rationale", pos[2] if len(pos) > 2 else ""))
        prop = UypoSemanticProposal(content=content, confidence=conf, rationale=rationale,
                                    source_text=str(named.get("Source_Text", "")))
        self.workspace.proposals.append(prop)
        return prop

    def _builtin_approx(self, pos: list[Any], named: dict[str, Any]) -> UypoApprox:
        if "Low" in named and "High" in named:
            lo = float(self._require_number(named["Low"], "Approx"))
            hi = float(self._require_number(named["High"], "Approx"))
            return UypoApprox.from_range(lo, hi)
        if "Center" in named and "Spread" in named:
            center = float(self._require_number(named["Center"], "Approx"))
            spread = float(self._require_number(named["Spread"], "Approx"))
            return UypoApprox.from_spread(center, spread)
        if len(pos) == 2:
            center = float(self._require_number(pos[0], "Approx"))
            spread = float(self._require_number(pos[1], "Approx"))
            return UypoApprox.from_spread(center, spread)
        if len(pos) == 1 and _is_number(pos[0]):
            return UypoApprox.from_approx(float(self._require_number(pos[0], "Approx")))
        raise _StallSignal(
            UypoStall("Invalid_Approx_Args", "Approx", "Expected (Center, Spread), (Low, High), or Number.")
        )

    def _builtin_band(self, pos: list[Any], named: dict[str, Any]) -> UypoBand:
        label = str(named.get("Label", pos[0] if len(pos) > 0 else "Unnamed"))
        if "Low" in named and "High" in named:
            lo = float(self._require_number(named["Low"], "Band"))
            hi = float(self._require_number(named["High"], "Band"))
        elif len(pos) == 2 and isinstance(pos[1], UypoApprox):
            lo, hi = pos[1].low, pos[1].high
        elif len(pos) >= 3:
            lo = float(self._require_number(pos[1], "Band"))
            hi = float(self._require_number(pos[2], "Band"))
        else:
            raise _StallSignal(
                UypoStall("Invalid_Band_Args", "Band", "Band requires Label plus Low and High bounds.")
            )
        if lo > hi:
            lo, hi = hi, lo
        return UypoBand(label=label, low=lo, high=hi)

    def _builtin_format(self, pos: list[Any], named: dict[str, Any]) -> str:
        if not pos:
            return ""
        tpl = str(pos[0])
        args = pos[1:]
        auto_idx = 0
        out: list[str] = []
        try:
            for literal, field_name, format_spec, conversion in string.Formatter().parse(tpl):
                if literal:
                    out.append(literal)
                if field_name is None:
                    continue
                if conversion is not None:
                    return tpl
                if field_name == "":
                    if auto_idx >= len(args):
                        return tpl
                    val = args[auto_idx]
                    auto_idx += 1
                elif field_name.isdigit():
                    idx = int(field_name)
                    if idx < 0 or idx >= len(args):
                        return tpl
                    val = args[idx]
                elif field_name.isidentifier():
                    if field_name not in named:
                        return tpl
                    val = named[field_name]
                else:
                    # Reject attribute/index traversal such as {0.__class__} or {0[key]}.
                    return tpl
                if format_spec:
                    if "{" in format_spec or "}" in format_spec:
                        return tpl
                    if _is_number(val) or isinstance(val, str):
                        out.append(format(val, format_spec))
                    else:
                        out.append(format(self._format_text_val(val), format_spec))
                else:
                    out.append(self._format_text_val(val))
            return "".join(out)
        except Exception:
            return tpl

    def _builtin_min(self, pos: list[Any], _named: dict[str, Any]) -> Any:
        if not pos:
            raise _StallSignal(UypoStall("Invalid_Arguments", "Min", "Min requires at least one value."))
        items = pos[0] if len(pos) == 1 and isinstance(pos[0], list) else pos
        return min(self._require_orderable(items, "Min"))

    def _builtin_max(self, pos: list[Any], _named: dict[str, Any]) -> Any:
        if not pos:
            raise _StallSignal(UypoStall("Invalid_Arguments", "Max", "Max requires at least one value."))
        items = pos[0] if len(pos) == 1 and isinstance(pos[0], list) else pos
        return max(self._require_orderable(items, "Max"))

    def _builtin_abs(self, pos: list[Any], _named: dict[str, Any]) -> Any:
        if len(pos) != 1 or not _is_number(pos[0]):
            raise _StallSignal(UypoStall("Type_Error", "Abs", "Abs requires a Number."))
        return abs(pos[0])

    def _builtin_round(self, pos: list[Any], _named: dict[str, Any]) -> Any:
        if not pos or not _is_number(pos[0]):
            raise _StallSignal(UypoStall("Type_Error", "Round", "Round requires a Number."))
        digits = self._require_int(pos[1], "Round") if len(pos) > 1 else 0
        return round(pos[0], digits) if digits > 0 else round(pos[0])

    def _builtin_len(self, pos: list[Any], _named: dict[str, Any]) -> int:
        if len(pos) != 1:
            raise _StallSignal(UypoStall("Invalid_Arguments", "Len", "Len requires one argument."))
        v = pos[0]
        if isinstance(v, (list, str)):
            return len(v)
        if isinstance(v, (UypoRecord, UypoSketch)):
            return len(v.fields)
        raise _StallSignal(UypoStall("Type_Error", "Len", f"Cannot compute Len of {type(v).__name__}."))

    def _builtin_str(self, pos: list[Any], _named: dict[str, Any]) -> str:
        return "" if not pos else self._format_text_val(pos[0])

    def _builtin_num(self, pos: list[Any], _named: dict[str, Any]) -> int | float:
        if not pos:
            return 0
        try:
            s = str(pos[0]).strip()
            return float(s) if "." in s else int(s)
        except ValueError as exc:
            raise _StallSignal(UypoStall("Type_Error", "Num", f"Cannot convert {pos[0]!r} to Number.")) from exc

    def _builtin_type_of(self, pos: list[Any], _named: dict[str, Any]) -> str:
        return "Null" if not pos else self._value_type_name(pos[0])

    # ------------------------------------------------------------------
    # Step Accounting & Effect Checks
    # ------------------------------------------------------------------

    def _tick_step(self) -> None:
        self._steps += 1
        if self._steps > self.max_steps:
            raise _StallSignal(
                UypoStall(
                    reason="Step_Budget_Exceeded",
                    source="Evaluator",
                    detail=f"Exceeded max execution budget of {self.max_steps} steps.",
                )
            )

    def _require_live(self, inst: UypoInstance) -> None:
        if inst.instance_id not in self.workspace.instances:
            raise _StallSignal(UypoStall("Deleted_Instance", inst.struct_def.qualified_name, inst.instance_id))

    def _current_frame_id(self) -> int:
        return self._effect_stack[-1][1]

    def _check_effect_writable(self, created_frame: int, target_desc: str) -> None:
        for cur_effect, effect_frame in reversed(self._effect_stack):
            if cur_effect in ("Pure", "Read") and created_frame < effect_frame:
                raise _StallSignal(
                    UypoStall(
                        reason="Effect_Violation",
                        source="Evaluator",
                        detail=f"Cannot mutate pre-existing {target_desc} inside :{cur_effect} scope.",
                    )
                )

    def _check_instance_writable(self, inst: UypoInstance, attr: str) -> None:
        self._require_live(inst)
        if inst.struct_def.read_only:
            raise _StallSignal(
                UypoStall(
                    reason="Read_Only_Mutation",
                    source="Evaluator",
                    detail=f"Cannot mutate '{attr}' on Read_Only structure '{inst.struct_def.qualified_name}'.",
                )
            )
        self._check_effect_writable(inst.created_frame_depth, f"'{inst.struct_def.name}.{attr}'")

    def _check_external_allowed(self, capability: str, source: str) -> None:
        if self._in_transaction:
            raise _StallSignal(
                UypoStall(
                    reason="External_In_Transaction",
                    source=source,
                    detail=f"External capability '{capability}' is forbidden inside a Transaction block.",
                )
            )
        if not self.workspace.host.has_capability(capability):
            raise _StallSignal(
                UypoStall(
                    reason="Missing_Capability",
                    source=source,
                    detail=f"Host does not grant capability '{capability}'.",
                )
            )

    # ------------------------------------------------------------------
    # Statement & Declaration Evaluation
    # ------------------------------------------------------------------

    def _eval_stmt(
        self,
        node: ASTNode,
        env: Env,
        *,
        attach_module: UypoModule | None = None,
    ) -> Any:
        self._tick_step()

        if isinstance(node, ImportStmt):
            return self._eval_import(node, env)
        if isinstance(node, DictionaryDecl):
            return self._eval_dictionary_decl(node, env)
        if isinstance(node, StructureDecl):
            return self._eval_structure_decl(node, env, attach_module=attach_module)
        if isinstance(node, FunctionDecl):
            return self._eval_function_decl(node, env, attach_module=attach_module)
        if isinstance(node, RelationDecl):
            return self._eval_relation_decl(node, env, attach_module=attach_module)

        if isinstance(node, SketchDecl):
            fields = {k: self._eval_expr(v, env) for k, v in node.fields}
            sk = UypoSketch(
                name=node.name,
                fields=fields,
                docstring=node.docstring,
                created_frame_depth=self._current_frame_id(),
            )
            env.declare(node.name, sk)
            return sk

        if isinstance(node, BindStmt):
            val = self._eval_expr(node.value, env)
            env.declare(node.name, val)
            return val

        if isinstance(node, AssignStmt):
            return self._eval_assign(node, env)

        if isinstance(node, MustStmt):
            cond = self._eval_expr(node.condition, env)
            self._assert_bool_or_propagate(cond, "Must")
            if not cond:
                reason = "Assertion_Failed"
                detail = ""
                if node.else_expr is not None:
                    err_val = self._eval_expr(node.else_expr, env)
                    if isinstance(err_val, UypoStall):
                        raise _StallSignal(err_val)
                    reason = str(err_val)
                    detail = reason
                raise _StallSignal(UypoStall(reason=reason, source=self._current_module_name, detail=detail))
            return True

        if isinstance(node, ReturnStmt):
            val = self._eval_expr(node.value, env) if node.value is not None else None
            raise _ReturnSignal(val)
        if isinstance(node, BreakStmt):
            val = self._eval_expr(node.value, env) if node.value is not None else None
            raise _BreakSignal(val)
        if isinstance(node, SkipStmt):
            raise _SkipSignal()

        return self._eval_expr(node, env)

    def _eval_import(self, stmt: ImportStmt, env: Env) -> Any:
        if self.import_resolver is not None:
            return self.import_resolver(stmt, env)

        mod_name = ".".join(stmt.module_path)
        mod = self.workspace.modules.get(mod_name)
        if mod is None:
            raise _StallSignal(
                UypoStall("Missing_Module", "Import", f"Module '{mod_name}' is not loaded in Registry.")
            )
        if stmt.version is not None and mod.version != stmt.version:
            raise _StallSignal(
                UypoStall(
                    "Version_Mismatch",
                    "Import",
                    f"Requested {mod_name}@\"{stmt.version}\", but loaded version is \"{mod.version}\".",
                )
            )
        self._bind_imported_module(stmt, mod, env)
        return mod

    def _bind_imported_module(self, stmt: ImportStmt, mod: UypoModule, env: Env) -> None:
        bindings = {}
        if stmt.selective:
            for sym in stmt.selective:
                if not mod.allows_external_access(sym):
                    raise _StallSignal(
                        UypoStall("Private_Symbol", "Import", f"Symbol '{sym}' is not exported by '{mod.name}'.")
                    )
                found, val = mod.env.lookup(sym)
                if not found:
                    raise _StallSignal(
                        UypoStall("Unknown_Export", "Import", f"Module '{mod.name}' has no symbol '{sym}'.")
                    )
                bindings[sym] = val
        else:
            bindings[stmt.alias or mod.name] = mod
        for name, value in bindings.items():
            if name in self._builtins or (name in env.bindings and env.bindings[name] is not value):
                raise _StallSignal(UypoStall("Import_Conflict", "Import", f"{name} is already bound."))
        for name, value in bindings.items():
            env.declare(name, value)

    def _eval_dictionary_decl(self, decl: DictionaryDecl, enclosing_env: Env) -> UypoModule:
        mod_env = Env(parent=enclosing_env, label=f"module:{decl.name}", frame_depth=self._current_frame_id())
        version = "1.0.0"
        language = "6.1"
        mode = "Guided"
        depends: list[str] = []
        requires: list[str] = []
        exports: list[str] = []
        boundary_map: dict[str, Any] = {}

        for attr_name, expr in decl.attrs:
            if attr_name == "Version" and isinstance(expr, StringLit):
                version = expr.value
            elif attr_name == "Language" and isinstance(expr, StringLit):
                language = expr.value
            elif attr_name == "Mode":
                mode = expr.name if isinstance(expr, VarRef) else str(self._eval_expr(expr, mod_env))
            elif attr_name == "Depends" and isinstance(expr, ListLit):
                for item in expr.items:
                    if isinstance(item, StringLit):
                        depends.append(item.value)
                    elif isinstance(item, VarRef):
                        depends.append(f"{item.name}@{item.version}" if item.version else item.name)
            elif attr_name == "Requires" and isinstance(expr, ListLit):
                for item in expr.items:
                    if isinstance(item, StringLit):
                        requires.append(item.value)
                    elif isinstance(item, VarRef):
                        requires.append(item.name)
            elif attr_name == "Exports" and isinstance(expr, ListLit):
                for item in expr.items:
                    if isinstance(item, VarRef):
                        exports.append(item.name)
                    elif isinstance(item, StringLit):
                        exports.append(item.value)

        if decl.boundary is not None:
            for k, v in decl.boundary.attrs:
                boundary_map[k] = self._eval_expr(v, mod_env)

        module = UypoModule(
            name=decl.name,
            version=version,
            language=language,
            mode=mode,
            docstring=decl.docstring,
            depends=tuple(depends),
            requires=tuple(requires),
            exports=tuple(exports),
            boundary=boundary_map,
            env=mod_env,
        )

        self.workspace.modules[decl.name] = module
        enclosing_env.declare(decl.name, module)

        prev_mod = self._current_module_name
        self._current_module_name = decl.name
        try:
            for item in decl.items:
                self._eval_stmt(item, mod_env, attach_module=module)
        finally:
            self._current_module_name = prev_mod

        self.workspace.emit_event(
            "module_registered",
            {"module": module.name, "version": module.version, "structures": len(module.structures)},
        )
        return module

    def _eval_structure_decl(
        self,
        decl: StructureDecl,
        env: Env,
        *,
        attach_module: UypoModule | None = None,
    ) -> StructureDef:
        mod_name = attach_module.name if attach_module else self._current_module_name
        qual = f"{mod_name}.{decl.name}" if mod_name != "__workspace__" else decl.name
        mod_names = {m.name for m in decl.modifiers}
        mode = "Strict" if "Strict" in mod_names else ("Open" if "Open" in mod_names else "Guided")
        schema_ver = attach_module.version if attach_module else "1.0.0"

        sdef = StructureDef(
            name=decl.name,
            module_name=mod_name,
            qualified_name=qual,
            decl=decl,
            env=env,
            schema_version=schema_ver,
            parent_name=decl.parent,
            extensible="Extensible" in mod_names,
            read_only="Read_Only" in mod_names,
            abstract="Abstract" in mod_names,
            mode=mode,
            fields={f.name: f for f in decl.fields},
        )
        env.declare(decl.name, sdef)
        self.workspace.register_structure(sdef)
        if attach_module is not None:
            attach_module.structures[decl.name] = sdef
        return sdef

    def _parse_effects(self, modifiers: Sequence[Modifier]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        effects: list[str] = []
        caps: list[str] = []
        for m in modifiers:
            if m.name in ("Pure", "Read", "Write"):
                effects.append(m.name)
            elif m.name == "External":
                effects.append("External")
                for a in m.args:
                    if isinstance(a.value, StringLit):
                        caps.append(a.value.value)
                    elif isinstance(a.value, VarRef):
                        caps.append(a.value.name)
        return (tuple(effects) or ("Pure",)), tuple(caps)

    def _eval_function_decl(
        self,
        decl: FunctionDecl,
        env: Env,
        *,
        attach_module: UypoModule | None = None,
    ) -> FunctionDef:
        mod_name = attach_module.name if attach_module else self._current_module_name
        qual = f"{mod_name}.{decl.name}" if mod_name != "__workspace__" else decl.name
        effects, caps = self._parse_effects(decl.modifiers)
        fdef = FunctionDef(
            name=decl.name,
            module_name=mod_name,
            qualified_name=qual,
            decl=decl,
            env=env,
            effects=effects,
            external_caps=caps,
        )
        env.declare(decl.name, fdef)
        if attach_module is not None:
            attach_module.functions[decl.name] = fdef
        return fdef

    def _eval_relation_decl(
        self,
        decl: RelationDecl,
        env: Env,
        *,
        attach_module: UypoModule | None = None,
    ) -> RelationDef:
        mod_name = attach_module.name if attach_module else self._current_module_name
        if len(decl.target_path) < 2:
            raise _StallSignal(
                UypoStall("Invalid_Relation_Path", "Registry", f"Relation path must include Type.Name: {decl.target_path}")
            )
        type_part = ".".join(decl.target_path[:-1])
        rel_name = decl.target_path[-1]

        resolved = self.workspace.resolve_structure(type_part, mod_name if mod_name != "__workspace__" else None)
        if resolved is not None:
            target_type = resolved.qualified_name
        elif "." not in type_part and mod_name != "__workspace__":
            target_type = f"{mod_name}.{type_part}"
        else:
            target_type = type_part

        effects, caps = self._parse_effects(decl.modifiers)
        rdef = RelationDef(
            target_type=target_type,
            name=rel_name,
            module_name=mod_name,
            decl=decl,
            env=env,
            effects=effects,
            external_caps=caps,
        )
        self.workspace.register_relation(rdef)
        if attach_module is not None:
            attach_module.relations.append(rdef)
        return rdef

    def _eval_assign(self, stmt: AssignStmt, env: Env) -> Any:
        if isinstance(stmt.target, VarRef) and stmt.target.name == "Contract" and not env.lookup("Contract")[0]:
            val = self._eval_expr(stmt.value, env)
            env.declare("Contract", val)
            return val

        val = self._eval_expr(stmt.value, env)

        if isinstance(stmt.target, VarRef):
            owner = env.locate(stmt.target.name)
            if owner is None:
                raise _StallSignal(
                    UypoStall(
                        "Undefined_Symbol",
                        "Assign",
                        f"Cannot rebind undeclared variable '{stmt.target.name}'; use ':=' to declare.",
                    )
                )
            self._check_effect_writable(owner.frame_depth, f"variable '{stmt.target.name}'")
            owner.bindings[stmt.target.name] = val
            return val

        if isinstance(stmt.target, AttrAccess):
            obj = self._eval_expr(stmt.target.target, env)
            attr = stmt.target.attr
            if isinstance(obj, UypoInstance):
                self._check_instance_writable(obj, attr)
                if attr not in obj.fields and not obj.struct_def.extensible:
                    raise _StallSignal(
                        UypoStall(
                            "Unknown_Field",
                            "Assign",
                            f"Structure '{obj.struct_def.qualified_name}' has no field '{attr}'.",
                        )
                    )
                field = self._collect_struct_fields(obj.struct_def).get(attr)
                if field:
                    self._check_field(attr, field, val)
                obj.fields[attr] = val
                return val
            if isinstance(obj, UypoSketch):
                self._check_effect_writable(obj.created_frame_depth, f"Sketch '{obj.name}.{attr}'")
                obj.fields[attr] = val
                return val
            raise _StallSignal(
                UypoStall("Invalid_Assignment_Target", "Assign", f"Cannot set '{attr}' on {type(obj).__name__}.")
            )

        if isinstance(stmt.target, IndexAccess):
            raise _StallSignal(
                UypoStall("Immutable_List_Mutation", "Assign", "Lists are value-semantic; rebind with updated list.")
            )

        raise _StallSignal(UypoStall("Invalid_Assignment_Target", "Assign", "Unsupported assignment target."))

    # ------------------------------------------------------------------
    # Expression Evaluation
    # ------------------------------------------------------------------

    def _eval_block(self, block: Block, env: Env, *, new_scope: bool = True) -> Any:
        blk_env = Env(parent=env, label="block", frame_depth=self._current_frame_id()) if new_scope else env
        last: Any = None
        for stmt in block.statements:
            last = self._eval_stmt(stmt, blk_env)
            if isinstance(last, UypoStall) and not isinstance(stmt, (BindStmt, AssignStmt)):
                return last
        return last

    def _assert_bool_or_propagate(self, val: Any, context: str) -> None:
        if isinstance(val, UypoStall):
            raise _StallSignal(val)
        if isinstance(val, UypoProductiveStall):
            raise _ReturnSignal(val)
        if not isinstance(val, bool):
            raise _StallSignal(
                UypoStall(
                    "Non_Boolean_Condition",
                    context,
                    f"{context} requires a strict Boolean; got {self._value_type_name(val)}.",
                )
            )

    def _eval_expr(self, node: ASTNode, env: Env, *,
                   call_site: CallExpr | TrailingBlockExpr | None = None) -> Any:
        self._tick_step()

        if isinstance(node, NumberLit):
            return node.value
        if isinstance(node, StringLit):
            return node.value
        if isinstance(node, BoolLit):
            return node.value
        if isinstance(node, NullLit):
            return None

        if isinstance(node, VarRef):
            found, val = env.lookup(node.name)
            if found:
                return val
            if node.name in self._builtins:
                return self._builtins[node.name]
            raise _StallSignal(
                UypoStall("Undefined_Symbol", self._current_module_name, f"Symbol '{node.name}' is not defined.")
            )

        if isinstance(node, ListLit):
            return [self._eval_expr(item, env) for item in node.items]
        if isinstance(node, RecordLit):
            return UypoRecord({k: self._eval_expr(v, env) for k, v in node.fields})
        if isinstance(node, Block):
            return UypoLogic(block=node, env=env, resolver=self.resolver)
        if isinstance(node, RefExpr):
            if node.call_args is not None:
                # A quoted v6 call is data. Never evaluate the receiver or arguments.
                from uypocessor.uypo_writer import format_node
                return UypoReference(target_path=(format_node(node)[2:],))
            return UypoReference(target_path=node.target_path)

        # --- v6.1 Imprecision Expressions ---
        if isinstance(node, ApproxExpr):
            val = self._eval_expr(node.value, env)
            if isinstance(val, UypoApprox):
                return val
            if _is_number(val):
                return UypoApprox.from_approx(float(val))
            raise _StallSignal(UypoStall("Type_Error", "Approx", f"'~' requires a Number."))

        if isinstance(node, RangeExpr):
            lo = self._eval_expr(node.low, env)
            hi = self._eval_expr(node.high, env)
            if not (_is_number(lo) and _is_number(hi)):
                raise _StallSignal(UypoStall("Type_Error", "Range", "'..' requires two Numbers."))
            return UypoApprox.from_range(float(lo), float(hi))

        if isinstance(node, SpreadExpr):
            center = self._eval_expr(node.center, env)
            spread = self._eval_expr(node.spread, env)
            if not (_is_number(center) and _is_number(spread)):
                raise _StallSignal(UypoStall("Type_Error", "Spread", "'+-' requires two Numbers."))
            return UypoApprox.from_spread(float(center), float(spread))

        if isinstance(node, SketchLit):
            fields = {k: self._eval_expr(v, env) for k, v in node.fields}
            return UypoSketch(
                name="Anonymous_Sketch",
                fields=fields,
                created_frame_depth=self._current_frame_id(),
            )

        # --- Control Flow ---
        if isinstance(node, IfExpr):
            for cond_node, blk in node.branches:
                cond = self._eval_expr(cond_node, env)
                if isinstance(cond, UypoProductiveStall):
                    return cond
                self._assert_bool_or_propagate(cond, "If")
                if cond:
                    return self._eval_block(blk, env, new_scope=True)
            if node.else_block is not None:
                return self._eval_block(node.else_block, env, new_scope=True)
            return None

        if isinstance(node, WhenExpr):
            subj = self._eval_expr(node.subject, env)
            for arm in node.arms:
                if arm.is_else:
                    return self._eval_expr(arm.body, env)
                if self._match_when_patterns(subj, arm.patterns, env):
                    return self._eval_expr(arm.body, env)
            return None

        if isinstance(node, WhileExpr):
            last: Any = None
            while True:
                cond = self._eval_expr(node.condition, env)
                if isinstance(cond, UypoProductiveStall):
                    return cond
                self._assert_bool_or_propagate(cond, "While")
                if not cond:
                    break
                try:
                    last = self._eval_block(node.body, env, new_scope=True)
                except _SkipSignal:
                    continue
                except _BreakSignal as brk:
                    return brk.value
            return last

        if isinstance(node, TryExpr):
            try:
                res = self._eval_block(node.try_block, env, new_scope=True)
                if isinstance(res, UypoStall):
                    raise _StallSignal(res)
                return res
            except _StallSignal as sig:
                catch_env = Env(parent=env, label="on_stall", frame_depth=self._current_frame_id())
                catch_env.declare("It", sig.stall)
                if node.catch_var:
                    catch_env.declare(node.catch_var, sig.stall)
                return self._eval_block(node.on_stall_block, catch_env, new_scope=False)

        if isinstance(node, TransactionExpr):
            return self._eval_transaction(node, env)

        # --- Operators ---
        if isinstance(node, UnaryOp):
            operand = self._eval_expr(node.operand, env)
            if node.op == "not":
                if isinstance(operand, UypoProductiveStall):
                    return operand
                self._assert_bool_or_propagate(operand, "not")
                return not operand
            if node.op == "-":
                if _is_number(operand):
                    return -operand
                if isinstance(operand, UypoApprox):
                    return UypoApprox.from_range(-operand.high, -operand.low)
                raise _StallSignal(UypoStall("Type_Error", "Negation", f"Cannot negate {self._value_type_name(operand)}."))

        if isinstance(node, BinaryOp):
            return self._eval_binary(node, env)

        # --- Access, Indexing, Calls & Trailing Blocks ---
        if isinstance(node, AttrAccess):
            # Only the immediate callee is a call. In A.B.C(), B is a read.
            return self._eval_attr(self._eval_expr(node.target, env), node.attr, call_site or node, env)
        if isinstance(node, IndexAccess):
            return self._eval_index(self._eval_expr(node.target, env), self._eval_expr(node.index, env))
        if isinstance(node, CallExpr):
            return self._eval_call(node, env, trailing=call_site if isinstance(call_site, TrailingBlockExpr) else None)
        if isinstance(node, TrailingBlockExpr):
            return self._eval_trailing_block(node, env)

        raise _StallSignal(
            UypoStall("Unsupported_AST_Node", "Evaluator", f"Cannot evaluate AST node {type(node).__name__}.")
        )

    def _match_when_patterns(self, subj: Any, patterns: Sequence[WhenPatternAtom], env: Env) -> bool:
        for atom in patterns:
            if atom.kind == "string" and isinstance(subj, str) and subj == atom.value:
                return True
            if atom.kind == "number" and _is_number(subj) and subj == atom.value:
                return True
            if atom.kind == "range" and _is_number(subj):
                lo, hi = atom.value
                if lo <= subj <= hi:
                    return True
            if atom.kind == "bool" and isinstance(subj, bool) and subj is atom.value:
                return True
            if atom.kind == "null" and subj is None:
                return True
            if atom.kind == "ident":
                if atom.value == "_":
                    return True
                found, bound = env.lookup(str(atom.value))
                if found and uypo_equals(subj, bound):
                    return True
        return False

    def _begin_atomic_snapshot(self, env: Env | None = None) -> Callable[[], None]:
        """Capture full workspace + lexical env + invariant registry snapshot and return a rollback closure."""
        env_snapshot: dict[Env, dict[str, Any]] = {}
        sketch_snapshot: dict[int, tuple[UypoSketch, dict[str, Any]]] = {}
        seen_handles: set[int] = set()

        def _capture_env(start: Env | None) -> None:
            cur = start
            while cur is not None and cur not in env_snapshot:
                saved = dict(cur.bindings)
                env_snapshot[cur] = saved
                for bound_val in saved.values():
                    _scan_tx_handles(bound_val, env_snapshot, sketch_snapshot, seen_handles)
                cur = cur.parent

        _capture_env(env)
        _capture_env(self.workspace.root_env)
        for mod in self.workspace.modules.values():
            _capture_env(mod.env)

        inst_snapshot = {
            inst_id: {k: _snapshot_encode(v, env_snapshot, sketch_snapshot) for k, v in inst.fields.items()}
            for inst_id, inst in self.workspace.instances.items()
        }
        for inst in self.workspace.instances.values():
            _scan_tx_handles(inst, env_snapshot, sketch_snapshot, seen_handles)

        existing_instances = self.workspace.instances.copy()
        existing_modules = self.workspace.modules.copy()
        module_internals = {
            name: (mod.structures.copy(), mod.functions.copy(), list(mod.relations))
            for name, mod in self.workspace.modules.items()
        }
        existing_structures = self.workspace.structures.copy()
        existing_relations = self.workspace.relations.copy()
        snapshots = self.workspace.snapshots.copy()
        proposal_count = len(self.workspace.proposals)
        open_count = len(self.workspace.productive_stalls)
        inv_snapshot = self.workspace.invariant_engine.snapshot()

        def _rollback() -> None:
            self.workspace.modules.clear()
            self.workspace.modules.update(existing_modules)
            for name, (structs, funcs, rels) in module_internals.items():
                mod = self.workspace.modules[name]
                mod.structures = structs
                mod.functions = funcs
                mod.relations = rels
            self.workspace.structures.clear()
            self.workspace.structures.update(existing_structures)
            self.workspace.relations.clear()
            self.workspace.relations.update(existing_relations)
            self.workspace.snapshots = snapshots
            del self.workspace.proposals[proposal_count:]
            del self.workspace.productive_stalls[open_count:]
            self.workspace.instances.clear()
            self.workspace.instances.update(existing_instances)
            for inst_id, fields in inst_snapshot.items():
                self.workspace.instances[inst_id].fields = fields
            for sk, saved_fields in sketch_snapshot.values():
                sk.fields = saved_fields
            for scope, saved_bindings in env_snapshot.items():
                scope.bindings = saved_bindings
            self.workspace.invariant_engine.restore(inv_snapshot)

        return _rollback

    def _eval_transaction(self, node: TransactionExpr, env: Env) -> Any:
        _rollback = self._begin_atomic_snapshot(env)
        inv_engine = self.workspace.invariant_engine
        tx_baselines = inv_engine.push_baselines(self) if not self._checking_invariants else {}

        prev_tx = self._in_transaction
        self._in_transaction = True
        self._tx_depth += 1

        try:
            res = self._eval_block(node.body, env, new_scope=True)
            if isinstance(res, UypoStall):
                _rollback()
                return res
            if inv_engine.has_commit_rules() and not self._checking_invariants:
                violations = inv_engine.check_commit_invariants(
                    self, baselines=tx_baselines, operation="Transaction"
                )
                if violations:
                    _rollback()
                    stall = violation_to_stall(violations[0])
                    self.workspace.stalls.append(stall)
                    raise _StallSignal(stall)
            return res
        except _StallSignal as sig:
            _rollback()
            self.workspace.stalls.append(sig.stall)
            return sig.stall
        except _ReturnSignal as ret:
            if isinstance(ret.value, UypoStall):
                _rollback()
            elif inv_engine.has_commit_rules() and not self._checking_invariants:
                violations = inv_engine.check_commit_invariants(
                    self, baselines=tx_baselines, operation="Transaction"
                )
                if violations:
                    _rollback()
                    stall = violation_to_stall(violations[0])
                    self.workspace.stalls.append(stall)
                    raise _StallSignal(stall)
            raise
        finally:
            if not self._checking_invariants:
                inv_engine.pop_baselines()
            self._tx_depth -= 1
            self._in_transaction = prev_tx

    def _eval_binary(self, node: BinaryOp, env: Env) -> Any:
        if node.op == "and":
            left = self._eval_expr(node.left, env)
            if isinstance(left, UypoProductiveStall):
                return left
            self._assert_bool_or_propagate(left, "and")
            if not left:
                return False
            right = self._eval_expr(node.right, env)
            if isinstance(right, UypoProductiveStall):
                return right
            self._assert_bool_or_propagate(right, "and")
            return right

        if node.op == "or":
            left = self._eval_expr(node.left, env)
            if isinstance(left, UypoProductiveStall):
                return left
            self._assert_bool_or_propagate(left, "or")
            if left:
                return True
            right = self._eval_expr(node.right, env)
            if isinstance(right, UypoProductiveStall):
                return right
            self._assert_bool_or_propagate(right, "or")
            return right

        left = self._eval_expr(node.left, env)
        right = self._eval_expr(node.right, env)

        if isinstance(left, UypoStall):
            raise _StallSignal(left)
        if isinstance(right, UypoStall):
            raise _StallSignal(right)

        if isinstance(left, UypoApprox) or isinstance(right, UypoApprox):
            if (_is_number(left) or isinstance(left, UypoApprox)) and (
                _is_number(right) or isinstance(right, UypoApprox)
            ):
                return self._eval_approx_binary(node.op, left, right)

        op = node.op
        if op == "==":
            return uypo_equals(left, right)
        if op == "!=":
            return not uypo_equals(left, right)

        if op == "+":
            if isinstance(left, str) or isinstance(right, str):
                return self._format_text_val(left) + self._format_text_val(right)
            if _is_number(left) and _is_number(right):
                return left + right
            if isinstance(left, list) and isinstance(right, list):
                return [*left, *right]
            raise _StallSignal(
                UypoStall("Type_Error", "+", f"Cannot add {self._value_type_name(left)} and {self._value_type_name(right)}.")
            )

        if op in ("-", "*", "/", "%"):
            if not (_is_number(left) and _is_number(right)):
                raise _StallSignal(UypoStall("Type_Error", op, f"Operator '{op}' requires two Numbers."))
            if op == "-":
                return left - right
            if op == "*":
                return left * right
            if op == "/":
                if right == 0:
                    raise _StallSignal(UypoStall("Division_By_Zero", "Processor", "Cannot divide by zero."))
                return left / right
            if op == "%":
                if right == 0:
                    raise _StallSignal(UypoStall("Division_By_Zero", "Processor", "Cannot modulo by zero."))
                return left % right

        if op in ("<", "<=", ">", ">="):
            if (_is_number(left) and _is_number(right)) or (isinstance(left, str) and isinstance(right, str)):
                if op == "<":
                    return left < right
                if op == "<=":
                    return left <= right
                if op == ">":
                    return left > right
                if op == ">=":
                    return left >= right
            raise _StallSignal(
                UypoStall("Type_Error", op, f"Cannot compare {self._value_type_name(left)} and {self._value_type_name(right)}.")
            )

        raise _StallSignal(UypoStall("Unsupported_Operator", "Evaluator", f"Unknown operator '{op}'."))

    def _eval_approx_binary(self, op: str, left: Any, right: Any) -> Any:
        a = left if isinstance(left, UypoApprox) else UypoApprox.from_range(float(left), float(left))
        b = right if isinstance(right, UypoApprox) else UypoApprox.from_range(float(right), float(right))

        if op == "+":
            return UypoApprox.from_range(a.low + b.low, a.high + b.high)
        if op == "-":
            return UypoApprox.from_range(a.low - b.high, a.high - b.low)
        if op == "*":
            prods = (a.low * b.low, a.low * b.high, a.high * b.low, a.high * b.high)
            return UypoApprox.from_range(min(prods), max(prods))
        if op == "/":
            if b.low <= 0.0 <= b.high:
                raise _StallSignal(UypoStall("Division_By_Zero", "Approx", "Divisor interval spans zero."))
            quots = (a.low / b.low, a.low / b.high, a.high / b.low, a.high / b.high)
            return UypoApprox.from_range(min(quots), max(quots))

        if op == "<":
            if a.high < b.low:
                return True
            if a.low >= b.high:
                return False
        elif op == "<=":
            if a.high <= b.low:
                return True
            if a.low > b.high:
                return False
        elif op == ">":
            if a.low > b.high:
                return True
            if a.high <= b.low:
                return False
        elif op == ">=":
            if a.low >= b.high:
                return True
            if a.high < b.low:
                return False
        elif op == "==":
            if a.high < b.low or b.high < a.low:
                return False
            if a.low == a.high == b.low == b.high:
                return True
        elif op == "!=":
            if a.high < b.low or b.high < a.low:
                return True
            if a.low == a.high == b.low == b.high:
                return False

        ps = UypoProductiveStall(
            reason="Uncertain_Comparison",
            yield_note=f"Overlapping intervals [{a.low}..{a.high}] {op} [{b.low}..{b.high}] cannot collapse to a fake Boolean.",
        )
        self.workspace.productive_stalls.append(ps)
        return ps

    # ------------------------------------------------------------------
    # Attribute Access & Indexing
    # ------------------------------------------------------------------

    def _eval_attr(self, target: Any, attr: str,
                   site: AttrAccess | CallExpr | TrailingBlockExpr, env: Env) -> Any:
        if attr == "Is":
            return BoundMethod(target, "Is")

        if isinstance(target, UypoModule):
            if not target.allows_external_access(attr):
                raise _StallSignal(
                    UypoStall("Private_Symbol", target.name, f"Symbol '{attr}' is not exported by '{target.name}'.")
                )
            found, val = target.env.lookup(attr)
            if found:
                return val
            raise _StallSignal(UypoStall("Unknown_Symbol", target.name, f"Module '{target.name}' has no member '{attr}'."))

        if isinstance(target, StructureDef):
            if attr == "New":
                return BoundMethod(target, "New")
            raise _StallSignal(
                UypoStall("Unknown_Member", target.qualified_name, f"Structure has no static member '{attr}'.")
            )

        if isinstance(target, UypoInstance):
            self._require_live(target)
            if attr in target.fields:
                return target.fields[attr]
            if attr == "Instance_ID":
                return target.instance_id
            if self.workspace.resolve_relation(target.struct_def, attr) is not None:
                return BoundMethod(target, attr)
            if attr in ("Snapshot", "Diff", "Restore", "Inspect", "To_Record", "With", "Copy", "Delete"):
                return BoundMethod(target, attr)
            stall = UypoStall(
                "Missing_Field", target.struct_def.qualified_name,
                f"Instance of '{target.struct_def.qualified_name}' has no field or relation '{attr}'.",
            )
            stall.resolution = self.resolver.capture(
                target, site, effect=self._effect_stack[-1][0],
                in_transaction=self._in_transaction, original_reason=stall.reason,
            )
            if stall.resolution.observation == "Missing_Relation" and self.resolver.mode != "Strict":
                # The caller's aliases and temporary instances may disappear on rollback.
                from uypocessor.relation_discovery import discover_relations
                stall.discovery = discover_relations(self, env, target, site, stall.resolution)
            raise _StallSignal(stall)

        if isinstance(target, UypoRecord):
            if attr in target.fields:
                return target.fields[attr]
            if attr in ("Has", "Get", "Keys", "Values", "Entries", "Set", "Merge", "Length"):
                return BoundMethod(target, attr)
            raise _StallSignal(UypoStall("Missing_Field", "Record", f"Record has no key '{attr}'."))

        if isinstance(target, UypoSketch):
            if attr in ("Has", "Fields", "Inspect", "Crystallize"):
                return BoundMethod(target, attr)
            if attr in target.fields:
                return target.fields[attr]
            if isinstance(site, (CallExpr, TrailingBlockExpr)):
                raise _StallSignal(
                    UypoStall(
                        "Unmodeled_Sketch_Operation",
                        target.name,
                        f"Sketch '{target.name}' has no operation '{attr}'; add a field or crystallize '{target.name}' into a Structure with a Relation.",
                    )
                )
            return None

        if isinstance(target, UypoApprox):
            if attr in ("Low", "High", "Center", "Spread"):
                return getattr(target, attr.lower())
            if attr in ("Contains", "Overlaps", "Width", "Midpoint"):
                return BoundMethod(target, attr)

        if isinstance(target, UypoBand):
            if attr in ("Label", "Low", "High", "Center"):
                return getattr(target, attr.lower())
            if attr in ("Contains", "Overlaps", "Above", "Below"):
                return BoundMethod(target, attr)

        if isinstance(target, UypoStall):
            mapping = {
                "Reason": target.reason,
                "Source": target.source,
                "Detail": target.detail,
                "Resume_Hint": target.resume_hint,
                "Record_ID": target.record_id,
            }
            if attr in mapping:
                return mapping[attr]
            if attr == "Inspect":
                return BoundMethod(target, "Inspect")

        if isinstance(target, UypoProductiveStall):
            if attr == "Reason":
                return target.reason
            if attr == "Yield":
                return target.yield_note
            if attr == "Record_ID":
                return target.record_id
            if attr == "Inspect":
                return BoundMethod(target, "Inspect")

        if isinstance(target, UypoSemanticProposal):
            fields = {"Content": target.content, "Candidate": target.content, "Source_Text": target.source_text,
                      "Confidence": target.confidence, "Rationale": target.rationale, "Record_ID": target.record_id}
            if attr in fields:
                return fields[attr]

        if isinstance(target, UypoSnapshot):
            mapping = {
                "Snapshot_ID": target.snapshot_id,
                "Instance_ID": target.instance_id,
                "Structure_Name": target.structure_name,
                "Schema_Version": target.schema_version,
                "Label": target.label,
                "Checksum": target.checksum,
            }
            if attr in mapping:
                return mapping[attr]

        if isinstance(target, HostBridge):
            if attr == "Profile":
                return target.profile
            if attr in ("Emit", "Invoke_Tool", "Has_Capability", "Now"):
                return BoundMethod(target, attr)

        if isinstance(target, WorkspaceState):
            if attr in (
                "Stalls",
                "Productive_Stalls",
                "Bindings",
                "Instances",
                "Inspect",
                "Invariants",
                "Check_Invariants",
                "Lock_Invariants",
                "Remove_Invariant",
                "Add_Invariant",
                "Add_Conservation",
                "Add_Precondition",
                "Add_Postcondition",
                "Add_Relational",
                "Add_Temporal",
                "Add_Uncertain",
                "Solve_Constraints",
            ):
                return BoundMethod(target, attr)

        if isinstance(target, UypoLogic) and attr == "Run":
            return BoundMethod(target, "Run")

        if isinstance(target, (str, list)) or _is_number(target):
            return BoundMethod(target, attr)

        raise _StallSignal(
            UypoStall("Attribute_Error", "Evaluator", f"Cannot access '.{attr}' on {self._value_type_name(target)}.")
        )

    def _eval_index(self, target: Any, idx: Any) -> Any:
        if isinstance(target, list):
            if not _is_number(idx) or int(idx) != idx:
                raise _StallSignal(UypoStall("Type_Error", "Index", "List index must be an integer Number."))
            i = int(idx)
            if i < 0 or i >= len(target):
                raise _StallSignal(UypoStall("Index_Out_Of_Bounds", "Index", f"Index {i} out of range (len={len(target)})."))
            return target[i]
        if isinstance(target, str):
            if not _is_number(idx) or not math.isfinite(idx) or int(idx) != idx:
                raise _StallSignal(UypoStall("Type_Error", "Index", "String index must be an integer Number."))
            i = int(idx)
            if i < 0 or i >= len(target):
                raise _StallSignal(UypoStall("Index_Out_Of_Bounds", "Index", f"String index {i} out of range."))
            return target[i]
        if isinstance(target, UypoRecord):
            key = str(idx)
            if key not in target.fields:
                raise _StallSignal(UypoStall("Missing_Field", "Index", f"Record has no key '{key}'."))
            return target.fields[key]
        raise _StallSignal(UypoStall("Type_Error", "Index", f"Cannot index {self._value_type_name(target)}."))

    # ------------------------------------------------------------------
    # Trailing Blocks (`.Each`, `.Map`, `.Filter`, `.Times`, `.With`)
    # ------------------------------------------------------------------

    def _eval_trailing_block(self, node: TrailingBlockExpr, env: Env) -> Any:
        method_name: str | None = None
        recv_node: ASTNode | None = None
        binder_name: str | None = None

        if isinstance(node.target, CallExpr) and isinstance(node.target.callee, AttrAccess):
            recv_node = node.target.callee.target
            method_name = node.target.callee.attr
            if (
                len(node.target.args) == 1
                and node.target.args[0].kind == "pos"
                and isinstance(node.target.args[0].value, VarRef)
            ):
                binder_name = node.target.args[0].value.name
        elif isinstance(node.target, AttrAccess):
            recv_node = node.target.target
            method_name = node.target.attr

        if recv_node is not None and method_name in ("Each", "Map", "Filter", "Find", "Any", "All", "Times", "With"):
            recv = self._eval_expr(recv_node, env)

            if method_name == "With":
                child = Env(parent=env, label="with", frame_depth=self._current_frame_id())
                child.declare("It", recv)
                if binder_name:
                    child.declare(binder_name, recv)
                return self._eval_block(node.body, child, new_scope=False)

            if method_name == "Times":
                if not _is_number(recv):
                    raise _StallSignal(UypoStall("Type_Error", "Times", "'.Times' requires a Number receiver."))
                last: Any = None
                for idx in range(max(0, int(recv))):
                    child = Env(parent=env, label="times", frame_depth=self._current_frame_id())
                    child.declare("Index", idx)
                    if binder_name:
                        child.declare(binder_name, idx)
                    try:
                        last = self._eval_block(node.body, child, new_scope=False)
                    except _SkipSignal:
                        continue
                    except _BreakSignal as brk:
                        return brk.value
                return last

            if not isinstance(recv, list):
                raise _StallSignal(UypoStall("Type_Error", method_name, f"'.{method_name}' requires a List receiver."))

            if method_name == "Each":
                last = None
                for idx, elem in enumerate(recv):
                    child = Env(parent=env, label="each", frame_depth=self._current_frame_id())
                    child.declare("Item", elem)
                    child.declare("Index", idx)
                    if binder_name:
                        child.declare(binder_name, elem)
                    try:
                        last = self._eval_block(node.body, child, new_scope=False)
                    except _SkipSignal:
                        continue
                    except _BreakSignal as brk:
                        return brk.value
                return last

            if method_name == "Map":
                out: list[Any] = []
                for idx, elem in enumerate(recv):
                    child = Env(parent=env, label="map", frame_depth=self._current_frame_id())
                    child.declare("Item", elem)
                    child.declare("Index", idx)
                    if binder_name:
                        child.declare(binder_name, elem)
                    out.append(self._eval_block(node.body, child, new_scope=False))
                return out

            if method_name == "Filter":
                out = []
                for idx, elem in enumerate(recv):
                    child = Env(parent=env, label="filter", frame_depth=self._current_frame_id())
                    child.declare("Item", elem)
                    child.declare("Index", idx)
                    if binder_name:
                        child.declare(binder_name, elem)
                    keep = self._eval_block(node.body, child, new_scope=False)
                    self._assert_bool_or_propagate(keep, "Filter")
                    if keep:
                        out.append(elem)
                return out

            if method_name == "Find":
                for idx, elem in enumerate(recv):
                    child = Env(parent=env, label="find", frame_depth=self._current_frame_id())
                    child.declare("Item", elem)
                    child.declare("Index", idx)
                    if binder_name:
                        child.declare(binder_name, elem)
                    hit = self._eval_block(node.body, child, new_scope=False)
                    self._assert_bool_or_propagate(hit, "Find")
                    if hit:
                        return elem
                return None

            if method_name in ("Any", "All"):
                for idx, elem in enumerate(recv):
                    child = Env(parent=env, label=method_name.lower(), frame_depth=self._current_frame_id())
                    child.declare("Item", elem)
                    child.declare("Index", idx)
                    if binder_name:
                        child.declare(binder_name, elem)
                    hit = self._eval_block(node.body, child, new_scope=False)
                    self._assert_bool_or_propagate(hit, method_name)
                    if method_name == "Any" and hit:
                        return True
                    if method_name == "All" and not hit:
                        return False
                return method_name == "All"

        callee = self._eval_expr(node.target, env, call_site=node)
        return self._invoke_resolved(callee, [UypoLogic(node.body, env, self.resolver)], {}, {}, env)

    # ------------------------------------------------------------------
    # Calls, Instantiation & Built-In Method Dispatch
    # ------------------------------------------------------------------

    def _eval_call(self, node: CallExpr, env: Env, *, trailing: TrailingBlockExpr | None = None) -> Any:
        # v6 recovery suffixes must intercept the target stall before normal
        # member lookup. A successful call must not evaluate the fallback.
        if isinstance(node.callee, AttrAccess) and node.callee.attr in ("Try", "Must"):
            method = node.callee.attr
            if len(node.args) > 1:
                raise _StallSignal(UypoStall("Invalid_Arguments", method, "Expected zero or one argument."))
            try:
                target = self._eval_expr(node.callee.target, env)
            except _StallSignal as sig:
                target = sig.stall
            if not isinstance(target, UypoStall) and (method == "Try" or target is not None):
                return target
            if method == "Try":
                return self._eval_expr(node.args[0].value, env) if node.args else None
            detail = self._eval_expr(node.args[0].value, env) if node.args else "Requirement unmet."
            raise _StallSignal(UypoStall("Requirement_Unmet", "Must", str(detail)))

        callee = self._eval_expr(node.callee, env, call_site=trailing or node)
        pos: list[Any] = []
        named: dict[str, Any] = {}
        lambdas: dict[str, ASTNode] = {}
        for arg in node.args:
            if arg.kind == "pos":
                pos.append(self._eval_expr(arg.value, env))
            elif arg.kind == "named" and arg.name is not None:
                if arg.name in named:
                    raise _StallSignal(UypoStall("Duplicate_Argument", "Call", arg.name))
                named[arg.name] = self._eval_expr(arg.value, env)
            elif arg.kind == "lambda" and arg.name is not None:
                lambdas[arg.name] = arg.value
        return self._invoke_resolved(callee, pos, named, lambdas, env)

    def _invoke_resolved(
        self,
        callee: Any,
        pos: list[Any],
        named: dict[str, Any],
        lambdas: dict[str, ASTNode],
        call_env: Env,
    ) -> Any:
        if isinstance(callee, BuiltinCallable):
            return callee.fn(pos, named)
        if isinstance(callee, FunctionDef):
            return self._call_function_def(callee, pos, named)
        if isinstance(callee, BoundMethod):
            return self._call_bound_method(callee, pos, named, lambdas, call_env)
        raise _StallSignal(
            UypoStall("Not_Callable", "Evaluator", f"Value of type {self._value_type_name(callee)} is not callable.")
        )

    def _bind_params(
        self,
        params: Sequence[Param],
        pos: list[Any],
        named: dict[str, Any],
        default_env: Env,
        call_env: Env,
        callable_name: str,
    ) -> None:
        if len(pos) > len(params):
            raise _StallSignal(
                UypoStall("Too_Many_Arguments", callable_name, f"Expected at most {len(params)} args; got {len(pos)}.")
            )
        bound: set[str] = set()
        for idx, val in enumerate(pos):
            call_env.declare(params[idx].name, val)
            bound.add(params[idx].name)

        param_map = {p.name: p for p in params}
        for k, val in named.items():
            if k in bound:
                raise _StallSignal(UypoStall("Duplicate_Argument", callable_name, k))
            if k not in param_map:
                raise _StallSignal(UypoStall("Unexpected_Argument", callable_name, f"Unknown parameter '{k}'."))
            call_env.declare(k, val)
            bound.add(k)

        for p in params:
            if p.name in bound:
                continue
            if p.default is not None:
                call_env.declare(p.name, self._eval_expr(p.default, default_env))
            elif p.type_expr is not None and any(opt.nullable for opt in p.type_expr.options):
                call_env.declare(p.name, None)
            else:
                raise _StallSignal(UypoStall("Missing_Argument", callable_name, f"Missing required parameter '{p.name}'."))

    def _push_effect_frame(self, effects: Sequence[str], external_caps: Sequence[str], source: str) -> None:
        for cap in external_caps:
            self._check_external_allowed(cap, source)
        self._frame_depth += 1
        self._frame_seq += 1
        eff_mode = "Write" if "Write" in effects else ("Read" if "Read" in effects else "Pure")
        self._effect_stack.append((eff_mode, self._frame_seq))

    def _pop_effect_frame(self) -> None:
        self._effect_stack.pop()
        self._frame_depth -= 1

    def _call_function_def(self, fdef: FunctionDef, pos: list[Any], named: dict[str, Any]) -> Any:
        self._push_effect_frame(fdef.effects, fdef.external_caps, fdef.qualified_name)
        call_env = Env(parent=fdef.env, label=f"fn:{fdef.qualified_name}", frame_depth=self._current_frame_id())
        prev_mod = self._current_module_name
        self._current_module_name = fdef.module_name
        previous_resolver = self.resolver
        inv_engine = self.workspace.invariant_engine
        op_names = (fdef.qualified_name, fdef.name)
        post_rollback: Callable[[], None] | None = None
        try:
            self.resolver = previous_resolver.within(self.workspace.modules.get(fdef.module_name), fdef.decl.modifiers)
            self._bind_params(fdef.decl.params, pos, named, fdef.env, call_env, fdef.qualified_name)
            if not self._checking_invariants:
                pre_viol = inv_engine.check_preconditions(
                    self, op_names, pos_args=pos, named_args=named, bound_params=call_env.bindings,
                )
                if pre_viol is not None:
                    raise _StallSignal(violation_to_stall(pre_viol))
                if inv_engine.matching_operation_rules("Postcondition", op_names):
                    post_rollback = self._begin_atomic_snapshot(call_env)
            try:
                res = self._eval_block(fdef.decl.body, call_env, new_scope=False)
            except _ReturnSignal as sig:
                res = sig.value
            if post_rollback is not None and not isinstance(res, UypoStall):
                post_viol = inv_engine.check_postconditions(
                    self, op_names, result=res, pos_args=pos, named_args=named, bound_params=call_env.bindings,
                )
                if post_viol is not None:
                    post_rollback()
                    raise _StallSignal(violation_to_stall(post_viol))
            return res
        finally:
            self.resolver = previous_resolver
            self._current_module_name = prev_mod
            self._pop_effect_frame()

    def _call_relation_def(
        self,
        rdef: RelationDef,
        receiver: Any,
        pos: list[Any],
        named: dict[str, Any],
    ) -> Any:
        qual = f"{rdef.target_type}.{rdef.name}"
        short_qual = f"{rdef.target_type.rsplit('.', 1)[-1]}.{rdef.name}"
        op_names = (qual, short_qual, rdef.name)
        self._push_effect_frame(rdef.effects, rdef.external_caps, qual)
        call_env = Env(parent=rdef.env, label=f"rel:{qual}", frame_depth=self._current_frame_id())
        call_env.declare("Self", receiver)
        prev_mod = self._current_module_name
        self._current_module_name = rdef.module_name
        previous_resolver = self.resolver
        inst_key = getattr(rdef, "_installed_relation_key", None)
        usage_cb = getattr(self, "on_relation_used", None) if inst_key is not None else None
        t0 = time.perf_counter() if usage_cb is not None else 0.0
        steps0 = self._steps if usage_cb is not None else 0
        call_ok = True
        call_err: str | None = None
        inv_engine = self.workspace.invariant_engine
        post_rollback: Callable[[], None] | None = None
        before_fields: dict[str, Any] | None = None
        try:
            self.resolver = previous_resolver.within(self.workspace.modules.get(rdef.module_name), rdef.decl.modifiers)
            self._bind_params(rdef.decl.params, pos, named, rdef.env, call_env, qual)
            if not self._checking_invariants:
                pre_viol = inv_engine.check_preconditions(
                    self, op_names, receiver=receiver, pos_args=pos, named_args=named, bound_params=call_env.bindings,
                )
                if pre_viol is not None:
                    raise _StallSignal(violation_to_stall(pre_viol))
                if inv_engine.matching_operation_rules("Postcondition", op_names):
                    post_rollback = self._begin_atomic_snapshot(call_env)
                    if isinstance(receiver, UypoInstance):
                        before_fields = {k: _snapshot_encode(v) for k, v in receiver.fields.items()}
            try:
                res = self._eval_block(rdef.decl.body, call_env, new_scope=False)
            except _ReturnSignal as sig:
                res = sig.value
            if post_rollback is not None and not isinstance(res, UypoStall):
                post_viol = inv_engine.check_postconditions(
                    self,
                    op_names,
                    receiver=receiver,
                    before_fields=before_fields,
                    result=res,
                    pos_args=pos,
                    named_args=named,
                    bound_params=call_env.bindings,
                )
                if post_viol is not None:
                    post_rollback()
                    raise _StallSignal(violation_to_stall(post_viol))
            if isinstance(res, UypoStall):
                call_ok = False
                call_err = res.reason
            return res
        except _StallSignal as sig:
            call_ok = False
            call_err = sig.stall.reason
            raise
        except Exception as exc:
            call_ok = False
            call_err = type(exc).__name__
            raise
        finally:
            if usage_cb is not None:
                try:
                    usage_cb(
                        inst_key,
                        int(getattr(rdef, "_installed_version", 1)),
                        ok=call_ok,
                        steps=max(0, self._steps - steps0),
                        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
                        error=call_err,
                    )
                except Exception:
                    pass
            self.resolver = previous_resolver
            self._current_module_name = prev_mod
            self._pop_effect_frame()

    def _collect_struct_fields(self, sdef: StructureDef) -> dict[str, FieldDecl]:
        chain: list[StructureDef] = []
        cur: StructureDef | None = sdef
        seen: set[str] = set()
        while cur is not None and cur.qualified_name not in seen:
            seen.add(cur.qualified_name)
            chain.append(cur)
            cur = self.workspace.resolve_structure(cur.parent_name, cur.module_name) if cur.parent_name else None
        merged: dict[str, FieldDecl] = {}
        for item in reversed(chain):
            merged.update(item.fields)
        return merged

    def _check_field(self, name, field, value):
        # Keep domain-level validation in the dictionary. Guard closed primitive
        # fields so a direct assignment cannot invalidate an inventory or budget.
        primitives = {"Number", "Text", "Boolean", "List", "Record", "Logic", "Snapshot"}
        for option in field.type_expr.options:
            if option.name not in primitives or (value is None and option.nullable):
                return
            if self._check_is_type(value, option.name):
                return
        raise _StallSignal(UypoStall("Type_Mismatch", name, f"Invalid value for field {name}."))

    def instantiate(
        self,
        sdef: StructureDef,
        pos: Sequence[Any] = (),
        named: Mapping[str, Any] | None = None,
    ) -> UypoInstance:
        if sdef.abstract:
            raise _StallSignal(
                UypoStall("Abstract_Instantiation", sdef.qualified_name, f"Cannot instantiate Abstract '{sdef.qualified_name}'.")
            )
        field_decls = self._collect_struct_fields(sdef)
        ordered_names = list(field_decls.keys())
        provided: dict[str, Any] = {}

        if len(pos) > len(ordered_names):
            raise _StallSignal(
                UypoStall("Too_Many_Arguments", sdef.qualified_name, f"Too many positional fields for '{sdef.qualified_name}'.")
            )
        for idx, val in enumerate(pos):
            provided[ordered_names[idx]] = val

        for k, val in (named or {}).items():
            if k in provided:
                raise _StallSignal(UypoStall("Duplicate_Argument", sdef.qualified_name, k))
            if k not in field_decls and not sdef.extensible:
                raise _StallSignal(
                    UypoStall("Unknown_Field", sdef.qualified_name, f"Structure '{sdef.qualified_name}' has no field '{k}'.")
                )
            provided[k] = val

        values: dict[str, Any] = {}
        prev_mod = self._current_module_name
        self._current_module_name = sdef.module_name
        previous_resolver = self.resolver
        try:
            self.resolver = previous_resolver.within(self.workspace.modules.get(sdef.module_name))
            for fname, fdecl in field_decls.items():
                if fname in provided:
                    values[fname] = provided[fname]
                elif fdecl.default is not None:
                    values[fname] = self._eval_expr(fdecl.default, sdef.env)
                elif any(opt.nullable for opt in fdecl.type_expr.options):
                    values[fname] = None
                else:
                    raise _StallSignal(
                        UypoStall(
                            "Missing_Required_Field",
                            sdef.qualified_name,
                            f"Missing required field '{fname}' on '{sdef.qualified_name}'.",
                        )
                    )
        finally:
            self.resolver = previous_resolver
            self._current_module_name = prev_mod

        for name, field in field_decls.items():
            self._check_field(name, field, values[name])

        for k, val in provided.items():
            if k not in values:
                values[k] = val

        inst = UypoInstance(
            instance_id=f"inst-{_new_id()}",
            struct_def=sdef,
            fields=values,
            created_frame_depth=self._current_frame_id(),
        )
        self.workspace.instances[inst.instance_id] = inst
        return inst

    def _call_bound_method(
        self,
        bm: BoundMethod,
        pos: list[Any],
        named: dict[str, Any],
        lambdas: dict[str, ASTNode],
        call_env: Env,
    ) -> Any:
        recv, name = bm.receiver, bm.name

        if name == "Is":
            if len(pos) != 1:
                raise _StallSignal(UypoStall("Invalid_Arguments", "Is", ".Is() expects one -> Type reference."))
            return self._check_is_type(recv, pos[0])

        if isinstance(recv, StructureDef) and name == "New":
            return self.instantiate(recv, pos, named)

        if isinstance(recv, UypoInstance):
            self._require_live(recv)
            rdef = self.workspace.resolve_relation(recv.struct_def, name)
            if rdef is not None:
                return self._call_relation_def(rdef, recv, pos, named)
            return self._call_instance_builtin(recv, name, pos, named)

        if isinstance(recv, str):
            return self._call_text_method(recv, name, pos)
        if isinstance(recv, list):
            return self._call_list_method(recv, name, pos, lambdas, call_env)
        if isinstance(recv, UypoRecord):
            return self._call_record_method(recv, name, pos)
        if isinstance(recv, UypoSketch):
            return self._call_sketch_method(recv, name, pos)
        if isinstance(recv, UypoApprox):
            return self._call_approx_method(recv, name, pos)
        if isinstance(recv, UypoBand):
            return self._call_band_method(recv, name, pos)
        if isinstance(recv, HostBridge):
            return self._call_host_method(recv, name, pos, named)
        if isinstance(recv, WorkspaceState):
            return self._call_workspace_method(recv, name, pos, named)
        if isinstance(recv, (UypoStall, UypoProductiveStall)) and name == "Inspect":
            return UypoRecord(recv.to_plain())
        if isinstance(recv, UypoLogic) and name == "Run":
            run_env = Env(parent=recv.env, label="logic_run", frame_depth=self._current_frame_id())
            if "It" in named:
                run_env.declare("It", named["It"])
            elif pos:
                run_env.declare("It", pos[0])
            for k, v in named.items():
                run_env.declare(k, v)
            previous_resolver = self.resolver
            try:
                self.resolver = previous_resolver.within(recv.resolver)
                return self._eval_block(recv.block, run_env, new_scope=False)
            finally:
                self.resolver = previous_resolver
        if _is_number(recv):
            if name == "Abs":
                return abs(recv)
            if name == "To_Text":
                return str(recv)
            if name in ("Min", "Max") and len(pos) == 1 and _is_number(pos[0]):
                return min(recv, pos[0]) if name == "Min" else max(recv, pos[0])
            if name == "Floor":
                return math.floor(recv)
            if name == "Ceil":
                return math.ceil(recv)
            if name == "Round":
                digits = self._require_int(pos[0], "Number.Round") if pos else 0
                return round(recv, digits) if digits else round(recv)

        raise _StallSignal(
            UypoStall("Unknown_Method", "Evaluator", f"No method '{name}' on {self._value_type_name(recv)}.")
        )

    def _call_instance_builtin(
        self,
        inst: UypoInstance,
        name: str,
        pos: list[Any],
        named: dict[str, Any],
    ) -> Any:
        if name == "Copy":
            fields = {key: _snapshot_encode(value) for key, value in inst.fields.items()}
            return self.instantiate(inst.struct_def, named=fields)
        if name == "Delete":
            self._check_instance_writable(inst, "Delete")
            del self.workspace.instances[inst.instance_id]
            return None
        if name == "Snapshot":
            label = str(named.get("Label", pos[0] if pos else ""))
            copied = {k: _snapshot_encode(v) for k, v in inst.fields.items()}
            snap_id = f"snap-{_new_id()}"
            snap = UypoSnapshot(
                snapshot_id=snap_id,
                instance_id=inst.instance_id,
                structure_name=inst.struct_def.qualified_name,
                schema_version=inst.struct_def.schema_version,
                label=label,
                fields=copied,
                checksum=inst.checksum(),
            )
            self.workspace.snapshots[snap_id] = snap
            self.workspace.emit_event(
                "snapshot_captured",
                {"snapshot_id": snap_id, "instance_id": inst.instance_id, "label": label},
            )
            return snap

        if name == "Diff":
            if len(pos) != 1 or not isinstance(pos[0], UypoSnapshot):
                raise _StallSignal(UypoStall("Type_Error", "Diff", ".Diff() requires a Snapshot."))
            snap = pos[0]
            diffs: dict[str, Any] = {}
            for k in sorted(set(snap.fields.keys()) | set(inst.fields.keys())):
                old, new = snap.fields.get(k), inst.fields.get(k)
                if not uypo_equals(old, new):
                    diffs[k] = UypoRecord({"From": old, "To": new})
            return UypoRecord(diffs)

        if name == "Restore":
            if len(pos) != 1 or not isinstance(pos[0], UypoSnapshot):
                raise _StallSignal(UypoStall("Type_Error", "Restore", ".Restore() requires a Snapshot."))
            snap = pos[0]
            self._check_instance_writable(inst, "Restore")
            if snap.structure_name != inst.struct_def.qualified_name:
                raise _StallSignal(
                    UypoStall(
                        "Snapshot_Schema_Mismatch",
                        "Restore",
                        f"Snapshot is for '{snap.structure_name}', not '{inst.struct_def.qualified_name}'.",
                    )
                )
            inst.fields = {k: _snapshot_encode(v) for k, v in snap.fields.items()}
            return inst

        if name == "Inspect":
            return UypoRecord(
                {
                    "Instance_ID": inst.instance_id,
                    "Structure": inst.struct_def.qualified_name,
                    "Checksum": inst.checksum(),
                    "Fields": UypoRecord(dict(inst.fields)),
                }
            )

        if name == "To_Record":
            return UypoRecord(dict(inst.fields))

        raise _StallSignal(UypoStall("Unknown_Method", inst.struct_def.qualified_name, f"Unknown method '{name}'."))

    def _call_text_method(self, s: str, name: str, pos: list[Any]) -> Any:
        if name == "To_Number":
            try:
                return float(s) if "." in s else int(s)
            except ValueError as exc:
                raise _StallSignal(UypoStall("Invalid_Number", "Text.To_Number", s)) from exc
        if name == "Trim":
            return s.strip()
        if name == "Lower":
            return s.lower()
        if name == "Upper":
            return s.upper()
        if name == "Length":
            return len(s)
        if name == "Contains":
            return str(pos[0]) in s if pos else False
        if name == "Starts_With":
            return s.startswith(str(pos[0])) if pos else False
        if name == "Ends_With":
            return s.endswith(str(pos[0])) if pos else False
        if name == "Split":
            return s.split(str(pos[0]) if pos else None)
        if name == "Replace":
            if len(pos) < 2:
                raise _StallSignal(UypoStall("Invalid_Arguments", "Text.Replace", "Requires (Old, New)."))
            return s.replace(str(pos[0]), str(pos[1]))
        if name == "Slice":
            start = self._require_int(pos[0], "Text.Slice") if len(pos) > 0 and pos[0] is not None else 0
            end = self._require_int(pos[1], "Text.Slice") if len(pos) > 1 and pos[1] is not None else None
            return s[start:end]
        raise _StallSignal(UypoStall("Unknown_Method", "Text", f"Text has no method '{name}'."))

    def _call_list_method(
        self,
        lst: list[Any],
        name: str,
        pos: list[Any],
        lambdas: dict[str, ASTNode],
        call_env: Env,
    ) -> Any:
        if name == "Append":
            if len(pos) != 1:
                raise _StallSignal(UypoStall("Invalid_Arguments", "List.Append", "Append requires one element."))
            return [*lst, pos[0]]
        if name == "Concat":
            if len(pos) != 1 or not isinstance(pos[0], list):
                raise _StallSignal(UypoStall("Type_Error", "List.Concat", "Concat requires a List."))
            return [*lst, *pos[0]]
        if name == "Length":
            return len(lst)
        if name == "Is_Empty":
            return len(lst) == 0
        if name == "Contains":
            return bool(pos and any(uypo_equals(x, pos[0]) for x in lst))
        if name == "Join":
            sep = str(pos[0]) if pos else ""
            return sep.join(self._format_text_val(x) for x in lst)
        if name == "First":
            return lst[0] if lst else None
        if name == "Last":
            return lst[-1] if lst else None
        if name == "At":
            # Unlike Get(index, default), At preserves the v6 bounds stall.
            if len(pos) != 1 or type(pos[0]) is not int:
                raise _StallSignal(UypoStall("Type_Mismatch", "List.At", "Expected one integer index."))
            if not 0 <= pos[0] < len(lst):
                raise _StallSignal(UypoStall("Index_Out_Of_Bounds", "List.At", str(pos[0])))
            return lst[pos[0]]
        if name == "Get":
            if not pos:
                raise _StallSignal(UypoStall("Invalid_Arguments", "List.Get", "Get requires an index."))
            i = self._require_int(pos[0], "List.Get")
            return lst[i] if 0 <= i < len(lst) else (pos[1] if len(pos) > 1 else None)
        if name == "Slice":
            start = self._require_int(pos[0], "List.Slice") if len(pos) > 0 and pos[0] is not None else 0
            end = self._require_int(pos[1], "List.Slice") if len(pos) > 1 and pos[1] is not None else None
            return list(lst[start:end])
        if name == "Remove":
            return [x for x in lst if not uypo_equals(x, pos[0])] if pos else list(lst)
        if name == "Reverse":
            return list(reversed(lst))
        if name == "Unique":
            out: list[Any] = []
            for item in lst:
                if not any(uypo_equals(item, prev) for prev in out):
                    out.append(item)
            return out

        if name in ("Map", "Filter", "Find", "Any", "All") and len(lambdas) == 1:
            var_name, body_ast = next(iter(lambdas.items()))
            if name == "Map":
                return [self._eval_lambda_step(var_name, item, idx, body_ast, call_env) for idx, item in enumerate(lst)]
            if name == "Filter":
                kept: list[Any] = []
                for idx, item in enumerate(lst):
                    ok = self._eval_lambda_step(var_name, item, idx, body_ast, call_env)
                    self._assert_bool_or_propagate(ok, "Filter")
                    if ok:
                        kept.append(item)
                return kept
            if name == "Find":
                for idx, item in enumerate(lst):
                    ok = self._eval_lambda_step(var_name, item, idx, body_ast, call_env)
                    self._assert_bool_or_propagate(ok, "Find")
                    if ok:
                        return item
                return None
            if name in ("Any", "All"):
                for idx, item in enumerate(lst):
                    ok = self._eval_lambda_step(var_name, item, idx, body_ast, call_env)
                    self._assert_bool_or_propagate(ok, name)
                    if name == "Any" and ok:
                        return True
                    if name == "All" and not ok:
                        return False
                return name == "All"
        raise _StallSignal(UypoStall("Unknown_Method", "List", f"List has no method '{name}'."))

    def _eval_lambda_step(self, var_name: str, item: Any, idx: int, body_ast: ASTNode, parent_env: Env) -> Any:
        child = Env(parent=parent_env, label="lambda", frame_depth=self._current_frame_id())
        child.declare(var_name, item)
        child.declare("Item", item)
        child.declare("Index", idx)
        return self._eval_expr(body_ast, child)

    def _call_record_method(self, rec: UypoRecord, name: str, pos: list[Any]) -> Any:
        if name == "Has":
            return bool(pos and str(pos[0]) in rec.fields)
        if name == "Get":
            if not pos:
                return None
            key = str(pos[0])
            if key in rec.fields:
                return rec.fields[key]
            if len(pos) > 1:
                return pos[1]
            # Use the defining module, even when called from a newer project.
            # A v6.0 missing key triggers .Try(...), an explicit Null does not.
            owner = self.workspace.modules.get(self._current_module_name)
            if owner is not None and owner.language == "6.0":
                raise _StallSignal(UypoStall("Unknown_Key", "Record.Get", key))
            return None
        if name == "Keys":
            return list(rec.fields.keys())
        if name == "Values":
            return list(rec.fields.values())
        if name == "Entries":
            return [UypoRecord({"Key": k, "Value": v}) for k, v in rec.fields.items()]
        if name == "Set":
            if len(pos) < 2:
                raise _StallSignal(UypoStall("Invalid_Arguments", "Record.Set", "Requires (Key, Value)."))
            updated = dict(rec.fields)
            updated[str(pos[0])] = pos[1]
            return UypoRecord(updated)
        if name == "Merge":
            if len(pos) != 1 or not isinstance(pos[0], UypoRecord):
                raise _StallSignal(UypoStall("Type_Error", "Record.Merge", "Requires another Record."))
            merged = dict(rec.fields)
            merged.update(pos[0].fields)
            return UypoRecord(merged)
        if name == "Length":
            return len(rec.fields)
        raise _StallSignal(UypoStall("Unknown_Method", "Record", f"Record has no method '{name}'."))

    def _call_sketch_method(self, sk: UypoSketch, name: str, pos: list[Any]) -> Any:
        if name == "Has":
            return bool(pos and str(pos[0]) in sk.fields)
        if name == "Fields":
            return list(sk.fields.keys())
        if name == "Inspect":
            return UypoRecord(
                {"Sketch_ID": sk.sketch_id, "Name": sk.name, "Fields": UypoRecord(dict(sk.fields))}
            )
        if name == "Crystallize":
            if len(pos) != 1:
                raise _StallSignal(
                    UypoStall("Invalid_Arguments", "Sketch.Crystallize", "Requires a Structure or -> Structure reference.")
                )
            target = pos[0]
            if isinstance(target, UypoReference):
                target = self.workspace.resolve_structure(target.path_str, self._current_module_name)
            elif isinstance(target, str):
                target = self.workspace.resolve_structure(target, self._current_module_name)
            if not isinstance(target, StructureDef):
                raise _StallSignal(UypoStall("Unknown_Structure", "Sketch.Crystallize", "Target is not a registered Structure."))
            target_fields = self._collect_struct_fields(target)
            lower_map = {k.lower(): k for k in target_fields}
            mapped: dict[str, Any] = {}
            for k, v in sk.fields.items():
                if k in target_fields:
                    mapped[k] = v
                elif k.lower() in lower_map:
                    mapped[lower_map[k.lower()]] = v
                elif target.extensible:
                    mapped[k] = v
            return self.instantiate(target, (), mapped)
        raise _StallSignal(UypoStall("Unknown_Method", "Sketch", f"Sketch has no method '{name}'."))

    def _call_approx_method(self, ap: UypoApprox, name: str, pos: list[Any]) -> Any:
        if name == "Width":
            return ap.high - ap.low
        if name == "Midpoint":
            return ap.center
        if name == "Contains":
            if not pos:
                return False
            x = pos[0]
            if _is_number(x):
                return ap.low <= float(x) <= ap.high
            if isinstance(x, UypoApprox):
                return ap.low <= x.low and x.high <= ap.high
            return False
        if name == "Overlaps":
            if not pos:
                return False
            x = pos[0]
            if isinstance(x, (UypoApprox, UypoBand)):
                return not (ap.high < x.low or x.high < ap.low)
            if _is_number(x):
                return ap.low <= float(x) <= ap.high
            return False
        raise _StallSignal(UypoStall("Unknown_Method", "Approx", f"Approx has no method '{name}'."))

    def _call_band_method(self, band: UypoBand, name: str, pos: list[Any]) -> Any:
        if name == "Contains":
            if not pos:
                return False
            x = pos[0]
            if _is_number(x):
                return band.low <= float(x) <= band.high
            if isinstance(x, UypoApprox):
                if band.low <= x.low and x.high <= band.high:
                    return True
                if x.high < band.low or x.low > band.high:
                    return False
                ps = UypoProductiveStall(
                    reason="Uncertain_Band_Membership",
                    yield_note=f"Interval [{x.low}..{x.high}] partially overlaps Band('{band.label}', {band.low}..{band.high}).",
                )
                self.workspace.productive_stalls.append(ps)
                return ps
            return False
        if name == "Overlaps":
            return bool(pos and isinstance(pos[0], (UypoBand, UypoApprox)) and not (band.high < pos[0].low or pos[0].high < band.low))
        if name == "Above":
            return bool(pos and _is_number(pos[0]) and band.low > float(pos[0]))
        if name == "Below":
            return bool(pos and _is_number(pos[0]) and band.high < float(pos[0]))
        raise _StallSignal(UypoStall("Unknown_Method", "Band", f"Band has no method '{name}'."))

    def _call_host_method(
        self,
        host: HostBridge,
        name: str,
        pos: list[Any],
        named: dict[str, Any],
    ) -> Any:
        if name == "Has_Capability":
            return bool(pos and host.has_capability(str(pos[0])))
        if name == "Emit":
            self._check_external_allowed("Emit", "Host.Emit")
            val = pos[0] if pos else named.get("Value")
            host.emitted.append(val)
            if host.emit_sink is not None:
                host.emit_sink(val)
            self.workspace.emit_event("host_emit", {"value": to_plain_data(val)})
            return val
        if name == "Invoke_Tool":
            self._check_external_allowed("External_Tool", "Host.Invoke_Tool")
            tool_name = str(named.get("Name", pos[0] if pos else ""))
            raw_args = named.get("Args", pos[1] if len(pos) > 1 else UypoRecord({}))
            args_dict = (
                raw_args.fields
                if isinstance(raw_args, UypoRecord)
                else (dict(raw_args) if isinstance(raw_args, Mapping) else {})
            )
            handler = host.tool_handlers.get(tool_name)
            if handler is None:
                return UypoStall(
                    reason="Missing_Capability",
                    source="Host.Invoke_Tool",
                    detail=f"No allowlisted Host tool handler wired for '{tool_name}'.",
                )
            return handler(args_dict)
        if name == "Now":
            self._check_external_allowed("Clock", "Host.Now")
            import datetime

            return datetime.datetime.now(datetime.timezone.utc).isoformat()
        raise _StallSignal(UypoStall("Unknown_Method", "Host", f"Host has no method '{name}'."))

    def _register_workspace_rule(self, rule: InvariantRule) -> UypoRecord:
        self._check_effect_writable(0, f"Workspace invariant '{rule.name}'")
        inv = self.workspace.invariant_engine
        # If invariants are first registered mid-program at top level, capture a clean pre-registration snapshot
        if self._tx_depth == 0 and self._top_level_rollback is None:
            self._top_level_rollback = self._begin_atomic_snapshot(self.workspace.root_env)
        try:
            inv.register(rule)
        except (PermissionError, ValueError) as exc:
            raise _StallSignal(
                UypoStall("Invariant_Tampering_Forbidden", "Workspace", str(exc))
            ) from exc
        inv.record_registration_baseline(self, rule)
        return UypoRecord(rule.to_summary())

    def _call_workspace_method(
        self,
        ws: WorkspaceState,
        name: str,
        pos: list[Any] | None = None,
        named: dict[str, Any] | None = None,
    ) -> Any:
        pos = list(pos or ())
        named = dict(named or {})
        if name == "Stalls":
            return list(ws.stalls)
        if name == "Productive_Stalls":
            return list(ws.productive_stalls)
        if name == "Bindings":
            return UypoRecord({k: self._value_type_name(v) for k, v in ws.root_env.bindings.items()})
        if name == "Instances":
            return list(ws.instances.values())
        if name == "Invariants":
            return [UypoRecord(r.to_summary()) for r in ws.invariant_engine.rules()]
        if name == "Check_Invariants":
            viols = ws.invariant_engine.check_commit_invariants(self, operation="Manual_Check")
            return UypoRecord({
                "Passed": len(viols) == 0,
                "Checked_Count": len([r for r in ws.invariant_engine.rules() if r.enabled and r.kind not in ("Precondition", "Postcondition")]),
                "Violations": [UypoRecord(v.to_dict()) for v in viols],
            })
        if name == "Lock_Invariants":
            self._check_effect_writable(0, "Workspace.Lock_Invariants")
            ws.invariant_engine.lock()
            return True
        if name == "Remove_Invariant":
            self._check_effect_writable(0, "Workspace.Remove_Invariant")
            rname = str(named.get("Name", pos[0] if pos else ""))
            try:
                return ws.invariant_engine.remove(rname)
            except PermissionError as exc:
                raise _StallSignal(UypoStall("Invariant_Tampering_Forbidden", "Workspace", str(exc))) from exc
        if name == "Add_Invariant":
            rname = str(named.get("Name", pos[0] if len(pos) > 0 else "")).strip()
            check = named.get("Check", pos[1] if len(pos) > 1 else None)
            if not rname or check is None:
                raise _StallSignal(UypoStall("Invalid_Arguments", "Workspace.Add_Invariant", "Requires Name and Check."))
            scope_raw = named.get("Scope", named.get("Scope_Type"))
            scope_type = (
                scope_raw.path_str if isinstance(scope_raw, UypoReference)
                else (scope_raw.qualified_name if isinstance(scope_raw, StructureDef) else (str(scope_raw) if scope_raw else None))
            )
            rule = InvariantRule(
                name=rname,
                kind="Invariant",
                check=check,
                scope_type=scope_type,
                expected=str(named.get("Expected", f"Invariant '{rname}' must hold")),
                description=str(named.get("Description", "")),
                protected=bool(named.get("Protected", True)),
            )
            return self._register_workspace_rule(rule)
        if name == "Add_Conservation":
            rname = str(named.get("Name", pos[0] if len(pos) > 0 else "")).strip()
            if not rname:
                raise _StallSignal(UypoStall("Invalid_Arguments", "Workspace.Add_Conservation", "Requires Name."))
            scope_raw = named.get("Scope", named.get("Scope_Type"))
            scope_type = (
                scope_raw.path_str if isinstance(scope_raw, UypoReference)
                else (scope_raw.qualified_name if isinstance(scope_raw, StructureDef) else (str(scope_raw) if scope_raw else None))
            )
            mode = str(named.get("Mode", "Preserve"))
            target = named.get("Target")
            rule = InvariantRule(
                name=rname,
                kind="Conservation",
                scope_type=scope_type,
                field_name=str(named["Field"]) if named.get("Field") else (str(named["Field_Name"]) if named.get("Field_Name") else None),
                measure=named.get("Measure"),
                conservation_mode=mode,
                target=float(target) if target is not None else None,
                tolerance=float(named.get("Tolerance", 0.0)),
                filter_fn=named.get("Filter"),
                expected=str(named.get("Expected", f"Conservation '{rname}' ({mode})")),
                description=str(named.get("Description", "")),
                protected=bool(named.get("Protected", True)),
            )
            return self._register_workspace_rule(rule)
        if name == "Add_Precondition":
            rname = str(named.get("Name", pos[0] if len(pos) > 0 else "")).strip()
            op = str(named.get("Operation", pos[1] if len(pos) > 1 else "")).strip()
            check = named.get("Check", pos[2] if len(pos) > 2 else None)
            if not rname or not op or check is None:
                raise _StallSignal(UypoStall("Invalid_Arguments", "Workspace.Add_Precondition", "Requires Name, Operation, and Check."))
            rule = InvariantRule(
                name=rname,
                kind="Precondition",
                operation=op,
                check=check,
                expected=str(named.get("Expected", f"Precondition '{rname}' on {op}")),
                description=str(named.get("Description", "")),
                protected=bool(named.get("Protected", True)),
            )
            return self._register_workspace_rule(rule)
        if name == "Add_Postcondition":
            rname = str(named.get("Name", pos[0] if len(pos) > 0 else "")).strip()
            op = str(named.get("Operation", pos[1] if len(pos) > 1 else "")).strip()
            check = named.get("Check", pos[2] if len(pos) > 2 else None)
            if not rname or not op or check is None:
                raise _StallSignal(UypoStall("Invalid_Arguments", "Workspace.Add_Postcondition", "Requires Name, Operation, and Check."))
            rule = InvariantRule(
                name=rname,
                kind="Postcondition",
                operation=op,
                check=check,
                expected=str(named.get("Expected", f"Postcondition '{rname}' on {op}")),
                description=str(named.get("Description", "")),
                protected=bool(named.get("Protected", True)),
            )
            return self._register_workspace_rule(rule)
        if name == "Add_Relational":
            rname = str(named.get("Name", pos[0] if len(pos) > 0 else "")).strip()
            check = named.get("Check", pos[1] if len(pos) > 1 else None)
            if not rname or check is None:
                raise _StallSignal(UypoStall("Invalid_Arguments", "Workspace.Add_Relational", "Requires Name and Check."))
            raw_scopes = named.get("Scopes", named.get("Scope_Types", [])) or []
            scopes: list[str] = []
            for s in raw_scopes:
                if isinstance(s, UypoReference):
                    scopes.append(s.path_str)
                elif isinstance(s, StructureDef):
                    scopes.append(s.qualified_name)
                else:
                    scopes.append(str(s))
            rule = InvariantRule(
                name=rname,
                kind="Relational",
                check=check,
                scope_types=tuple(scopes),
                expected=str(named.get("Expected", f"Relational constraint '{rname}'")),
                description=str(named.get("Description", "")),
                protected=bool(named.get("Protected", True)),
            )
            return self._register_workspace_rule(rule)
        if name == "Add_Temporal":
            rname = str(named.get("Name", pos[0] if len(pos) > 0 else "")).strip()
            if not rname:
                raise _StallSignal(UypoStall("Invalid_Arguments", "Workspace.Add_Temporal", "Requires Name."))
            scope_raw = named.get("Scope", named.get("Scope_Type"))
            scope_type = (
                scope_raw.path_str if isinstance(scope_raw, UypoReference)
                else (scope_raw.qualified_name if isinstance(scope_raw, StructureDef) else (str(scope_raw) if scope_raw else None))
            )
            raw_prec = named.get("Precedence", []) or []
            prec_tuples: list[tuple[Any, ...]] = []
            for item in raw_prec:
                if isinstance(item, (list, tuple)) and len(item) >= 2:
                    prec_tuples.append(tuple(item))
                elif isinstance(item, UypoRecord):
                    prec_tuples.append((
                        item.fields.get("Before"),
                        item.fields.get("After"),
                        float(item.fields.get("Min_Gap", 0.0)),
                    ))
            rule = InvariantRule(
                name=rname,
                kind="Temporal",
                scope_type=scope_type,
                check=named.get("Check"),
                id_field=str(named.get("ID_Field", "Task_ID")),
                start_field=str(named.get("Start_Field", "Start")),
                end_field=str(named.get("End_Field", "End")),
                duration_field=str(named["Duration_Field"]) if named.get("Duration_Field") else None,
                deadline_field=str(named["Deadline_Field"]) if named.get("Deadline_Field") else None,
                clock_field=str(named["Clock_Field"]) if named.get("Clock_Field") else None,
                resource_field=str(named["Resource_Field"]) if named.get("Resource_Field") else None,
                precedence=tuple(prec_tuples),
                no_overlap=bool(named.get("No_Overlap", False)),
                expected=str(named.get("Expected", f"Temporal constraint '{rname}'")),
                description=str(named.get("Description", "")),
                protected=bool(named.get("Protected", True)),
            )
            return self._register_workspace_rule(rule)
        if name == "Add_Uncertain":
            rname = str(named.get("Name", pos[0] if len(pos) > 0 else "")).strip()
            if not rname:
                raise _StallSignal(UypoStall("Invalid_Arguments", "Workspace.Add_Uncertain", "Requires Name."))
            scope_raw = named.get("Scope", named.get("Scope_Type"))
            scope_type = (
                scope_raw.path_str if isinstance(scope_raw, UypoReference)
                else (scope_raw.qualified_name if isinstance(scope_raw, StructureDef) else (str(scope_raw) if scope_raw else None))
            )
            rule = InvariantRule(
                name=rname,
                kind="Uncertain",
                scope_type=scope_type,
                check=named.get("Check"),
                left_expr=named.get("Left"),
                right_expr=named.get("Right"),
                operator=str(named.get("Operator", ">=")),
                uncertain_mode=str(named.get("Mode", "Must_Hold")),
                margin=float(named.get("Margin", 0.0)),
                expected=str(named.get("Expected", f"Uncertain constraint '{rname}'")),
                description=str(named.get("Description", "")),
                protected=bool(named.get("Protected", True)),
            )
            return self._register_workspace_rule(rule)
        if name == "Solve_Constraints":
            prob_obj = named.get("Problem", pos[0] if pos else None)
            if prob_obj is None:
                raise _StallSignal(UypoStall("Invalid_Arguments", "Workspace.Solve_Constraints", "Requires Problem."))
            backend = str(named.get("Backend", pos[1] if len(pos) > 1 else "deterministic"))
            try:
                spec = problem_from_uypo(prob_obj)
                solved = solve_constraints(spec, backend=backend)
                return result_to_uypo_record(solved)
            except ValueError as exc:
                raise _StallSignal(UypoStall("Constraint_Solver_Error", "Workspace.Solve_Constraints", str(exc))) from exc
        if name == "Inspect":
            return UypoRecord({
                "Bindings": UypoRecord(dict(ws.root_env.bindings)),
                "Modules": [f"{m.name}@{m.version}" for m in ws.modules.values()],
                "Instance_Count": len(ws.instances),
                "Snapshot_Count": len(ws.snapshots),
                "Productive_Stall_Count": len(ws.productive_stalls),
                "Invariant_Count": len(ws.invariant_engine.rules()),
            })
        raise _StallSignal(UypoStall("Unknown_Method", "Workspace", f"Workspace has no method '{name}'."))

    # ------------------------------------------------------------------
    # Type & Formatting Helpers
    # ------------------------------------------------------------------

    def _value_type_name(self, val: Any) -> str:
        if val is None:
            return "Null"
        if isinstance(val, bool):
            return "Boolean"
        if _is_number(val):
            return "Number"
        if isinstance(val, str):
            return "Text"
        if isinstance(val, list):
            return "List"
        if isinstance(val, UypoRecord):
            return "Record"
        if isinstance(val, UypoInstance):
            return val.struct_def.qualified_name
        if isinstance(val, UypoStall):
            return "Stall"
        if isinstance(val, UypoProductiveStall):
            return "Productive_Stall"
        if isinstance(val, UypoSemanticProposal):
            return "Semantic_Proposal"
        if isinstance(val, UypoApprox):
            return "Approx"
        if isinstance(val, UypoBand):
            return "Band"
        if isinstance(val, UypoSketch):
            return "Sketch"
        if isinstance(val, UypoSnapshot):
            return "Snapshot"
        if isinstance(val, UypoReference):
            return "Reference"
        if isinstance(val, UypoLogic):
            return "Logic"
        return type(val).__name__

    def _check_is_type(self, val: Any, ref: Any) -> bool:
        if isinstance(ref, UypoReference):
            target = ref.path_str
        elif isinstance(ref, StructureDef):
            target = ref.qualified_name
        elif isinstance(ref, str):
            target = ref
        else:
            return False

        builtin_checks: dict[str, Callable[[Any], bool]] = {
            "Stall": lambda v: isinstance(v, UypoStall),
            "Productive_Stall": lambda v: isinstance(v, UypoProductiveStall),
            "Semantic_Proposal": lambda v: isinstance(v, UypoSemanticProposal),
            "Approx": lambda v: isinstance(v, UypoApprox),
            "Band": lambda v: isinstance(v, UypoBand),
            "Sketch": lambda v: isinstance(v, UypoSketch),
            "Number": _is_number,
            "Text": lambda v: isinstance(v, str),
            "Boolean": lambda v: isinstance(v, bool),
            "Null": lambda v: v is None,
            "List": lambda v: isinstance(v, list),
            "Record": lambda v: isinstance(v, UypoRecord),
            "Snapshot": lambda v: isinstance(v, UypoSnapshot),
            "Reference": lambda v: isinstance(v, UypoReference),
            "Logic": lambda v: isinstance(v, UypoLogic),
            "Instance": lambda v: isinstance(v, UypoInstance),
            "Any": lambda _v: True,
        }
        if target in builtin_checks:
            return builtin_checks[target](val)
        if isinstance(val, UypoInstance):
            cur: StructureDef | None = val.struct_def
            visited = set()
            while cur is not None and cur.qualified_name not in visited:
                visited.add(cur.qualified_name)
                if cur.qualified_name == target or cur.name == target:
                    return True
                cur = (
                    self.workspace.resolve_structure(cur.parent_name, cur.module_name)
                    if cur.parent_name
                    else None
                )
        return False

    def _format_text_val(self, val: Any) -> str:
        if val is None:
            return "Null"
        if isinstance(val, bool):
            return "True" if val else "False"
        if isinstance(val, str):
            return val
        if isinstance(val, UypoApprox):
            return f"{val.low}..{val.high}"
        if isinstance(val, UypoBand):
            return f"Band({val.label}: {val.low}..{val.high})"
        if isinstance(val, UypoInstance):
            return f"{val.struct_def.name}({val.instance_id})"
        return str(val)


# ----------------------------------------------------------------------
# Standalone Self-Test & CLI
# ----------------------------------------------------------------------


def _run_selftest() -> int:
    failures = 0

    def check(label: str, cond: bool, detail: str = "") -> None:
        nonlocal failures
        status = "PASS" if cond else "FAIL"
        if not cond:
            failures += 1
        print(f"[{status}] {label:<30} {detail}")

    # 1. Core structs, snapshot, diff & transaction rollback
    ev = UypoEvaluator()
    res = ev.eval_source(
        """
Structure Chamber : Extensible {
    Title   : Text
    Tension : Number = 0
}
C := Chamber.New(Title = "Porch", Tension = 2)
Snap := C.Snapshot(Label = "Init")
C.Tension = 5
Diff_Rec := C.Diff(Snap)
Tx_Res := Transaction {
    C.Tension = 99
    Must False Else "Forced_Abort"
}
(
    After_Tx = C.Tension,
    Diff_To  = Diff_Rec.Tension.To,
    Tx_Stall = Tx_Res.Is(-> Stall)
)
""",
        mode="Strict",
    )
    check(
        "struct_diff_and_tx_rollback",
        isinstance(res, UypoRecord)
        and res.fields["After_Tx"] == 5
        and res.fields["Diff_To"] == 5
        and res.fields["Tx_Stall"] is True,
        f"result={to_plain_data(res)}",
    )

    # 2. Epistemic immunity: Try/On_Stall catches Stall but NOT Productive_Stall
    res2 = ev.eval_source(
        """
Caught := Try {
    (10 / 0)
} On_Stall {
    It.Reason
}
Immune := Try {
    Productive_Stall(Reason = "Benevolence_Vs_Mischief", Yield = "Keep open")
} On_Stall {
    "SHOULD_NOT_CATCH"
}
(Caught = Caught, Immune_Is_PS = Immune.Is(-> Productive_Stall))
""",
        mode="Strict",
    )
    check(
        "epistemic_immunity",
        isinstance(res2, UypoRecord)
        and res2.fields["Caught"] == "Division_By_Zero"
        and res2.fields["Immune_Is_PS"] is True,
        f"result={to_plain_data(res2)}",
    )

    # 3. v6.1 Imprecision: Approx arithmetic, overlap -> Productive_Stall, Band & Sketch.Crystallize
    res3 = ev.eval_source(
        """
Structure Table {
    Legs : Number
    Top  : Text
    Note : Text = "draft"
}
A := 3..5
B := 4..6
C := 8..10
Disjoint_Cmp := A < C
Overlap_Cmp  := A < B
Dim_Light    := Band("Dim", Low = 0.1, High = 0.35)
Sketch Bench : legs = 4, top = "flat"
Missing_Val  := Bench.NonExistentField
Real_Table   := Bench.Crystallize(-> Table)
(
    Sum_High     = (A + B).High,
    Disjoint     = Disjoint_Cmp,
    Overlap_PS   = Overlap_Cmp.Is(-> Productive_Stall),
    In_Band      = Dim_Light.Contains(0.25),
    Missing_Null = Missing_Val == Null,
    Table_Legs   = Real_Table.Legs,
    Table_Top    = Real_Table.Top
)
""",
        mode="Strict",
    )
    check(
        "v61_imprecision_and_sketch",
        isinstance(res3, UypoRecord)
        and res3.fields["Sum_High"] == 11.0
        and res3.fields["Disjoint"] is True
        and res3.fields["Overlap_PS"] is True
        and res3.fields["In_Band"] is True
        and res3.fields["Missing_Null"] is True
        and res3.fields["Table_Legs"] == 4
        and res3.fields["Table_Top"] == "flat",
        f"result={to_plain_data(res3)}",
    )

    # 4. External_In_Transaction blocked cleanly
    res4 = ev.eval_source(
        """
Transaction {
    Host.Emit("should fail inside tx")
}
""",
        mode="Strict",
    )
    check(
        "external_in_transaction",
        isinstance(res4, UypoStall) and res4.reason == "External_In_Transaction",
        f"reason={res4.reason if isinstance(res4, UypoStall) else res4}",
    )

    # A stored Logic and its alias must keep sharing the same captured counter.
    closure_result = ev.eval_source(
        """
Structure Callback_Box { Jobs: List<Logic> = [] }
Function Make_Counter() -> Logic {
    Count := 0
    {
        Count = Count + 1
        Count
    }
}
Counter := Make_Counter()
Box := Callback_Box.New([Counter])
Aborted := Transaction {
    Box.Jobs.First().Run()
    Must False Else "Abort_Counter"
}
[Aborted.Reason, Counter.Run(), Box.Jobs.First().Run()]
""",
        mode="Strict",
    )
    check("stored_logic_rollback", closure_result == ["Abort_Counter", 1, 2], str(closure_result))

    total = 5
    print(f"\nEvaluator selftest: {total - failures}/{total} passed.")
    return 0 if failures == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Uypocessor Uypocode v6.1 AST Evaluator CLI.")
    ap.add_argument("file", nargs="?", help="Optional .uypo file to execute directly.")
    ap.add_argument("--mode", default="Strict", choices=("Strict", "Guided", "Open"))
    ap.add_argument("--selftest", action="store_true", help="Run built-in evaluator self-tests.")
    args = ap.parse_args()

    if args.selftest:
        return _run_selftest()
    if not args.file:
        ap.print_help()
        return 2

    path = Path(args.file)
    ev = UypoEvaluator()
    out = ev.eval_source(path.read_text(encoding="utf-8"), mode=args.mode, source_name=str(path))
    print(json.dumps(to_plain_data(out), indent=2))
    return 1 if isinstance(out, UypoStall) else 0


if __name__ == "__main__":
    raise SystemExit(main())
