#!/usr/bin/env python3
"""
processor.py — Uypocode v6 FIFO Cognitive Processor Kernel Host.

Connects `uypo_parser.py` (Lark LALR(1) + CNL + AST projector) and `workspace_db.py`
(SQLite WAL machine workspace + persistent FIFO queue + append-only audit log)
with the `Processor_Kernel` mechanics:

  1. Normalized Confidence Gate (`Confidence_Threshold`, default 0.50):
     Accumulates genuinely underspecified fragments into a Clarification_Chunk
     until `ornith-1.5:9b` reaches the threshold and passes Lark verification,
     while letting standalone commands and conversational questions execute
     cleanly without being poisoned by prior stalls.
  2. Silent Action Commits (`quiet` mode on by default):
     Any committed workspace action (declaration, binding, instance creation,
     field write, snapshot) counts as an output without chattering on every turn.
  3. Focus Pointer (`Focus_Pointer`):
     A persistent Workspace memory address + label + description that tracks the
     active binding, instance, or stall and steers the Context Slicer.
  4. Productive Stalls & Passive Background Sweeper:
     Unresolved friction is held as persistent `Productive_Stall` records rather
     than hard rejections, and revisited passively on idle.
  5. Hardcoded Deterministic Python Seed Evaluator:
     Executes Canonical v6 and ergonomic CNL fast-paths directly in Python +
     SQLite (0 LLM tokens).

Usage:
  python processor.py --db workspace.db
  python processor.py --db workspace.db --ollama-model ornith-1.5:9b --threshold 0.50
  python processor.py --db workspace.db --no-ollama
  python processor.py --db workspace.db --manual --quiet-off
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, Sequence
import urllib.error
import urllib.request

from rich.console import Console
from rich.table import Table

from uypo_parser import (
    ASTNode,
    ArgNode,
    AssignStmt,
    BinaryOp,
    BindStmt,
    BoolLiteral,
    CallExpr,
    DictionaryDecl,
    ExecutionRoute,
    ExprNode,
    ExprStmt,
    FieldAccess,
    FunctionDecl,
    IfExpr,
    ImportDecl,
    ListLiteral,
    LogicLiteral,
    ModuleNode,
    MustStmt,
    NullLiteral,
    NumberLiteral,
    ParseResult,
    RecordLiteral,
    RelationDecl,
    ReturnStmt,
    StmtNode,
    StringLiteral,
    StructureDecl,
    TrailingBlockExpr,
    TransactionExpr,
    TryExpr,
    UnaryOp,
    UypoParser,
    VarRef,
    WhenExpr,
    WhileExpr,
    classify_route,
    project_for_llm,
    render_canonical,
)
from workspace_db import WorkspaceDB

console = Console()


# =============================================================================
# 1. Epistemic Helpers & Control Signals
# =============================================================================

def _stall(reason: str, detail: str, source: str = "Processor", resume_hint: str = "") -> dict[str, Any]:
    out = {"__uypo__": "Stall", "reason": reason, "source": source, "detail": detail}
    if resume_hint:
        out["resume_hint"] = resume_hint
    return out


def _is_stall(val: Any) -> bool:
    return isinstance(val, dict) and val.get("__uypo__") == "Stall"


def _is_productive_stall(val: Any) -> bool:
    return isinstance(val, dict) and val.get("__uypo__") == "Productive_Stall"


def _is_instance_ref(val: Any) -> bool:
    return isinstance(val, dict) and val.get("__uypo__") == "InstanceRef"


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _clamp01(val: float) -> float:
    return max(0.0, min(1.0, float(val)))


class _ReturnSignal(Exception):
    def __init__(self, value: Any) -> None:
        self.value = value


class _BreakSignal(Exception):
    def __init__(self, value: Any = None) -> None:
        self.value = value


class _SkipSignal(Exception):
    pass


# =============================================================================
# 2. Soft CLI Pre-Normalizer & Markdown Uypocode Extractor
# =============================================================================

def _insert_equals_in_with_clause(raw_args: str) -> str:
    """Converts `Level 5, Unit "liters"` -> `Level = 5, Unit = "liters"`."""
    parts = re.split(r',(?=(?:[^"]*"[^"]*")*[^"]*$)', raw_args)
    fixed: list[str] = []
    for part in parts:
        chunk = part.strip()
        if not chunk:
            continue
        if "=" not in chunk:
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s+(.+)$", chunk)
            if m:
                chunk = f"{m.group(1)} = {m.group(2)}"
        fixed.append(chunk)
    return ", ".join(fixed)


def soft_normalize_cli_input(text: str) -> str:
    """Relaxes common single-line CLI ergonomics before Lark parsing."""
    s = text.strip()
    if not s or "\n" in s or "{" in s:
        return s

    # "What is X?" or "Show X"
    m = re.match(r"^(?:what\s+is|show|print)\s+`?([A-Za-z_][A-Za-z0-9_.]*)`?\s*[?.]?\s*$", s, re.IGNORECASE)
    if m:
        return f"Host.Emit({m.group(1)})"

    # "Save X = 5", "Store X = 5", "Bind X = 5", "Let X = 5"
    m = re.match(
        r"^(?:save|store|bind|let|var|variable)\s+`?([A-Za-z_][A-Za-z0-9_]*)`?\s*(?:=|:=|as|to|be)\s*(.+?)\s*\.?\s*$",
        s,
        re.IGNORECASE,
    )
    if m:
        return f"{m.group(1)} := {m.group(2).strip()}"

    # "New variable X" / "New variable X = 5" / "Create variable X"
    m = re.match(
        r"^(?:new|create|declare|define)\s+(?:a\s+)?(?:variable|var|binding)\s+`?([A-Za-z_][A-Za-z0-9_]*)`?(?:\s*(?:=|:=|as|to|with\s+value)\s*(.+?))?\s*\.?\s*$",
        s,
        re.IGNORECASE,
    )
    if m:
        val = m.group(2).strip() if m.group(2) else "Null"
        return f"{m.group(1)} := {val}"

    # "Set Target.Field to Expr" or "Set X to Expr"
    m = re.match(
        r"^set\s+`?([A-Za-z_][A-Za-z0-9_.]*)`?\s+(?:to|=)\s+(.+?)\s*\.?\s*$",
        s,
        re.IGNORECASE,
    )
    if m:
        target, expr = m.group(1), m.group(2).strip()
        if "." in target:
            return f"{target} = {expr}"
        return f"{target} := {expr}"

    # "Increase/Decrease Target by Expr"
    m = re.match(
        r"^(increase|decrease)\s+`?([A-Za-z_][A-Za-z0-9_.]*)`?\s+by\s+(.+?)\s*\.?\s*$",
        s,
        re.IGNORECASE,
    )
    if m:
        op = "+" if m.group(1).lower() == "increase" else "-"
        return f"{m.group(2)} = {m.group(2)} {op} {m.group(3).strip()}"

    # "Create Var as a new Struct with Field Val, ..." (with optional `=`)
    m = re.match(
        r"^create\s+`?([A-Za-z_][A-Za-z0-9_]*)`?\s+as\s+a\s+new\s+`?([A-Za-z_][A-Za-z0-9_.]*)`?(?:\s+with\s+(.+?))?\s*\.?\s*$",
        s,
        re.IGNORECASE,
    )
    if m:
        var, struct_name, args = m.groups()
        if args:
            return f"{var} := {struct_name}.New({_insert_equals_in_with_clause(args)})"
        return f"{var} := {struct_name}.New()"

    # Common typo: `Target.Field := Expr` -> `Target.Field = Expr`
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_.]*)\s*:=\s*(.+)$", s)
    if m:
        return f"{m.group(1)} = {m.group(2)}"

    return s


def extract_uypocode_from_markdown(md_text: str) -> str:
    """Extracts fenced ```uypocode or ```uypo blocks from a Markdown document."""
    blocks = re.findall(r"```(?:uypocode|uypo)\s*\r?\n([\s\S]*?)```", md_text, re.IGNORECASE)
    return "\n\n".join(b.strip() for b in blocks if b.strip())


# =============================================================================
# 3. Single-Model Confidence-Gated Ollama Adapter (ornith-1.5:9b)
# =============================================================================

@dataclass(frozen=True)
class ConfidenceAssessment:
    confidence: float           # Normalized [0.0, 1.0]
    action_uypo: str            # Candidate Canonical Uypocode v6 (may be "")
    thought: str                # Concise reasoning / friction description
    emit_text: str | None       # Optional user-facing line (for questions/help; None for silent edits)
    focus_address: str | None   # Suggested Focus_Pointer address/symbol
    focus_label: str | None     # Suggested Focus_Pointer label
    supersedes_prior: bool      # True if latest input is a fresh command unrelated to prior fragments
    provider_name: str
    raw_response: str = ""


class OrnithConfidenceProvider:
    """
    Fast, single-model local Ollama provider tailored for `ornith-1.5:9b`.

    Translates natural user input into Canonical Uypocode v6 actions OR concise
    conversational answers, returning a normalized confidence score [0.0, 1.0].
    All Uypocode actions are verified by Lark before touching the Workspace.
    """

    def __init__(
        self,
        model: str = "ornith-1.5:9b",
        base_url: str = "http://localhost:11434",
        timeout_sec: float = 45.0,
        keep_alive: str = "10m",
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec
        self.keep_alive = keep_alive
        self.name = f"ollama:{model}"

    def assess_chunk(
        self,
        latest_input: str,
        prior_fragments: Sequence[str],
        context_slice: str,
        focus_info: dict[str, Any],
        threshold: float,
        mode: str = "active",
    ) -> ConfidenceAssessment:
        role_note = (
            "You are revisiting an open background Productive_Stall against updated workspace state."
            if mode == "passive_sweep"
            else "You are the semantic translator for a live Uypocode v6 workspace processor."
        )

        prior_block = ""
        if prior_fragments:
            joined_prior = "\n".join(f"  - {frag}" for frag in prior_fragments)
            prior_block = (
                "PRIOR UNRESOLVED FRAGMENTS (only combine if LATEST INPUT clarifies them; "
                "ignore them and set supersedes_prior=true if LATEST INPUT is a new request):\n"
                f"{joined_prior}\n\n"
            )

        prompt = (
            f"{role_note}\n"
            f"Execution threshold: {threshold:.2f}.\n\n"
            "HOW TO RESPOND:\n"
            "Output ONLY a single JSON object with keys:\n"
            '{"confidence": 0.0..1.0, "action_uypo": "<valid Uypocode v6 or empty>", '
            '"thought": "<1 concise sentence>", "emit_text": null or "<direct reply if user asked a question>", '
            '"focus_address": null or "<symbol>", "focus_label": null or "<short label>", '
            '"supersedes_prior": true or false}\n\n'
            "IMPORTANT WORKSPACE RULES:\n"
            "- Top-level Session variables DO NOT need prior declaration or a namespace! "
            "Creating or saving any variable is simply `X := 5` or `X := Null` or `Note := \"hello\"`.\n"
            "- Mutating an existing instance field is `Obj.Field = Value`.\n"
            "- Creating a new structure is `Structure Thing : Extensible { Field: Type = Default }`.\n"
            "- Creating an instance is `T := Thing.New(Field = Value)`.\n"
            "- If the user greets you or asks a general question, set confidence >= 0.85, leave action_uypo empty, "
            "and put a brief helpful answer in emit_text.\n"
            "- If the user asks to perform a clear workspace edit (binding, creating, modifying, inspecting), "
            "set confidence >= 0.80, emit the exact Canonical v6 in action_uypo, and leave emit_text null.\n"
            "- ONLY set confidence below threshold when the user's intent is genuinely ambiguous or missing a required target/value.\n"
            "- Never fabricate capabilities listed in DOES_NOT_GRANT.\n\n"
            "EXAMPLES:\n"
            'Input: "Hello, can you help me?"\n'
            'JSON: {"confidence": 0.92, "action_uypo": "", "thought": "User greeted and asked for help.", '
            '"emit_text": "Ready. You can bind variables (e.g. X := 5), create structures, or describe changes in plain English.", '
            '"focus_address": null, "focus_label": null, "supersedes_prior": true}\n\n'
            'Input: "Save X=5"\n'
            'JSON: {"confidence": 0.95, "action_uypo": "X := 5", "thought": "Bind top-level variable X to 5.", '
            '"emit_text": null, "focus_address": "binding:X", "focus_label": "X", "supersedes_prior": true}\n\n'
            'Input: "New Variable X"\n'
            'JSON: {"confidence": 0.88, "action_uypo": "X := Null", "thought": "Initialize new workspace binding X to Null.", '
            '"emit_text": null, "focus_address": "binding:X", "focus_label": "X", "supersedes_prior": true}\n\n'
            'Input: "raise it a bit"\n'
            'JSON: {"confidence": 0.25, "action_uypo": "", "thought": "Unclear which variable or field to raise and by how much.", '
            '"emit_text": null, "focus_address": null, "focus_label": null, "supersedes_prior": false}\n\n'
            f"FOCUS POINTER: {json.dumps(focus_info, ensure_ascii=False)}\n\n"
            f"CONTEXT SLICE:\n{context_slice or '(empty workspace)'}\n\n"
            f"{prior_block}"
            f"LATEST INPUT:\n{latest_input}\n\n"
            "JSON:"
        )

        payload = json.dumps({
            "model": self.model,
            "prompt": prompt,
            "format": "json",
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": 0.1,
                "num_predict": 320,
            },
        }).encode("utf-8")

        req = urllib.request.Request(
            f"{self.base_url}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Ollama ({self.model}) request failed: {exc}") from exc

        raw = str(data.get("response", "")).strip()
        parsed = self._parse_json_response(raw)

        try:
            conf = _clamp01(float(parsed.get("confidence", 0.0)))
        except (TypeError, ValueError):
            conf = 0.0

        action = str(parsed.get("action_uypo") or "").strip()
        fence = re.match(r"^```(?:uypocode|uypo)?\s*\n([\s\S]*?)\n```$", action)
        if fence:
            action = fence.group(1).strip()

        emit_raw = parsed.get("emit_text")
        emit_text = str(emit_raw).strip() if emit_raw not in (None, "", "null") else None

        return ConfidenceAssessment(
            confidence=conf,
            action_uypo=action,
            thought=str(parsed.get("thought") or "").strip(),
            emit_text=emit_text,
            focus_address=(str(parsed["focus_address"]).strip() if parsed.get("focus_address") else None),
            focus_label=(str(parsed["focus_label"]).strip() if parsed.get("focus_label") else None),
            supersedes_prior=bool(parsed.get("supersedes_prior", False)),
            provider_name=self.name,
            raw_response=raw,
        )

    @staticmethod
    def _parse_json_response(raw: str) -> dict[str, Any]:
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            pass
        m = re.search(r"\{[\s\S]*\}", raw)
        if m:
            try:
                obj = json.loads(m.group(0))
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                pass
        return {
            "confidence": 0.0,
            "action_uypo": "",
            "thought": f"Non-JSON response from model: {raw[:140]}",
            "emit_text": None,
            "supersedes_prior": False,
        }


# =============================================================================
# 4. Core Uypocode FIFO Processor
# =============================================================================

_BUILTIN_KERNEL_SEED = """
Dictionary Processor_Kernel {
    "Bootstrap cognitive loop for FIFO Uypocode processing with Focus_Pointer and Confidence_Gate"
    Version  = "0.1.0"
    Language = "6.0"
    Mode     = Guided
    Requires = ["Emit", "Semantic_Provider"]
    Exports  = [Focus_Pointer, Confidence_Gate, Clarification_Chunk]

    Boundary {
        Models = "FIFO instruction routing, confidence-gated clarification, focus addressing, and passive Productive_Stall sweeping"
        Does_Not_Grant = ["Ledger_History_Rewrite", "Silent_Capability_Escalation", "Unverified_Syntax_Commit"]
    }

    Structure Focus_Pointer : Extensible {
        "Memory address with label and description steering the Context Slicer"
        Address     : Text = "workspace:root"
        Label       : Text = "Root"
        Description : Text = "Top-level workspace view"
        Pinned      : Boolean = False
    }

    Structure Confidence_Gate {
        "Normalized confidence threshold gating semantic action execution"
        Threshold            : Number = 0.50
        Last_Confidence      : Number = 0.0
        Max_Refinement_Loops : Number = 3
        Quiet_Actions        : Boolean = True
    }

    Structure Clarification_Chunk : Extensible {
        "Accumulated user fragments held as unresolved friction until confidence meets threshold"
        Fragments   : List<Text> = []
        Confidence  : Number = 0.0
        Pass_Count  : Number = 0
        Status      : Text = "Accumulating"
        Notes       : Text = ""
    }
}
"""


class UypoProcessor:
    def __init__(
        self,
        db_path: str = "workspace.db",
        ollama_model: str | None = "ornith-1.5:9b",
        ollama_url: str = "http://localhost:11434",
        cli_mode: str = "guided",
        confidence_threshold: float = 0.50,
        quiet_actions: bool = True,
        confirm_proposals: bool = False,
        max_refinement_loops: int = 3,
        max_steps: int = 5_000,
        idle_sweep_sec: float = 12.0,
        passive_sweep: bool = True,
    ) -> None:
        self.db_path = db_path
        self.db = WorkspaceDB(db_path)
        self.db.conn.close()
        self.db.conn = sqlite3.connect(db_path, check_same_thread=False, timeout=15.0)
        self.db.conn.row_factory = sqlite3.Row
        self.db.conn.execute("PRAGMA foreign_keys = ON")
        self.db.conn.execute("PRAGMA journal_mode = WAL")
        self.db.conn.execute("PRAGMA busy_timeout = 5000")

        self._db_lock = threading.RLock()
        self._llm_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._sweeper_thread: threading.Thread | None = None
        self._last_activity_ts = time.monotonic()

        self.parser = UypoParser()
        self.provider = (
            OrnithConfidenceProvider(model=ollama_model, base_url=ollama_url)
            if ollama_model and ollama_model.lower() not in ("off", "none", "false")
            else None
        )

        self.cli_mode = cli_mode.lower()
        self.confidence_threshold = _clamp01(confidence_threshold)
        self.quiet_actions = quiet_actions
        self.confirm_proposals = confirm_proposals
        self.max_refinement_loops = max(1, int(max_refinement_loops))
        self.max_steps = max_steps
        self.idle_sweep_sec = max(2.0, float(idle_sweep_sec))
        self.passive_sweep_enabled = passive_sweep and (self.provider is not None)

        self._callables: dict[str, RelationDecl | FunctionDecl] = {}
        self._denied_boundaries: set[str] = set()
        self._step_counter = 0
        self._emitted_outputs: list[Any] = []

        self._active_chunk_stall_id: str | None = None
        self._sweep_cursor_ids: dict[str, float] = {}

        self._bootstrap_kernel()

    # -------------------------------------------------------------------------
    # Bootstrap & Registry Hydration
    # -------------------------------------------------------------------------

    def _bootstrap_kernel(self) -> None:
        with self._db_lock:
            self._hydrate_registry_cache()
            if self.db.get_structure("Focus_Pointer") is None:
                res = self.parser.parse_canonical(_BUILTIN_KERNEL_SEED)
                if res.ok and res.ast is not None:
                    for item in res.ast.items:
                        self._eval_item(item, seq=0, env=None)

            exists, fp_val = self.db.get_binding("Focus_Pointer")
            if not exists or not _is_instance_ref(fp_val):
                fp_ref = self._instantiate("Focus_Pointer", (), seq=0, env=None)
                if _is_instance_ref(fp_ref):
                    self.db.set_binding("Focus_Pointer", fp_ref)

            exists, cg_val = self.db.get_binding("Confidence_Gate")
            if not exists or not _is_instance_ref(cg_val):
                cg_ref = self._instantiate("Confidence_Gate", (), seq=0, env=None)
                if _is_instance_ref(cg_ref):
                    self.db.set_binding("Confidence_Gate", cg_ref)
                    cg_val = cg_ref
            if _is_instance_ref(cg_val):
                self._write_instance_field(cg_val, "Threshold", self.confidence_threshold, seq=0)
                self._write_instance_field(cg_val, "Quiet_Actions", self.quiet_actions, seq=0)

            self.db.set_binding("Confidence_Threshold", self.confidence_threshold)

    def _hydrate_registry_cache(self) -> None:
        self._callables.clear()
        self._denied_boundaries.clear()
        for src in self.db.all_registry_sources():
            r = self.parser.parse_canonical(src)
            if r.ok and r.ast is not None:
                for item in r.ast.items:
                    self._index_registry_node(item)

    def _index_registry_node(self, node: ASTNode) -> None:
        if isinstance(node, DictionaryDecl):
            if node.boundary and isinstance(node.boundary.does_not_grant, ListLiteral):
                for el in node.boundary.does_not_grant.elements:
                    if isinstance(el, StringLiteral):
                        self._denied_boundaries.add(el.value)
            for decl in node.declarations:
                self._index_registry_node(decl)
        elif isinstance(node, RelationDecl):
            key = f"{'.'.join(node.subject_path)}.{node.name}"
            self._callables[key] = node
            short_key = f"{node.subject_path[-1]}.{node.name}"
            self._callables.setdefault(short_key, node)
        elif isinstance(node, FunctionDecl):
            self._callables[node.name] = node

    # -------------------------------------------------------------------------
    # Focus Pointer & Confidence Gate Helpers
    # -------------------------------------------------------------------------

    def get_focus(self) -> dict[str, Any]:
        with self._db_lock:
            exists, fp_ref = self.db.get_binding("Focus_Pointer")
            if exists and _is_instance_ref(fp_ref):
                row = self.db.get_instance(fp_ref["instance_id"])
                if row is not None:
                    return json.loads(row["payload_json"])
            return {"Address": "workspace:root", "Label": "Root", "Description": "Top-level workspace", "Pinned": False}

    def set_focus(
        self,
        address: str,
        label: str | None = None,
        description: str | None = None,
        *,
        force: bool = False,
        pinned: bool | None = None,
    ) -> dict[str, Any]:
        with self._db_lock:
            exists, fp_ref = self.db.get_binding("Focus_Pointer")
            if not (exists and _is_instance_ref(fp_ref)):
                return {}
            row = self.db.get_instance(fp_ref["instance_id"])
            if row is None:
                return {}
            fields = json.loads(row["payload_json"])
            if fields.get("Pinned") and not force:
                return fields

            fields["Address"] = address
            if label is not None:
                fields["Label"] = label
            if description is not None:
                fields["Description"] = description
            if pinned is not None:
                fields["Pinned"] = pinned
            self.db.update_instance_fields(fp_ref["instance_id"], fields)
            return fields

    def set_threshold(self, value: float) -> float:
        clamped = _clamp01(value)
        with self._db_lock:
            self.confidence_threshold = clamped
            self.db.set_binding("Confidence_Threshold", clamped)
            exists, cg_ref = self.db.get_binding("Confidence_Gate")
            if exists and _is_instance_ref(cg_ref):
                self._write_instance_field(cg_ref, "Threshold", clamped, seq=0)
        return clamped

    def _record_last_confidence(self, value: float) -> None:
        exists, cg_ref = self.db.get_binding("Confidence_Gate")
        if exists and _is_instance_ref(cg_ref):
            self._write_instance_field(cg_ref, "Last_Confidence", round(_clamp01(value), 4), seq=0)

    def touch_activity(self) -> None:
        self._last_activity_ts = time.monotonic()

    # -------------------------------------------------------------------------
    # Focused Context Slicer (Focus_Pointer -> Compact Prompt Slice)
    # -------------------------------------------------------------------------

    def build_focused_slice(self, max_registry_chars: int = 1800, max_ws_chars: int = 1400) -> str:
        with self._db_lock:
            focus = self.get_focus()
            focus_addr = str(focus.get("Address", ""))
            focus_label = str(focus.get("Label", ""))

            target_struct: str | None = None
            if focus_addr.startswith("inst-"):
                row = self.db.get_instance(focus_addr)
                if row is not None:
                    target_struct = row["structure_name"]
            elif focus_addr.startswith("struct:"):
                target_struct = focus_addr.split(":", 1)[1]
            elif focus_label:
                exists, bval = self.db.get_binding(focus_label)
                if exists and _is_instance_ref(bval):
                    target_struct = bval["structure_name"]

            loaded_mods: list[ModuleNode] = []
            for src in self.db.all_registry_sources():
                r = self.parser.parse_canonical(src)
                if r.ok and r.ast is not None:
                    loaded_mods.append(r.ast)

            reg_slice = ""
            if loaded_mods:
                full_proj = project_for_llm(loaded_mods, max_chars=max_registry_chars)
                if "# [TRUNCATED" in full_proj and target_struct:
                    focus_symbols = {target_struct, "Focus_Pointer", "Confidence_Gate"}
                    reg_slice = project_for_llm(
                        loaded_mods, focus_symbols=focus_symbols, max_chars=max_registry_chars
                    )
                else:
                    reg_slice = full_proj

            ws_lines: list[str] = ["ACTIVE WORKSPACE STATE:"]
            if focus_addr.startswith("inst-"):
                frow = self.db.get_instance(focus_addr)
                if frow is not None:
                    ws_lines.append(
                        f"  [FOCUSED] {focus_label or focus_addr} ({frow['structure_name']}, id={focus_addr}): {frow['payload_json']}"
                    )

            bindings = self.db.list_bindings()
            inst_map = {r["instance_id"]: r for r in self.db.list_instances()}
            for name, val in bindings.items():
                if name in ("Focus_Pointer", "Confidence_Gate", "Last_Stall"):
                    continue
                if _is_instance_ref(val):
                    if val["instance_id"] == focus_addr:
                        continue
                    irow = inst_map.get(val["instance_id"])
                    fields = irow["payload_json"] if irow else "{}"
                    line = f"  {name} ({val['structure_name']}, id={val['instance_id']}): {fields}"
                else:
                    line = f"  {name} = {json.dumps(val, ensure_ascii=False)}"
                if sum(len(x) for x in ws_lines) + len(line) > max_ws_chars - 300:
                    ws_lines.append("  # [WORKSPACE TRUNCATED]")
                    break
                ws_lines.append(line)

            stalls = self.db.list_epistemic(kind="Productive_Stall", status="Persistent")[:3]
            if stalls:
                ws_lines.append("OPEN PRODUCTIVE STALLS:")
                for st in stalls:
                    p = json.loads(st["payload_json"])
                    snippet = str(p.get("Source_Text") or p.get("Yield") or "")[:120]
                    conf = float(p.get("Confidence", 0.0))
                    ws_lines.append(f"  {st['record_id']} (conf={conf:.2f}, reason={p.get('Reason')}): {snippet}")

            ws_slice = "\n".join(ws_lines)
            return "\n\n".join(part for part in (reg_slice, ws_slice) if part)

    # -------------------------------------------------------------------------
    # Stage 1: Parse & Enqueue (FIFO Ingestion)
    # -------------------------------------------------------------------------

    def ingest(self, source: str, *, from_file: bool = False) -> list[int]:
        self.touch_activity()
        raw = source.strip()
        if not raw:
            return []

        candidate_text = raw
        if not from_file and self.cli_mode != "strict":
            candidate_text = soft_normalize_cli_input(raw)

        res = self.parser.parse(candidate_text, surface="auto")

        # 1) Valid Canonical or Precise English -> enqueue each item in strict FIFO order
        if res.ok and res.ast is not None:
            # Explicit executable input detaches active fuzzy clarification buffer
            # (any earlier Productive_Stall remains persisted in DB for passive sweeping).
            if not from_file and "Last_Stall" not in candidate_text:
                self._active_chunk_stall_id = None

            seqs: list[int] = []
            with self._db_lock:
                for item in res.ast.items:
                    canon = render_canonical(item)
                    single_mod = ModuleNode(items=(item,))
                    single_res = ParseResult(
                        ok=True,
                        surface=res.surface,
                        ast=single_mod,
                        canonical_source=canon,
                    )
                    decision = classify_route(single_res)
                    seq = self.db.enqueue(
                        surface="Precise_English" if res.surface == "cnl" else "Canonical",
                        route=decision.route.value,
                        raw_source=canon,
                        canonical_source=canon,
                        ast_dict=item.to_dict(),
                    )
                    seqs.append(seq)
            return seqs

        # 2) File loads and Strict CLI mode stay strictly atomic
        if from_file or self.cli_mode == "strict":
            diag = res.diagnostics[0].to_stall_dict()
            with self._db_lock:
                rec_id = self.db.add_epistemic("Stall", "Active", diag)
                self.db.log(self.db.next_tick(), None, "Parser", "PARSE_STALL", {"record_id": rec_id, **diag})
                self.db.commit()
            console.print(f"[red]Stall ({rec_id}):[/red] {diag['reason']} — {diag['detail']}")
            return []

        # 3) Guided / Open CLI mode: enqueue latest input alongside prior fragments (kept separate!)
        with self._db_lock:
            chunk_payload = self._build_or_extend_chunk_payload(raw)
            seq = self.db.enqueue(
                surface="Natural_Prose",
                route=ExecutionRoute.LLM_SEMANTIC.value,
                raw_source=raw,
                canonical_source=None,
                ast_dict=chunk_payload,
            )
        return [seq]

    def _build_or_extend_chunk_payload(self, new_fragment: str) -> dict[str, Any]:
        """Collects prior unresolved fragments (capped at 4) while keeping latest_fragment distinct."""
        prior_fragments: list[str] = []
        stall_id = self._active_chunk_stall_id
        pass_count = 0

        if stall_id:
            rec = self.db.get_epistemic(stall_id)
            if rec is not None and rec["kind"] == "Productive_Stall" and rec["status"] == "Persistent":
                prev = json.loads(rec["payload_json"])
                prev_frags = prev.get("Fragments")
                if isinstance(prev_frags, list):
                    prior_fragments = [str(x) for x in prev_frags][-4:]
                elif prev.get("Source_Text"):
                    prior_fragments = [str(prev["Source_Text"])]
                pass_count = int(prev.get("Pass_Count", 0))
            else:
                stall_id = None
                self._active_chunk_stall_id = None

        return {
            "kind": "Clarification_Chunk",
            "stall_id": stall_id,
            "prior_fragments": prior_fragments,
            "latest_fragment": new_fragment,
            "fragments": [*prior_fragments, new_fragment][-5:],
            "pass_count": pass_count,
        }

    def clear_active_chunk(self) -> None:
        self._active_chunk_stall_id = None

    def load_path(self, path_str: str) -> list[int]:
        """Loads a .uypo file, a .md file (extracting ```uypocode blocks), or a directory of files."""
        target = Path(path_str)
        if not target.exists():
            console.print(f"[red]Path not found: {target}[/red]")
            return []

        if target.is_dir():
            files = sorted([p for p in target.iterdir() if p.suffix.lower() in (".uypo", ".md")])
        else:
            files = [target]

        all_seqs: list[int] = []
        for f in files:
            content = f.read_text(encoding="utf-8")
            if f.suffix.lower() == ".md":
                content = extract_uypocode_from_markdown(content)
                if not content:
                    continue
            seqs = self.ingest(content, from_file=True)
            all_seqs.extend(seqs)
        return all_seqs

    # -------------------------------------------------------------------------
    # Stage 2: FIFO Worker Step (Deterministic Python vs. Confidence-Gated LLM)
    # -------------------------------------------------------------------------

    def step_once(self) -> dict[str, Any] | None:
        with self._db_lock:
            row = self.db.claim_next_pending()
        if row is None:
            return None

        seq = int(row["seq"])
        route = row["route"]

        if route == ExecutionRoute.DETERMINISTIC_LOCAL.value and row["canonical_source"]:
            return self._run_deterministic_row(row, seq)

        return self._run_confidence_gated_llm(row, seq)

    def drain(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        while True:
            out = self.step_once()
            if out is None:
                break
            results.append(out)
        return results

    def _run_deterministic_row(self, row: sqlite3.Row, seq: int) -> dict[str, Any]:
        with self._db_lock:
            tick = self.db.next_tick()
            self._step_counter = 0
            self._emitted_outputs.clear()

            parsed = self.parser.parse_canonical(row["canonical_source"])
            if not parsed.ok or parsed.ast is None or not parsed.ast.items:
                err = _stall("Reparse_Failed", "Queued canonical source failed Lark re-parse.")
                self.db.finish_queue_item(seq, "Stalled", err)
                self.db.log(tick, seq, "Python_Strict", "STALL", err)
                self.db.commit()
                return {"seq": seq, "status": "Stalled", "result": err, "silent": False, "emitted": []}

            item = parsed.ast.items[0]
            result = self._eval_item(item, seq, env=None)
            emitted = list(self._emitted_outputs)

            if _is_stall(result):
                rec_id = self.db.add_epistemic("Stall", "Active", result, source_seq=seq)
                self.db.finish_queue_item(seq, "Stalled", result)
                self.db.log(tick, seq, "Python_Strict", "STALL", {"record_id": rec_id, **result})
                self.db.commit()
                return {"seq": seq, "status": "Stalled", "result": result, "silent": False, "emitted": emitted}

            self.db.finish_queue_item(seq, "Done", result)
            self.db.log(tick, seq, "Python_Strict", "COMMITTED", {"result": result})
            self.db.commit()

            is_action = isinstance(
                item,
                (DictionaryDecl, StructureDecl, RelationDecl, FunctionDecl, ImportDecl, BindStmt, AssignStmt),
            )
            if isinstance(item, ExprStmt) and isinstance(item.expr, CallExpr) and isinstance(item.expr.callee, FieldAccess):
                if item.expr.callee.attr in ("Restore", "Delete", "Snapshot"):
                    is_action = True
            silent = self.quiet_actions and is_action and not emitted
            return {"seq": seq, "status": "Done", "result": result, "silent": silent, "emitted": emitted}

    def _run_confidence_gated_llm(self, row: sqlite3.Row, seq: int) -> dict[str, Any]:
        ast_meta = json.loads(row["ast_json"]) if row["ast_json"] else {}
        is_passive = bool(ast_meta.get("passive_sweep"))
        existing_stall_id = ast_meta.get("stall_id")
        latest_input = str(ast_meta.get("latest_fragment") or row["raw_source"])
        prior_fragments = list(ast_meta.get("prior_fragments") or [])
        all_fragments = list(ast_meta.get("fragments") or [*prior_fragments, latest_input])
        pass_count = int(ast_meta.get("pass_count", 0)) + 1

        if self.provider is None:
            return self._upsert_productive_stall(
                seq=seq,
                stall_id=existing_stall_id,
                fragments=all_fragments,
                confidence=0.0,
                pass_count=pass_count,
                reason="Awaiting_Semantic_Provider",
                yield_note="Held as Productive_Stall (Ollama offline). Rephrase in CNL/v6 or enable ornith-1.5:9b.",
                notes="Clarification chunk persisted in Workspace.",
                is_passive=is_passive,
            )

        context_slice = self.build_focused_slice()
        focus_info = self.get_focus()
        threshold = self.confidence_threshold

        with self._llm_lock:
            try:
                assessment = self.provider.assess_chunk(
                    latest_input=latest_input,
                    prior_fragments=prior_fragments,
                    context_slice=context_slice,
                    focus_info=focus_info,
                    threshold=threshold,
                    mode="passive_sweep" if is_passive else "active",
                )
            except Exception as exc:
                return self._upsert_productive_stall(
                    seq=seq,
                    stall_id=existing_stall_id,
                    fragments=all_fragments,
                    confidence=0.0,
                    pass_count=pass_count,
                    reason="Semantic_Provider_Unavailable",
                    yield_note="Ollama call interrupted; thought held safely in Productive_Stall.",
                    notes=str(exc),
                    is_passive=is_passive,
                )

        with self._db_lock:
            tick = self.db.next_tick()
            self._record_last_confidence(assessment.confidence)
            if assessment.focus_address:
                self.set_focus(
                    assessment.focus_address,
                    label=assessment.focus_label or assessment.focus_address,
                    description=assessment.thought[:120] if assessment.thought else None,
                )

        # If the user moved on to a fresh unrelated thought, detach old stall so it doesn't poison this turn
        effective_stall_id = None if assessment.supersedes_prior else existing_stall_id
        effective_fragments = [latest_input] if assessment.supersedes_prior else all_fragments
        if assessment.supersedes_prior and not is_passive:
            self._active_chunk_stall_id = None

        # Gate Check 1: Conversational / Help reply above threshold with no workspace mutation needed
        if assessment.confidence >= threshold and not assessment.action_uypo and assessment.emit_text:
            with self._db_lock:
                self.db.finish_queue_item(
                    seq,
                    "Done",
                    {"confidence": assessment.confidence, "emit_text": assessment.emit_text, "thought": assessment.thought},
                )
                self.db.log(
                    tick,
                    seq,
                    "LLM_Semantic",
                    "CONVERSATIONAL_REPLY",
                    {"confidence": assessment.confidence, "emit_text": assessment.emit_text},
                )
                if effective_stall_id:
                    self.db.update_epistemic_status(effective_stall_id, "Resolved")
                    if self._active_chunk_stall_id == effective_stall_id:
                        self._active_chunk_stall_id = None
                self.db.commit()
            return {
                "seq": seq,
                "status": "Done",
                "confidence": assessment.confidence,
                "silent": False,
                "emitted": [assessment.emit_text],
            }

        # Gate Check 2: Confidence below threshold or nothing actionable produced -> Productive_Stall
        if assessment.confidence < threshold or not assessment.action_uypo:
            return self._upsert_productive_stall(
                seq=seq,
                stall_id=effective_stall_id,
                fragments=effective_fragments,
                confidence=assessment.confidence,
                pass_count=pass_count,
                reason="Clarifying",
                yield_note=(
                    f"Confidence {assessment.confidence:.2f} < {threshold:.2f} — "
                    "add more context or let passive sweep revisit."
                ),
                notes=assessment.thought,
                draft_uypo=assessment.action_uypo,
                is_passive=is_passive,
            )

        # Gate Check 3: Mandatory Lark loopback syntax verification
        verified = self.parser.parse_canonical(assessment.action_uypo)
        if not verified.ok or verified.ast is None or not verified.ast.items:
            diag_msg = verified.diagnostics[0].message if verified.diagnostics else "Invalid Canonical v6"
            if not is_passive and pass_count < self.max_refinement_loops:
                refined_input = (
                    f"{latest_input}\n"
                    f"[Fix syntax error from prior draft `{assessment.action_uypo}`: {diag_msg}]"
                )
                with self._db_lock:
                    self.db.finish_queue_item(
                        seq,
                        "Done",
                        {"refining_pass": pass_count, "confidence": assessment.confidence, "reason": diag_msg},
                    )
                    self.db.log(
                        tick,
                        seq,
                        "LLM_Semantic",
                        "REFINEMENT_REQUEUE",
                        {"pass": pass_count, "confidence": assessment.confidence, "error": diag_msg},
                    )
                    re_seq = self.db.enqueue(
                        surface="LLM_Feedback",
                        route=ExecutionRoute.LLM_SEMANTIC.value,
                        raw_source=refined_input,
                        canonical_source=None,
                        ast_dict={
                            "kind": "Clarification_Chunk",
                            "stall_id": effective_stall_id,
                            "prior_fragments": [] if assessment.supersedes_prior else prior_fragments,
                            "latest_fragment": refined_input,
                            "fragments": effective_fragments,
                            "pass_count": pass_count,
                            "passive_sweep": False,
                        },
                    )
                    self.db.commit()
                return {"seq": seq, "status": "Done", "requeued_seq": re_seq, "silent": True, "emitted": []}

            return self._upsert_productive_stall(
                seq=seq,
                stall_id=effective_stall_id,
                fragments=effective_fragments,
                confidence=assessment.confidence,
                pass_count=pass_count,
                reason="Draft_Friction",
                yield_note="Draft did not satisfy Canonical v6 grammar; preserved as Productive_Stall.",
                notes=f"{assessment.thought} | Parser: {diag_msg}",
                draft_uypo=assessment.action_uypo,
                is_passive=is_passive,
            )

        # Gate Passed: Confidence >= Threshold AND Lark Verified!
        canonical_action = render_canonical(verified.ast)
        proposal_payload = {
            "__uypo__": "Semantic_Proposal",
            "source_text": latest_input,
            "proposed_canonical": canonical_action,
            "confidence": round(assessment.confidence, 4),
            "threshold": threshold,
            "thought": assessment.thought,
            "provider": assessment.provider_name,
        }

        with self._db_lock:
            if self.confirm_proposals:
                prop_id = self.db.add_epistemic("Semantic_Proposal", "Pending", proposal_payload, source_seq=seq)
                self.db.finish_queue_item(seq, "Waiting_Proposal", proposal_payload, proposal_id=prop_id)
                self.db.log(tick, seq, "LLM_Semantic", "PROPOSAL_PENDING", {"proposal_id": prop_id, **proposal_payload})
                self.db.commit()
                return {
                    "seq": seq,
                    "status": "Waiting_Proposal",
                    "proposal_id": prop_id,
                    "result": proposal_payload,
                    "silent": False,
                    "emitted": [],
                }

            prop_id = self.db.add_epistemic("Semantic_Proposal", "Accepted", proposal_payload, source_seq=seq)
            self.db.finish_queue_item(
                seq,
                "Done",
                {"accepted_proposal": prop_id, "confidence": assessment.confidence, "canonical": canonical_action},
                proposal_id=prop_id,
            )
            self.db.log(tick, seq, "LLM_Semantic", "CONFIDENCE_GATE_PASSED", {"proposal_id": prop_id, **proposal_payload})

            if effective_stall_id:
                self.db.update_epistemic_status(effective_stall_id, "Resolved")
                if self._active_chunk_stall_id == effective_stall_id:
                    self._active_chunk_stall_id = None

            enqueued_seqs: list[int] = []
            for item in verified.ast.items:
                item_canon = render_canonical(item)
                new_seq = self.db.enqueue(
                    surface="LLM_Feedback",
                    route=ExecutionRoute.DETERMINISTIC_LOCAL.value,
                    raw_source=item_canon,
                    canonical_source=item_canon,
                    ast_dict=item.to_dict(),
                )
                enqueued_seqs.append(new_seq)
            self.db.commit()

        emitted = [assessment.emit_text] if assessment.emit_text else []
        return {
            "seq": seq,
            "status": "Done",
            "proposal_id": prop_id,
            "confidence": assessment.confidence,
            "enqueued_actions": enqueued_seqs,
            "canonical": canonical_action,
            "silent": self.quiet_actions and not emitted,
            "emitted": emitted,
        }

    def _upsert_productive_stall(
        self,
        *,
        seq: int,
        stall_id: str | None,
        fragments: list[str],
        confidence: float,
        pass_count: int,
        reason: str,
        yield_note: str,
        notes: str,
        draft_uypo: str = "",
        is_passive: bool = False,
    ) -> dict[str, Any]:
        combined = "\n".join(fragments)
        ps_payload = {
            "__uypo__": "Productive_Stall",
            "Reason": reason,
            "Yield": yield_note,
            "Source_Text": combined,
            "Fragments": fragments,
            "Confidence": round(_clamp01(confidence), 4),
            "Threshold": self.confidence_threshold,
            "Pass_Count": pass_count,
            "Draft_Uypo": draft_uypo,
            "Notes": notes,
        }

        with self._db_lock:
            tick = self.db.next_tick()
            if stall_id and self.db.get_epistemic(stall_id) is not None:
                rec_id = stall_id
                ps_payload["Record_ID"] = rec_id
                self.db.conn.execute(
                    "UPDATE epistemic_records SET payload_json = ?, source_seq = ? WHERE record_id = ?",
                    (json.dumps(ps_payload, sort_keys=True, ensure_ascii=False), seq, rec_id),
                )
            else:
                rec_id = self.db.add_epistemic("Productive_Stall", "Persistent", ps_payload, source_seq=seq)
                ps_payload["Record_ID"] = rec_id
                self.db.conn.execute(
                    "UPDATE epistemic_records SET payload_json = ? WHERE record_id = ?",
                    (json.dumps(ps_payload, sort_keys=True, ensure_ascii=False), rec_id),
                )

            self.db.set_binding("Last_Stall", ps_payload)
            self.db.finish_queue_item(seq, "Done", ps_payload)
            self.db.log(tick, seq, "LLM_Semantic", "PRODUCTIVE_STALL_HELD", ps_payload)
            self.db.commit()

            if not is_passive:
                self._active_chunk_stall_id = rec_id
                self.set_focus(
                    rec_id,
                    label=f"Stall:{reason[:16]}",
                    description=f"Holding unresolved chunk ({confidence:.2f}/{self.confidence_threshold:.2f}): {notes[:90]}",
                )

        return {
            "seq": seq,
            "status": "Done",
            "result": ps_payload,
            "productive_stall_id": rec_id,
            "silent": is_passive,
            "emitted": [],
        }

    # -------------------------------------------------------------------------
    # Passive Background Sweeper (Revisits Persistent Productive_Stalls on Idle)
    # -------------------------------------------------------------------------

    def start_passive_sweeper(self) -> None:
        if not self.passive_sweep_enabled or self._sweeper_thread is not None:
            return
        self._stop_event.clear()
        self._sweeper_thread = threading.Thread(
            target=self._sweeper_loop, name="uypo-passive-sweeper", daemon=True
        )
        self._sweeper_thread.start()

    def stop_passive_sweeper(self) -> None:
        self._stop_event.set()
        if self._sweeper_thread is not None:
            self._sweeper_thread.join(timeout=1.0)
            self._sweeper_thread = None

    def _sweeper_loop(self) -> None:
        while not self._stop_event.wait(timeout=1.5):
            if not self.passive_sweep_enabled or self.provider is None:
                continue
            idle_for = time.monotonic() - self._last_activity_ts
            if idle_for < self.idle_sweep_sec:
                continue
            self.sweep_one_stall()

    def sweep_one_stall(self, *, force: bool = False) -> dict[str, Any] | None:
        """Selects the least-recently-swept Persistent Productive_Stall and re-evaluates it passively."""
        if self.provider is None:
            return None

        with self._db_lock:
            stalls = self.db.list_epistemic(kind="Productive_Stall", status="Persistent")
            candidates: list[tuple[float, sqlite3.Row, dict[str, Any]]] = []
            now = time.monotonic()
            for r in stalls:
                p = json.loads(r["payload_json"])
                if not p.get("Source_Text"):
                    continue
                last_checked = self._sweep_cursor_ids.get(r["record_id"], 0.0)
                if not force and (now - last_checked < self.idle_sweep_sec):
                    continue
                candidates.append((last_checked, r, p))

            if not candidates:
                return None

            candidates.sort(key=lambda t: t[0])
            _, chosen, payload = candidates[0]
            rec_id = chosen["record_id"]
            self._sweep_cursor_ids[rec_id] = now

            frags = payload.get("Fragments") or [payload["Source_Text"]]
            seq = self.db.enqueue(
                surface="LLM_Feedback",
                route=ExecutionRoute.LLM_SEMANTIC.value,
                raw_source=str(payload["Source_Text"]),
                canonical_source=None,
                ast_dict={
                    "kind": "Clarification_Chunk",
                    "stall_id": rec_id,
                    "prior_fragments": frags[:-1],
                    "latest_fragment": frags[-1],
                    "fragments": frags,
                    "pass_count": int(payload.get("Pass_Count", 0)),
                    "passive_sweep": True,
                },
            )

        out = self.drain()
        return out[-1] if out else {"seq": seq, "status": "Done", "silent": True}

    # -------------------------------------------------------------------------
    # Proposal Resolution Gate
    # -------------------------------------------------------------------------

    def accept_proposal(self, proposal_id: str) -> list[int]:
        with self._db_lock:
            rec = self.db.get_epistemic(proposal_id)
            if rec is None or rec["kind"] != "Semantic_Proposal" or rec["status"] != "Pending":
                console.print(f"[red]No pending proposal found with ID '{proposal_id}'.[/red]")
                return []

            payload = json.loads(rec["payload_json"])
            canon = payload["proposed_canonical"]
            parsed = self.parser.parse_canonical(canon)
            if not parsed.ok or parsed.ast is None:
                console.print("[red]Stored proposal failed Lark re-verification.[/red]")
                return []

            self.db.update_epistemic_status(proposal_id, "Accepted")
            if rec["source_seq"] is not None:
                self.db.finish_queue_item(int(rec["source_seq"]), "Done", {"accepted_proposal": proposal_id})

            seqs: list[int] = []
            for item in parsed.ast.items:
                item_canon = render_canonical(item)
                seqs.append(
                    self.db.enqueue(
                        surface="LLM_Feedback",
                        route=ExecutionRoute.DETERMINISTIC_LOCAL.value,
                        raw_source=item_canon,
                        canonical_source=item_canon,
                        ast_dict=item.to_dict(),
                    )
                )
            return seqs

    def reject_proposal(self, proposal_id: str) -> None:
        with self._db_lock:
            rec = self.db.get_epistemic(proposal_id)
            if rec is None or rec["status"] != "Pending":
                console.print(f"[red]No pending proposal found with ID '{proposal_id}'.[/red]")
                return
            self.db.update_epistemic_status(proposal_id, "Rejected")
            if rec["source_seq"] is not None:
                self.db.finish_queue_item(int(rec["source_seq"]), "Rejected", {"rejected_proposal": proposal_id})
            self.db.log(
                self.db.next_tick(),
                rec["source_seq"],
                "Commit_Gate",
                "PROPOSAL_REJECTED",
                {"proposal_id": proposal_id},
            )
            self.db.commit()
        console.print(f"[yellow]Rejected {proposal_id}. Workspace untouched.[/yellow]")

    # -------------------------------------------------------------------------
    # Stage 3: Deterministic Python Seed Evaluator (Full v6 Fast-Path)
    # -------------------------------------------------------------------------

    def _tick_budget(self, source: str) -> dict[str, Any] | None:
        self._step_counter += 1
        if self._step_counter > self.max_steps:
            return _stall("Budget_Exceeded", f"Exceeded Max_Steps ({self.max_steps}).", source=source)
        return None

    def _lookup_var(self, name: str, env: list[dict[str, Any]] | None) -> tuple[bool, Any]:
        if env:
            for frame in reversed(env):
                if name in frame:
                    return True, frame[name]
        return self.db.get_binding(name)

    def _assign_var(
        self,
        name: str,
        val: Any,
        env: list[dict[str, Any]] | None,
        *,
        create: bool,
    ) -> dict[str, Any] | None:
        if env is not None:
            if create:
                if name in env[-1]:
                    return _stall("Duplicate_Binding", f"Binding '{name}' already declared in current block.")
                env[-1][name] = val
                return None
            for frame in reversed(env):
                if name in frame:
                    frame[name] = val
                    return None
        if create:
            self.db.set_binding(name, val)
            return None
        exists, _ = self.db.get_binding(name)
        if not exists and self.cli_mode == "strict":
            return _stall("Unknown_Binding", f"Binding '{name}' does not exist.")
        self.db.set_binding(name, val)
        return None

    def _eval_block(
        self,
        stmts: Sequence[StmtNode],
        seq: int,
        env: list[dict[str, Any]] | None,
        initial: dict[str, Any] | None = None,
    ) -> Any:
        scoped = list(env) if env is not None else []
        scoped.append(dict(initial) if initial else {})
        last_val: Any = None
        for stmt in stmts:
            if budget := self._tick_budget("Block"):
                return budget
            if isinstance(stmt, ExprStmt) and isinstance(stmt.expr, VarRef):
                if stmt.expr.name == "Break":
                    raise _BreakSignal(last_val)
                if stmt.expr.name == "Skip":
                    raise _SkipSignal()
            val = self._eval_item(stmt, seq, scoped)
            if _is_stall(val):
                return val
            last_val = val
        return last_val

    def _eval_item(self, node: ASTNode, seq: int, env: list[dict[str, Any]] | None) -> Any:
        if budget := self._tick_budget(type(node).__name__):
            return budget

        if isinstance(node, ImportDecl):
            name = ".".join(node.path)
            versions = [r[0] for r in self.db.conn.execute(
                "SELECT version FROM registry_modules WHERE module_name = ?", (name,)
            )]
            if not versions:
                return _stall("Missing_Module", f"Load {name} before importing it.", source="Import")
            if node.version is not None and node.version not in versions:
                return _stall("Version_Mismatch", f"{name} has versions {versions}.", source="Import")
            if node.alias or node.selective:
                return _stall("Unsupported_Import", "Use the v6.1 processor for scoped imports.", source="Import")
            return {"imported": name, "version": node.version, "alias": node.alias}

        if isinstance(node, DictionaryDecl):
            version = "0.0.0-draft"
            mode = "Strict"
            for k, v in node.properties:
                if k == "Version" and isinstance(v, StringLiteral):
                    version = v.value
                elif k == "Mode" and isinstance(v, VarRef):
                    mode = v.name
            self.db.save_module(node.name, version, render_canonical(node), node.to_dict())
            self._index_registry_node(node)
            for decl in node.declarations:
                if isinstance(decl, StructureDecl):
                    self._register_structure(decl, module_name=node.name, default_mode=mode)
            return {"registered_dictionary": f"{node.name}@{version}"}

        if isinstance(node, StructureDecl):
            self.db.save_module(f"Session.{node.name}", "0.0.0-draft", render_canonical(node), node.to_dict())
            self._register_structure(node, module_name="Session", default_mode="Strict")
            return {"registered_structure": node.name}

        if isinstance(node, (RelationDecl, FunctionDecl)):
            key = f"{'.'.join(node.subject_path)}.{node.name}" if isinstance(node, RelationDecl) else node.name
            self.db.save_module(f"Session.{key}", "0.0.0-draft", render_canonical(node), node.to_dict())
            self._index_registry_node(node)
            return {"registered_callable": key}

        if isinstance(node, ReturnStmt):
            val = self._eval_expr(node.value, seq, env) if node.value is not None else None
            raise _ReturnSignal(val)

        if isinstance(node, MustStmt):
            cond = self._eval_expr(node.condition, seq, env)
            if _is_stall(cond):
                return cond
            if not isinstance(cond, bool):
                return _stall("Type_Mismatch", "Must condition requires a strict Boolean.")
            if not cond:
                detail = "Assertion failed."
                if node.else_expr is not None:
                    msg_val = self._eval_expr(node.else_expr, seq, env)
                    if not _is_stall(msg_val):
                        detail = str(msg_val)
                return _stall("Assertion_Failed", detail, source="Must")
            return True

        if isinstance(node, BindStmt):
            val = self._eval_expr(node.value, seq, env)
            if _is_stall(val):
                return val
            err = self._assign_var(node.name, val, env, create=True)
            if err is not None:
                return err
            if env is None and node.name not in ("Focus_Pointer", "Confidence_Gate", "Last_Stall", "Confidence_Threshold"):
                if _is_instance_ref(val):
                    self.set_focus(
                        val["instance_id"],
                        label=node.name,
                        description=f"Instance of {val['structure_name']}",
                    )
                else:
                    self.set_focus(
                        f"binding:{node.name}",
                        label=node.name,
                        description=f"Workspace binding = {json.dumps(val, ensure_ascii=False)[:80]}",
                    )
            return {"bound": node.name, "value": val}

        if isinstance(node, AssignStmt):
            val = self._eval_expr(node.value, seq, env)
            if _is_stall(val):
                return val
            if isinstance(node.target, VarRef):
                err = self._assign_var(node.target.name, val, env, create=False)
                if err is not None:
                    return err
                if node.target.name == "Confidence_Threshold" and _is_number(val):
                    self.set_threshold(float(val))
                elif env is None and node.target.name not in ("Focus_Pointer", "Confidence_Gate", "Last_Stall"):
                    self.set_focus(
                        f"binding:{node.target.name}",
                        label=node.target.name,
                        description=f"Workspace binding = {json.dumps(val, ensure_ascii=False)[:80]}",
                    )
                return {"assigned": node.target.name, "value": val}
            if isinstance(node.target, FieldAccess):
                target_val = self._eval_expr(node.target.target, seq, env)
                if _is_stall(target_val):
                    return target_val
                return self._write_instance_field(target_val, node.target.attr, val, seq)
            return _stall("Invalid_Assign_Target", "Unsupported assignment target.")

        if isinstance(node, ExprStmt):
            return self._eval_expr(node.expr, seq, env)

        return {"note": f"Stored {type(node).__name__}"}

    def _register_structure(self, decl: StructureDecl, module_name: str, default_mode: str) -> None:
        mod_names = {m.name for m in decl.modifiers}
        mode = "Open" if "Open" in mod_names else ("Guided" if "Guided" in mod_names else default_mode)

        fields: dict[str, Any] = {}
        parent_extensible = False
        parent_read_only = False
        if decl.extends:
            parent_key = decl.extends.split(".")[-1]
            prow = self.db.get_structure(decl.extends) or self.db.get_structure(parent_key)
            if prow is not None:
                fields.update(json.loads(prow["fields_json"]))
                parent_extensible = bool(prow["extensible"])
                parent_read_only = bool(prow["read_only"])

        for f in decl.fields:
            prev_spec = fields.get(f.name, {})
            spec: dict[str, Any] = {
                "type": render_canonical(f.type_expr) if f.type_expr else prev_spec.get("type", "Any"),
                "required": f.default is None and "default" not in prev_spec,
            }
            if f.default is not None:
                spec["default"] = self._eval_expr(f.default, seq=0, env=None)
                spec["required"] = False
            elif "default" in prev_spec:
                spec["default"] = prev_spec["default"]
            fields[f.name] = spec

        self.db.save_structure(
            name=decl.name,
            module_name=module_name,
            parent_name=decl.extends,
            mode=mode,
            extensible=("Extensible" in mod_names) or parent_extensible,
            read_only=("Read_Only" in mod_names) or parent_read_only,
            abstract="Abstract" in mod_names,
            fields=fields,
        )

    def _write_instance_field(self, ref: Any, field_name: str, value: Any, seq: int) -> Any:
        if not _is_instance_ref(ref):
            return _stall("Type_Mismatch", f"Cannot set field '{field_name}' on non-Instance.")

        row = self.db.get_instance(ref["instance_id"])
        if row is None:
            return _stall("Deleted_Instance", f"Instance '{ref['instance_id']}' not found.")
        if row["read_only"]:
            return _stall("Read_Only_Violation", f"Instance '{ref['instance_id']}' is Read_Only.")

        struct = self.db.get_structure(row["structure_name"])
        schema = json.loads(struct["fields_json"]) if struct else {}
        fields = json.loads(row["payload_json"])

        if field_name not in schema and not bool(row["extensible"]):
            return _stall(
                "Unknown_Field",
                f"Field '{field_name}' is not declared on closed Structure '{row['structure_name']}'.",
            )

        fields[field_name] = value
        self.db.update_instance_fields(ref["instance_id"], fields)
        if _is_productive_stall(value):
            self.db.add_epistemic("Productive_Stall", "Persistent", value, source_seq=seq)

        if row["structure_name"] == "Confidence_Gate":
            if field_name == "Threshold" and _is_number(value):
                self.confidence_threshold = _clamp01(float(value))
                self.db.set_binding("Confidence_Threshold", self.confidence_threshold)
            elif field_name == "Quiet_Actions" and isinstance(value, bool):
                self.quiet_actions = value

        return {"instance_id": ref["instance_id"], "field": field_name, "value": value}

    def _eval_expr(self, node: ASTNode, seq: int, env: list[dict[str, Any]] | None) -> Any:
        if budget := self._tick_budget(type(node).__name__):
            return budget

        if isinstance(node, NumberLiteral):
            return node.value
        if isinstance(node, StringLiteral):
            return node.value
        if isinstance(node, BoolLiteral):
            return node.value
        if isinstance(node, NullLiteral):
            return None
        if isinstance(node, LogicLiteral):
            return {"__uypo__": "Logic", "source": render_canonical(node)}

        if isinstance(node, ListLiteral):
            vals = []
            for e in node.elements:
                v = self._eval_expr(e, seq, env)
                if _is_stall(v):
                    return v
                vals.append(v)
            return vals

        if isinstance(node, RecordLiteral):
            rec: dict[str, Any] = {}
            for f in node.fields:
                v = self._eval_expr(f.value, seq, env)
                if _is_stall(v):
                    return v
                rec[f.name] = v
            return rec

        if isinstance(node, VarRef):
            if node.name in ("Host", "Workspace"):
                return {"__uypo__": "Service", "name": node.name}
            exists, val = self._lookup_var(node.name, env)
            if exists:
                return val
            if self.db.get_structure(node.name) is not None:
                return {"__uypo__": "StructureRef", "name": node.name}
            if node.name in self._callables:
                return {"__uypo__": "CallableRef", "name": node.name}
            return _stall("Unknown_Binding", f"Identifier '{node.name}' is not bound.")

        if isinstance(node, UnaryOp):
            if node.op == "->":
                return {"__uypo__": "Reference", "target": render_canonical(node.operand)}
            operand = self._eval_expr(node.operand, seq, env)
            if _is_stall(operand):
                return operand
            if node.op == "-" and _is_number(operand):
                return -operand
            if node.op == "not" and isinstance(operand, bool):
                return not operand
            return _stall("Type_Mismatch", f"Invalid unary '{node.op}' on {type(operand).__name__}.")

        if isinstance(node, BinaryOp):
            if node.op in ("and", "or"):
                left = self._eval_expr(node.left, seq, env)
                if _is_stall(left):
                    return left
                if not isinstance(left, bool):
                    return _stall("Type_Mismatch", f"'{node.op}' requires Boolean operands.")
                if node.op == "and" and not left:
                    return False
                if node.op == "or" and left:
                    return True
                right = self._eval_expr(node.right, seq, env)
                if _is_stall(right):
                    return right
                if not isinstance(right, bool):
                    return _stall("Type_Mismatch", f"'{node.op}' requires Boolean operands.")
                return right
            left = self._eval_expr(node.left, seq, env)
            if _is_stall(left):
                return left
            right = self._eval_expr(node.right, seq, env)
            if _is_stall(right):
                return right
            return self._eval_binop(node.op, left, right)

        if isinstance(node, FieldAccess):
            target = self._eval_expr(node.target, seq, env)
            if _is_stall(target):
                return target
            if _is_instance_ref(target):
                row = self.db.get_instance(target["instance_id"])
                if row is None:
                    return _stall("Deleted_Instance", "Instance was deleted.")
                fields = json.loads(row["payload_json"])
                if node.attr in fields:
                    return fields[node.attr]
                return _stall("Unknown_Member", f"No field '{node.attr}' on {row['structure_name']}.")
            if isinstance(target, dict) and node.attr in target:
                return target[node.attr]
            return _stall("Unknown_Member", f"Cannot access '.{node.attr}'.")

        if isinstance(node, IfExpr):
            cond = self._eval_expr(node.condition, seq, env)
            if _is_stall(cond):
                return cond
            if not isinstance(cond, bool):
                return _stall("Type_Mismatch", "If condition requires a strict Boolean.")
            if cond:
                return self._eval_block(node.then_body, seq, env)
            if isinstance(node.else_branch, IfExpr):
                return self._eval_expr(node.else_branch, seq, env)
            if isinstance(node.else_branch, tuple):
                return self._eval_block(node.else_branch, seq, env)
            return None

        if isinstance(node, WhenExpr):
            subj = self._eval_expr(node.subject, seq, env)
            if _is_stall(subj):
                return subj
            for arm in node.arms:
                if arm.is_else:
                    return self._eval_expr(arm.body, seq, env)
                for pat in arm.patterns:
                    pval = self._eval_expr(pat, seq, env)
                    if _is_stall(pval):
                        return pval
                    if subj == pval:
                        return self._eval_expr(arm.body, seq, env)
            return None

        if isinstance(node, WhileExpr):
            last_val: Any = None
            while True:
                cond = self._eval_expr(node.condition, seq, env)
                if _is_stall(cond):
                    return cond
                if not isinstance(cond, bool):
                    return _stall("Type_Mismatch", "While condition requires a strict Boolean.")
                if not cond:
                    return last_val
                try:
                    val = self._eval_block(node.body, seq, env)
                except _SkipSignal:
                    continue
                except _BreakSignal as brk:
                    return brk.value if brk.value is not None else last_val
                if _is_stall(val):
                    return val
                last_val = val

        if isinstance(node, TryExpr):
            val = self._eval_block(node.try_body, seq, env)
            if _is_stall(val):
                return self._eval_block(node.on_stall_body, seq, env, initial={"It": val})
            return val

        if isinstance(node, TransactionExpr):
            self.db.savepoint_depth += 1
            sp = f"uypo_sp_{self.db.savepoint_depth}"
            self.db.conn.execute(f"SAVEPOINT {sp}")
            try:
                val = self._eval_block(node.body, seq, env)
                if _is_stall(val):
                    self.db.conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                    self.db.conn.execute(f"RELEASE SAVEPOINT {sp}")
                    return val
                self.db.conn.execute(f"RELEASE SAVEPOINT {sp}")
                return val
            except Exception:
                self.db.conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                self.db.conn.execute(f"RELEASE SAVEPOINT {sp}")
                raise
            finally:
                self.db.savepoint_depth -= 1

        if isinstance(node, TrailingBlockExpr):
            return self._eval_trailing_block(node, seq, env)

        if isinstance(node, CallExpr):
            return self._eval_call(node, seq, env)

        return _stall("Unsupported_Expr", f"Evaluator does not yet execute {type(node).__name__}.")

    def _eval_trailing_block(self, node: TrailingBlockExpr, seq: int, env: list[dict[str, Any]] | None) -> Any:
        method = ""
        binder_names: list[str] = []
        receiver_node: ExprNode | None = None

        if isinstance(node.target, FieldAccess):
            method = node.target.attr
            receiver_node = node.target.target
        elif isinstance(node.target, CallExpr) and isinstance(node.target.callee, FieldAccess):
            method = node.target.callee.attr
            receiver_node = node.target.callee.target
            for a in node.target.args:
                if isinstance(a.value, VarRef):
                    binder_names.append(a.value.name)

        if receiver_node is None:
            return _stall("Unsupported_Expr", f"Unsupported trailing block target: {render_canonical(node.target)}")

        recv = self._eval_expr(receiver_node, seq, env)
        if _is_stall(recv):
            return recv

        if method == "With":
            return self._eval_block(node.body, seq, env, initial={"It": recv})

        if method == "Times":
            if not (isinstance(recv, int) and not isinstance(recv, bool) and recv >= 0):
                return _stall("Type_Mismatch", ".Times requires a non-negative integer Number.")
            idx_name = binder_names[0] if binder_names else "Index"
            results: list[Any] = []
            for idx in range(recv):
                try:
                    val = self._eval_block(node.body, seq, env, initial={idx_name: idx, "Index": idx})
                except _SkipSignal:
                    continue
                except _BreakSignal:
                    break
                if _is_stall(val):
                    return val
                results.append(val)
            return results

        if method == "Each":
            if not isinstance(recv, list):
                return _stall("Type_Mismatch", ".Each requires a List.")
            item_name = binder_names[0] if len(binder_names) >= 1 else "Item"
            idx_name = binder_names[1] if len(binder_names) >= 2 else "Index"
            results = []
            for idx, el in enumerate(list(recv)):
                try:
                    val = self._eval_block(
                        node.body,
                        seq,
                        env,
                        initial={item_name: el, idx_name: idx, "Item": el, "Index": idx},
                    )
                except _SkipSignal:
                    continue
                except _BreakSignal:
                    break
                if _is_stall(val):
                    return val
                results.append(val)
            return results

        return _stall("Unknown_Member", f"Unsupported trailing block method '.{method}'.")

    def _eval_binop(self, op: str, left: Any, right: Any) -> Any:
        if op == "==":
            return left == right
        if op == "!=":
            return left != right
        if op == "+" and isinstance(left, str) and isinstance(right, str):
            return left + right
        if isinstance(left, str) and isinstance(right, str) and op in ("<", "<=", ">", ">="):
            return {"<": left < right, "<=": left <= right, ">": left > right, ">=": left >= right}[op]
        if _is_number(left) and _is_number(right):
            if op == "+":
                return left + right
            if op == "-":
                return left - right
            if op == "*":
                return left * right
            if op in ("/", "%"):
                if right == 0:
                    return _stall("Division_By_Zero", "Cannot divide by zero.")
                return (left / right) if op == "/" else (left % right)
            if op == "<":
                return left < right
            if op == "<=":
                return left <= right
            if op == ">":
                return left > right
            if op == ">=":
                return left >= right
        return _stall("Type_Mismatch", f"Operator '{op}' invalid for {type(left).__name__} and {type(right).__name__}.")

    def _eval_args(
        self,
        args: tuple[ArgNode, ...],
        seq: int,
        env: list[dict[str, Any]] | None,
    ) -> tuple[list[Any], dict[str, Any]] | dict[str, Any]:
        pos: list[Any] = []
        kw: dict[str, Any] = {}
        for a in args:
            v = self._eval_expr(a.value, seq, env)
            if _is_stall(v):
                return v
            if a.name:
                kw[a.name] = v
            else:
                pos.append(v)
        return pos, kw

    def _eval_call(self, node: CallExpr, seq: int, env: list[dict[str, Any]] | None) -> Any:
        if isinstance(node.callee, VarRef):
            fname = node.callee.name
            if fname == "Stall":
                evaluated = self._eval_args(node.args, seq, env)
                if _is_stall(evaluated):
                    return evaluated
                pos, kw = evaluated
                return _stall(
                    reason=str(kw.get("Reason", pos[0] if pos else "Manual_Stall")),
                    detail=str(kw.get("Detail", "")),
                    source=str(kw.get("Source", "User")),
                    resume_hint=str(kw.get("Resume_Hint", "")),
                )

            if fname == "Productive_Stall":
                evaluated = self._eval_args(node.args, seq, env)
                if _is_stall(evaluated):
                    return evaluated
                pos, kw = evaluated
                ps = {"__uypo__": "Productive_Stall", **kw}
                if pos and "Reason" not in ps:
                    ps["Reason"] = pos[0]
                self.db.add_epistemic("Productive_Stall", "Persistent", ps, source_seq=seq)
                return ps

            if fname == "Format":
                evaluated = self._eval_args(node.args, seq, env)
                if _is_stall(evaluated):
                    return evaluated
                pos, kw = evaluated
                if not pos or not isinstance(pos[0], str):
                    return _stall("Type_Mismatch", "Format() expects a Text template as first argument.")
                try:
                    return pos[0].format(*pos[1:], **kw)
                except (IndexError, KeyError, ValueError) as exc:
                    return _stall("Format_Error", f"Format failed: {exc}")

            if fname in self._callables and isinstance(self._callables[fname], FunctionDecl):
                return self._invoke_user_callable(self._callables[fname], None, node.args, seq, env)

            return _stall("Unknown_Callable", f"Unknown function '{fname}'.")

        if isinstance(node.callee, FieldAccess):
            method = node.callee.attr

            if method == "New" and isinstance(node.callee.target, VarRef):
                return self._instantiate(node.callee.target.name, node.args, seq, env)

            if isinstance(node.callee.target, VarRef) and node.callee.target.name == "Host":
                if method == "Emit":
                    if self.db.savepoint_depth > 0:
                        return _stall("External_In_Transaction", "Host.Emit cannot run inside Transaction { ... }.")
                    evaluated = self._eval_args(node.args, seq, env)
                    if _is_stall(evaluated):
                        return evaluated
                    pos, kw = evaluated
                    val = pos[0] if pos else kw.get("Value")
                    self._emitted_outputs.append(val)
                    return None
                return _stall("Missing_Capability", f"Host.{method} is not granted in this runtime.")

            if isinstance(node.callee.target, VarRef) and node.callee.target.name == "Workspace":
                if method == "Stalls":
                    rows = self.db.list_epistemic(kind="Productive_Stall", status="Persistent")
                    return [json.loads(r["payload_json"]) for r in rows]

            target = self._eval_expr(node.callee.target, seq, env)

            if method == "Inspect":
                if _is_instance_ref(target):
                    row = self.db.get_instance(target["instance_id"])
                    return {
                        "Kind": "Instance",
                        "Instance_ID": target["instance_id"],
                        "Structure": target["structure_name"],
                        "Fields": json.loads(row["payload_json"]) if row else {},
                    }
                kind = target.get("__uypo__", "Value") if isinstance(target, dict) else "Value"
                return {"Kind": kind, "Value": target}

            if method == "Try":
                if _is_stall(target):
                    if node.args:
                        return self._eval_expr(node.args[0].value, seq, env)
                    return None
                return target

            if method == "Must":
                if target is None or _is_stall(target):
                    msg = "Requirement unmet."
                    if node.args:
                        mv = self._eval_expr(node.args[0].value, seq, env)
                        if not _is_stall(mv):
                            msg = str(mv)
                    return _stall("Requirement_Unmet", msg, source="Must")
                return target

            if _is_stall(target):
                return target

            if _is_instance_ref(target):
                inst_out = self._eval_instance_method(target, method, node.args, seq, env)
                if inst_out is not _UNHANDLED:
                    return inst_out

                rel = self._lookup_relation(target["structure_name"], method)
                if rel is not None:
                    return self._invoke_user_callable(rel, target, node.args, seq, env)

            prim_out = self._eval_primitive_method(target, method, node.args, seq, env)
            if prim_out is not _UNHANDLED:
                return prim_out

            return _stall("Unknown_Member", f"Unsupported method '.{method}' on {type(target).__name__}.")

        return _stall("Unknown_Callable", f"Unsupported call: {render_canonical(node)}")

    def _lookup_relation(self, struct_name: str, method: str) -> RelationDecl | None:
        curr: str | None = struct_name
        visited: set[str] = set()
        while curr and curr not in visited:
            visited.add(curr)
            key = f"{curr}.{method}"
            if key in self._callables and isinstance(self._callables[key], RelationDecl):
                return self._callables[key]
            row = self.db.get_structure(curr)
            curr = row["parent_name"].split(".")[-1] if (row and row["parent_name"]) else None
        return None

    def _invoke_user_callable(
        self,
        decl: RelationDecl | FunctionDecl,
        self_val: Any,
        args: tuple[ArgNode, ...],
        seq: int,
        env: list[dict[str, Any]] | None,
    ) -> Any:
        evaluated = self._eval_args(args, seq, env)
        if _is_stall(evaluated):
            return evaluated
        pos, kw = evaluated

        frame: dict[str, Any] = {}
        if self_val is not None:
            frame["Self"] = self_val

        for idx, p in enumerate(decl.params):
            if p.name in kw:
                frame[p.name] = kw[p.name]
            elif idx < len(pos):
                frame[p.name] = pos[idx]
            elif p.default is not None:
                dval = self._eval_expr(p.default, seq, env)
                if _is_stall(dval):
                    return dval
                frame[p.name] = dval
            else:
                return _stall("Missing_Argument", f"Missing required parameter '{p.name}' for '{decl.name}'.")

        try:
            return self._eval_block(decl.body, seq, [frame])
        except _ReturnSignal as ret:
            return ret.value

    def _eval_instance_method(
        self,
        target: dict[str, Any],
        method: str,
        args: tuple[ArgNode, ...],
        seq: int,
        env: list[dict[str, Any]] | None,
    ) -> Any:
        if method == "Is":
            if args and isinstance(args[0].value, VarRef):
                return target["structure_name"] == args[0].value.name
            return False

        if method == "Snapshot":
            row = self.db.get_instance(target["instance_id"])
            if row is None:
                return _stall("Deleted_Instance", "Cannot snapshot deleted instance.")
            label = ""
            for a in args:
                if a.name == "Label" or a.name is None:
                    lv = self._eval_expr(a.value, seq, env)
                    if _is_stall(lv):
                        return lv
                    label = str(lv)
            snap_id = self.db.save_snapshot(
                target["instance_id"], row["structure_name"], label, json.loads(row["payload_json"])
            )
            return {
                "__uypo__": "SnapshotRef",
                "snapshot_id": snap_id,
                "instance_id": target["instance_id"],
                "label": label,
            }

        if method == "Diff" and args:
            snap_ref = self._eval_expr(args[0].value, seq, env)
            if _is_stall(snap_ref):
                return snap_ref
            row = self.db.get_instance(target["instance_id"])
            snap_row = (
                self.db.get_snapshot(snap_ref["snapshot_id"])
                if isinstance(snap_ref, dict) and "snapshot_id" in snap_ref
                else None
            )
            if row is None or snap_row is None:
                return _stall("Snapshot_Mismatch", "Could not resolve Instance or Snapshot for Diff.")
            curr = json.loads(row["payload_json"])
            prev = json.loads(snap_row["payload_json"])
            return {
                k: {"From": prev.get(k), "To": curr.get(k)}
                for k in sorted(set(curr) | set(prev))
                if curr.get(k) != prev.get(k)
            }

        if method == "Restore" and args:
            snap_ref = self._eval_expr(args[0].value, seq, env)
            if _is_stall(snap_ref):
                return snap_ref
            snap_row = (
                self.db.get_snapshot(snap_ref["snapshot_id"])
                if isinstance(snap_ref, dict) and "snapshot_id" in snap_ref
                else None
            )
            if snap_row is None or snap_row["instance_id"] != target["instance_id"]:
                return _stall("Snapshot_Mismatch", "Snapshot does not match target Instance_ID.")
            self.db.update_instance_fields(target["instance_id"], json.loads(snap_row["payload_json"]))
            return target

        if method == "Copy":
            row = self.db.get_instance(target["instance_id"])
            if row is None:
                return _stall("Deleted_Instance", "Cannot copy deleted instance.")
            new_id = self.db.create_instance(
                row["structure_name"],
                row["mode"],
                bool(row["extensible"]),
                bool(row["read_only"]),
                json.loads(row["payload_json"]),
            )
            return {"__uypo__": "InstanceRef", "instance_id": new_id, "structure_name": row["structure_name"]}

        if method == "Delete":
            self.db.conn.execute(
                "UPDATE state_envelopes SET tombstoned = 1 WHERE instance_id = ?",
                (target["instance_id"],),
            )
            self.db.commit()
            return None

        return _UNHANDLED

    def _eval_primitive_method(
        self,
        target: Any,
        method: str,
        args: tuple[ArgNode, ...],
        seq: int,
        env: list[dict[str, Any]] | None,
    ) -> Any:
        evaluated = self._eval_args(args, seq, env)
        if _is_stall(evaluated):
            return evaluated
        pos, _ = evaluated

        if _is_number(target):
            if method == "Abs":
                return abs(target)
            if method == "Round":
                places = int(pos[0]) if pos else 0
                return round(target, places) if places else round(target)
            if method == "Min" and pos and _is_number(pos[0]):
                return min(target, pos[0])
            if method == "Max" and pos and _is_number(pos[0]):
                return max(target, pos[0])
            if method == "To_Text":
                return str(target)

        if isinstance(target, str):
            if method == "Length":
                return len(target)
            if method == "Lower":
                return target.lower()
            if method == "Upper":
                return target.upper()
            if method == "Trim":
                return target.strip()
            if method == "Contains" and pos and isinstance(pos[0], str):
                return pos[0] in target
            if method == "Starts_With" and pos and isinstance(pos[0], str):
                return target.startswith(pos[0])
            if method == "Ends_With" and pos and isinstance(pos[0], str):
                return target.endswith(pos[0])
            if method == "Split" and pos and isinstance(pos[0], str):
                return target.split(pos[0])
            if method == "Replace" and len(pos) >= 2 and isinstance(pos[0], str) and isinstance(pos[1], str):
                return target.replace(pos[0], pos[1])
            if method == "To_Number":
                try:
                    return float(target) if "." in target else int(target)
                except ValueError:
                    return _stall("Invalid_Number", f"Cannot parse '{target}' as Number.")

        if isinstance(target, list):
            if method == "Length":
                return len(target)
            if method == "Is_Empty":
                return len(target) == 0
            if method == "Append" and pos:
                return [*target, pos[0]]
            if method == "Concat" and pos and isinstance(pos[0], list):
                return [*target, *pos[0]]
            if method == "Contains" and pos:
                return pos[0] in target
            if method == "At" and pos and isinstance(pos[0], int):
                if 0 <= pos[0] < len(target):
                    return target[pos[0]]
                return _stall("Index_Out_Of_Bounds", f"Index {pos[0]} out of range.")
            if method == "Join" and pos and isinstance(pos[0], str):
                if not all(isinstance(x, str) for x in target):
                    return _stall("Type_Mismatch", "List.Join requires all elements to be Text.")
                return pos[0].join(target)

        if isinstance(target, dict) and "__uypo__" not in target:
            if method == "Get" and pos and isinstance(pos[0], str):
                if pos[0] in target:
                    return target[pos[0]]
                return _stall("Unknown_Key", f"Key '{pos[0]}' not found in Record.")
            if method == "Has" and pos and isinstance(pos[0], str):
                return pos[0] in target
            if method == "Set" and len(pos) >= 2 and isinstance(pos[0], str):
                return {**target, pos[0]: pos[1]}
            if method == "Keys":
                return list(target.keys())
            if method == "Values":
                return list(target.values())

        return _UNHANDLED

    def _instantiate(
        self,
        struct_name: str,
        args: tuple[ArgNode, ...],
        seq: int,
        env: list[dict[str, Any]] | None,
    ) -> Any:
        row = self.db.get_structure(struct_name)
        if row is None:
            return _stall("Unknown_Structure", f"Structure '{struct_name}' is not registered.")
        if row["abstract"]:
            return _stall("Abstract_Structure", f"Cannot instantiate abstract Structure '{struct_name}'.")

        schema = json.loads(row["fields_json"])
        fields = {k: v["default"] for k, v in schema.items() if "default" in v}

        for a in args:
            if not a.name:
                return _stall("Syntax_Error", f"{struct_name}.New(...) requires named arguments.")
            val = self._eval_expr(a.value, seq, env)
            if _is_stall(val):
                return val
            if a.name not in schema and not bool(row["extensible"]):
                return _stall("Unknown_Field", f"Undeclared field '{a.name}' on '{struct_name}'.")
            fields[a.name] = val

        for fname, spec in schema.items():
            if spec.get("required") and fname not in fields:
                return _stall("Missing_Field", f"Required field '{fname}' missing for '{struct_name}'.")

        inst_id = self.db.create_instance(
            struct_name, row["mode"], bool(row["extensible"]), bool(row["read_only"]), fields
        )
        return {"__uypo__": "InstanceRef", "instance_id": inst_id, "structure_name": struct_name}


_UNHANDLED = object()


# =============================================================================
# 5. Interactive Debug CLI & Renderers
# =============================================================================

def _print_queue(proc: UypoProcessor) -> None:
    with proc._db_lock:
        rows = proc.db.list_queue(20)
    t = Table(title="FIFO Instruction Queue (newest top)")
    for col in ("Seq", "Status", "Surface", "Route", "Source"):
        t.add_column(col)
    for r in rows:
        t.add_row(str(r["seq"]), r["status"], r["surface"], r["route"], r["raw_source"].splitlines()[0][:60])
    console.print(t)


def _print_logs(proc: UypoProcessor) -> None:
    with proc._db_lock:
        rows = proc.db.recent_logs(20)
    t = Table(title="Append-Only Execution Log")
    for col in ("Log#", "Tick", "Q#", "Route", "Event", "Detail"):
        t.add_column(col)
    for r in reversed(rows):
        t.add_row(
            str(r["log_seq"]),
            str(r["tick"]),
            str(r["queue_seq"] or "-"),
            r["route"],
            r["event_kind"],
            r["detail_json"][:75],
        )
    console.print(t)


def _print_stalls(proc: UypoProcessor) -> None:
    with proc._db_lock:
        rows = proc.db.list_epistemic(kind="Productive_Stall", status="Persistent")
    if not rows:
        console.print("[dim]No persistent Productive_Stalls.[/dim]")
        return
    t = Table(title="Persistent Productive Stalls")
    for col in ("ID", "Conf", "Reason", "Source / Yield"):
        t.add_column(col)
    for r in rows:
        p = json.loads(r["payload_json"])
        conf = f"{float(p.get('Confidence', 0.0)):.2f}" if "Confidence" in p else "-"
        src = str(p.get("Source_Text") or p.get("Yield") or "").replace("\n", " | ")[:65]
        t.add_row(r["record_id"], conf, str(p.get("Reason", "")), src)
    console.print(t)


def _print_proposals(proc: UypoProcessor) -> None:
    with proc._db_lock:
        rows = proc.db.list_epistemic(kind="Semantic_Proposal", status="Pending")
    if not rows:
        console.print("[dim]No pending proposals.[/dim]")
        return
    for r in rows:
        p = json.loads(r["payload_json"])
        console.print(
            f"[cyan]{r['record_id']}[/cyan] (conf={p.get('confidence', '?')}, q#{r['source_seq']}): {p['source_text']!r}"
        )
        console.print(f"  -> [bold]{p['proposed_canonical']}[/bold]")


def _render_step_outcome(out: dict[str, Any], *, force_show: bool = False) -> None:
    for item in out.get("emitted", []):
        console.print(item)

    if out.get("silent") and not force_show:
        return

    status = out.get("status")
    if status == "Waiting_Proposal":
        p = out["result"]
        console.print(f"[cyan]Proposal {out['proposal_id']}[/cyan] (conf={p.get('confidence')}):")
        console.print(f"  {p['proposed_canonical']}")
        return

    if out.get("productive_stall_id"):
        p = out["result"]
        conf = float(p.get("Confidence", 0.0))
        thr = float(p.get("Threshold", 0.5))
        console.print(
            f"[yellow]Productive_Stall ({out['productive_stall_id']})[/yellow] "
            f"[dim]\\[conf {conf:.2f}/{thr:.2f}][/dim]: {p.get('Notes') or p.get('Yield')}"
        )
        return

    if status == "Stalled":
        res = out.get("result", {})
        console.print(f"[red]Stall ({res.get('reason')}):[/red] {res.get('detail')}")
        return

    if "result" in out and out["result"] is not None:
        console.print(out["result"])


def run_repl(proc: UypoProcessor, manual_step: bool = False) -> None:
    proc.start_passive_sweeper()
    try:
        model_label = proc.provider.model if proc.provider else "OFF (Strict/Capture)"
        console.print(
            f"[bold green]Uypocode FIFO Processor[/bold green] | db=[cyan]{proc.db_path}[/cyan] "
            f"| model=[cyan]{model_label}[/cyan] | threshold=[cyan]{proc.confidence_threshold:.2f}[/cyan] "
            f"| quiet=[cyan]{proc.quiet_actions}[/cyan] | sweep=[cyan]{proc.passive_sweep_enabled}[/cyan]"
        )
        console.print(
            "[dim]Commands: :load <file|dir>, :focus [addr label desc | pin | unpin | clear], "
            ":threshold <0..1>, :mode <strict|guided|open>, :quiet <on|off>, :confirm <on|off>, "
            ":sweep <now|on|off>, :clear, :step, :run, :queue, :logs, :state, :stalls, :proposals, "
            ":accept <id>, :reject <id>, :dump [out.md], :quit[/dim]"
        )

        buf: list[str] = []
        brace_depth = 0

        while True:
            focus = proc.get_focus()
            prompt_tag = f"[{focus.get('Label', 'Root')}]" if not buf else "..."
            try:
                line = input(f"uypo{prompt_tag}> ")
            except (EOFError, KeyboardInterrupt):
                break

            proc.touch_activity()
            stripped = line.strip()

            if not buf and stripped.startswith(":"):
                parts = stripped.split(maxsplit=1)
                cmd, arg = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")

                if cmd in (":q", ":quit", ":exit"):
                    break
                elif cmd == ":load":
                    seqs = proc.load_path(arg)
                    if not proc.quiet_actions or manual_step:
                        console.print(f"[green]Enqueued {len(seqs)} FIFO item(s)[/green]")
                    if seqs and not manual_step:
                        for out in proc.drain():
                            _render_step_outcome(out)
                elif cmd == ":threshold":
                    if not arg:
                        console.print(f"Confidence_Threshold = [cyan]{proc.confidence_threshold:.2f}[/cyan]")
                    else:
                        try:
                            val = proc.set_threshold(float(arg))
                            console.print(f"Confidence_Threshold set to [cyan]{val:.2f}[/cyan]")
                        except ValueError:
                            console.print("[red]Usage: :threshold 0.50[/red]")
                elif cmd == ":focus":
                    if not arg:
                        console.print(proc.get_focus())
                    elif arg.lower() == "pin":
                        f = proc.get_focus()
                        proc.set_focus(f["Address"], force=True, pinned=True)
                        console.print(f"[cyan]Pinned focus on {f['Address']}[/cyan]")
                    elif arg.lower() == "unpin":
                        f = proc.get_focus()
                        proc.set_focus(f["Address"], force=True, pinned=False)
                        console.print("[cyan]Unpinned focus.[/cyan]")
                    elif arg.lower() == "clear":
                        proc.set_focus(
                            "workspace:root",
                            label="Root",
                            description="Top-level workspace",
                            force=True,
                            pinned=False,
                        )
                        console.print("[cyan]Focus reset to workspace:root[/cyan]")
                    else:
                        toks = arg.split(maxsplit=2)
                        addr = toks[0]
                        lbl = toks[1] if len(toks) > 1 else addr
                        desc = toks[2] if len(toks) > 2 else ""
                        with proc._db_lock:
                            exists, bval = proc.db.get_binding(addr)
                        if exists and _is_instance_ref(bval):
                            lbl = addr if len(toks) == 1 else lbl
                            addr = bval["instance_id"]
                        console.print(proc.set_focus(addr, label=lbl, description=desc, force=True))
                elif cmd == ":mode":
                    if arg.lower() in ("strict", "guided", "open"):
                        proc.cli_mode = arg.lower()
                        console.print(f"[cyan]CLI mode set to {proc.cli_mode}[/cyan]")
                    else:
                        console.print(f"Current mode: [cyan]{proc.cli_mode}[/cyan]")
                elif cmd == ":quiet":
                    if arg.lower() in ("on", "true", "1"):
                        proc.quiet_actions = True
                    elif arg.lower() in ("off", "false", "0"):
                        proc.quiet_actions = False
                    console.print(f"Quiet actions: [cyan]{proc.quiet_actions}[/cyan]")
                elif cmd == ":confirm":
                    if arg.lower() in ("on", "true", "1"):
                        proc.confirm_proposals = True
                    elif arg.lower() in ("off", "false", "0"):
                        proc.confirm_proposals = False
                    console.print(f"Confirm proposals manually: [cyan]{proc.confirm_proposals}[/cyan]")
                elif cmd == ":sweep":
                    if arg.lower() == "now":
                        out = proc.sweep_one_stall(force=True)
                        if out is None:
                            console.print("[dim]No eligible Productive_Stalls to sweep.[/dim]")
                        else:
                            _render_step_outcome(out, force_show=True)
                    elif arg.lower() == "on":
                        proc.passive_sweep_enabled = proc.provider is not None
                        proc.start_passive_sweeper()
                        console.print(f"Passive sweeper: [cyan]{proc.passive_sweep_enabled}[/cyan]")
                    elif arg.lower() == "off":
                        proc.passive_sweep_enabled = False
                        console.print("Passive sweeper: [cyan]False[/cyan]")
                    else:
                        console.print(
                            f"Passive sweeper: [cyan]{proc.passive_sweep_enabled}[/cyan] (idle={proc.idle_sweep_sec}s)"
                        )
                elif cmd == ":clear":
                    proc.clear_active_chunk()
                    console.print("[dim]Cleared active clarification buffer (prior Productive_Stall remains in DB).[/dim]")
                elif cmd == ":step":
                    out = proc.step_once()
                    if out is None:
                        console.print("[dim]Queue empty.[/dim]")
                    else:
                        _render_step_outcome(out, force_show=True)
                elif cmd == ":run":
                    for out in proc.drain():
                        _render_step_outcome(out)
                elif cmd == ":queue":
                    _print_queue(proc)
                elif cmd == ":logs":
                    _print_logs(proc)
                elif cmd == ":stalls":
                    _print_stalls(proc)
                elif cmd == ":state":
                    console.print(proc.build_focused_slice(max_registry_chars=2400, max_ws_chars=2400))
                elif cmd == ":proposals":
                    _print_proposals(proc)
                elif cmd == ":accept":
                    seqs = proc.accept_proposal(arg)
                    if seqs and not manual_step:
                        for out in proc.drain():
                            _render_step_outcome(out)
                elif cmd == ":reject":
                    proc.reject_proposal(arg)
                elif cmd == ":dump":
                    with proc._db_lock:
                        md = proc.db.render_markdown_dump()
                    out_path = Path(arg or "workspace_dump.md")
                    out_path.write_text(md, encoding="utf-8")
                    console.print(f"[green]Rendered debug snapshot to {out_path}[/green]")
                else:
                    console.print(f"[yellow]Unknown command: {cmd}[/yellow]")
                continue

            buf.append(line)
            brace_depth += line.count("{") - line.count("}")
            if brace_depth > 0:
                continue

            block = "\n".join(buf)
            buf.clear()
            brace_depth = 0

            seqs = proc.ingest(block, from_file=False)
            if seqs and not manual_step:
                for out in proc.drain():
                    _render_step_outcome(out)
    finally:
        proc.stop_passive_sweeper()


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Uypocode v6 FIFO Cognitive Processor (SQLite + ornith-1.5:9b)")
    ap.add_argument("--db", default="workspace.db", help="SQLite machine workspace file")
    ap.add_argument("--ollama-model", default="ornith-1.5:9b", help="Local Ollama model (default: ornith-1.5:9b)")
    ap.add_argument("--no-ollama", action="store_true", help="Run completely offline without Ollama")
    ap.add_argument("--ollama-url", default="http://localhost:11434", help="Ollama base URL")
    ap.add_argument("--mode", choices=("strict", "guided", "open"), default="guided", help="CLI strictness mode")
    ap.add_argument("--threshold", type=float, default=0.50, help="Normalized Confidence_Gate threshold [0.0..1.0]")
    ap.add_argument("--quiet-off", action="store_true", help="Print confirmation for every silent action")
    ap.add_argument("--confirm-proposals", action="store_true", help="Require manual :accept even above confidence threshold")
    ap.add_argument("--idle-sec", type=float, default=12.0, help="Idle seconds before passive Productive_Stall sweep")
    ap.add_argument("--no-sweep", action="store_true", help="Disable background passive Productive_Stall sweeper")
    ap.add_argument("--manual", action="store_true", help="Enqueue only; step FIFO manually with :step or :run")
    ap.add_argument("--load", action="append", default=[], help="Auto-load .uypo/.md file or folder on startup")
    args = ap.parse_args(argv)

    model = None if args.no_ollama else args.ollama_model
    proc = UypoProcessor(
        db_path=args.db,
        ollama_model=model,
        ollama_url=args.ollama_url,
        cli_mode=args.mode,
        confidence_threshold=args.threshold,
        quiet_actions=not args.quiet_off,
        confirm_proposals=args.confirm_proposals,
        idle_sweep_sec=args.idle_sec,
        passive_sweep=not args.no_sweep,
    )

    for path_item in args.load:
        seqs = proc.load_path(path_item)
        if seqs and not args.manual:
            proc.drain()

    run_repl(proc, manual_step=args.manual)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
