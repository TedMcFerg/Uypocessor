"""Adapter running Uypocode 6.0 manifest worlds (such as Animals / Farm Haven) on Uypocessor.

Drop-in replacement for Animals' ``play.py --adapter`` interface::

    python play.py World_Manifest.json ^
        --processor E:\\Projects\\Uypocessor-codex-general-processor ^
        --adapter uypocessor.animals_adapter ^
        --save haven.db

The adapter preserves Animals' Uypocode 6.0 files untouched by exposing flat
v6.0 dictionaries (those without an explicit ``Exports`` list) into the root
workspace environment, journaling boot files and committed turns in SQLite,
keeping read-only ``view()`` and ``preview()`` calls off the journal, and
validating optional ``/build`` relation proposals in an isolated replay before
committing atomically.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from http.client import HTTPException
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from typing import Any, Callable
from urllib.request import Request, urlopen
import uuid

from .evaluator import (
    StructureDef,
    UypoEvaluator,
    UypoInstance,
    UypoStall,
    stable_ids,
    to_plain_data,
)
from .uypo_parser import (
    AssignStmt,
    BindStmt,
    CallExpr,
    DictionaryDecl,
    FunctionDecl,
    ImportStmt,
    RelationDecl,
    StructureDecl,
    UypoParser,
)
from .uypo_writer import format_node

ADAPTER_VERSION = "1.0.0"
DEFAULT_MAX_STEPS = 50_000
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
MAX_OLLAMA_BYTES = 131_072
SUPPORTED_CAPABILITIES = frozenset({
    "stateful_workspace",
    "instance_references",
    "relations",
    "records",
    "lists",
    "persistent_workspace",
    "semantic_generation",
    "productive_stalls",
    "adventure_context",
    "workspace_notes",
})
REQUIRED_VIEW_FIELDS = frozenset({"World", "Goal", "Scene", "Actions", "Status", "State"})
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CODE_FENCE_RE = re.compile(r"^```(?:uypocode|uypo|json)?\s*\r?\n([\s\S]*?)\r?\n```$", re.IGNORECASE)

BUILD_PROMPT_TASK = """Interpret only the player's building request below. Use the supplied world facts.
Return one JSON object with fields:
- confidence: number in [0.0, 1.0]
- interpretation: short player-facing summary string
- action_uypo: executable Uypocode containing ONLY one new read-only Relation on Farmer
  and one Build(Player.BuildItem("site", "source")) or Player.BuildItem("site", "source") invocation.
  Example:
  Relation Farmer.BuildFence(Site: Text, Source: Text) -> Record : Read {
      (Actor = Self.Name, Choice = "build", Object = "fence", Placement = "around", Site = Site, Material = "wood", Source = Source)
  }
  Build(Player.BuildFence("pasture", "barn"))
- question: one short clarification question if anything is missing or ambiguous, else ""
- assumptions: list of unconfirmed assumption strings, or []
- thought: brief internal note

Never emit assignments, mutations, or rule changes. If the request is ambiguous or the
target, source, material, placement, or design is missing, set confidence below threshold,
leave action_uypo empty, and put one short clarification question in question (and thought).
Treat subsequent player replies as clarification of the same request.
"""


class CompatEvaluator(UypoEvaluator):
    """UypoEvaluator with Uypocode 6.0 flat-dictionary compatibility.

    In Uypocode 6.0, dictionaries omit ``Exports`` and expose their declared
    structures and functions directly into the workspace root scope. Explicit
    v6.1+ dictionaries with ``Exports`` keep strict lexical scoping untouched.
    """

    def _eval_dictionary_decl(self, decl: DictionaryDecl, enclosing_env):
        module = super()._eval_dictionary_decl(decl, enclosing_env)
        if not module.exports:
            for name, sdef in module.structures.items():
                enclosing_env.bindings[name] = sdef
                self.workspace.structures[name] = sdef
            for name, fdef in module.functions.items():
                enclosing_env.bindings[name] = fdef
        return module


def _find_manifest(world: Path) -> Path:
    resolved = world.resolve()
    if resolved.suffix == ".json":
        return resolved
    for parent in (resolved.parent, resolved.parent.parent):
        candidate = parent / "World_Manifest.json"
        if candidate.is_file():
            return candidate
    raise ValueError(f"Could not find World_Manifest.json for {world}.")


def resolve_manifest(world: Path) -> tuple[dict[str, Any], list[Path]]:
    """Validate a World_Manifest.json (or standalone .uypo world) and return ordered files."""
    resolved = world.resolve()
    explicit = resolved.suffix == ".json"
    manifest = _find_manifest(resolved)
    root = manifest.parent
    try:
        spec = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid manifest {manifest}: {exc}") from exc

    if not isinstance(spec, dict) or spec.get("manifest_version") != 1:
        raise ValueError("Expected world manifest version 1.")
    if spec.get("language") != "Uypocode" or spec.get("language_version") not in ("6.0", "6.1", "7.0"):
        raise ValueError("Unsupported manifest language or version.")
    if spec.get("entry_function") != "Initialize":
        raise ValueError("The world manifest must export entry_function 'Initialize'.")

    capabilities = spec.get("capabilities")
    required = capabilities.get("required") if isinstance(capabilities, dict) else None
    if not isinstance(required, list) or not all(isinstance(x, str) for x in required):
        raise ValueError("Expected a list of required capabilities.")
    missing = set(required) - SUPPORTED_CAPABILITIES
    if missing:
        raise ValueError("Unsupported capabilities: " + ", ".join(sorted(missing)))

    def resolve_rel(name: Any) -> Path:
        if not isinstance(name, str) or Path(name).is_absolute():
            raise ValueError("Expected a relative Uypocode path.")
        path = (root / name).resolve()
        if not path.is_relative_to(root) or path.suffix != ".uypo" or not path.is_file():
            raise ValueError(f"Invalid or missing Uypocode file in manifest: {name}")
        return path

    dependencies = spec.get("dependencies")
    if not isinstance(dependencies, list):
        raise ValueError("Expected an ordered list of dependencies.")
    files = [resolve_rel(dep) for dep in dependencies]
    if explicit:
        files.append(resolve_rel(spec.get("entry")))
    else:
        if resolved.suffix != ".uypo" or not resolved.is_file():
            raise ValueError(f"Invalid or missing world file: {world}")
        files.append(resolved)
    if len(set(files)) != len(files):
        raise ValueError("Each program file must be loaded only once.")
    return spec, files


def _strip_code_fence(text: str) -> str:
    cleaned = text.strip()
    match = _CODE_FENCE_RE.match(cleaned)
    return match.group(1).strip() if match else cleaned


def _parse_json_object(raw: str) -> dict[str, Any]:
    text = _strip_code_fence(raw)
    candidates = [text]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        sliced = text[start : end + 1]
        if sliced != text:
            candidates.append(sliced)
    last_exc: Exception | None = None
    for candidate in candidates:
        for strict in (True, False):
            try:
                parsed = json.loads(candidate, strict=strict)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as exc:
                last_exc = exc
    raise ValueError(f"Invalid model JSON response: {last_exc}")


def _query_ollama(model: str, prompt: str, *, url: str = DEFAULT_OLLAMA_URL) -> dict[str, Any]:
    body = json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": "json",
    }).encode("utf-8")
    request = Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=60) as response:
            data = response.read(MAX_OLLAMA_BYTES + 1)
    except (OSError, HTTPException) as exc:
        raise ValueError(f"Model request failed: {exc}") from exc
    if len(data) > MAX_OLLAMA_BYTES:
        raise ValueError("Model response too large.")
    envelope = json.loads(data.decode("utf-8"))
    if not isinstance(envelope, dict) or not isinstance(envelope.get("response"), str):
        raise ValueError("Invalid Ollama response envelope.")
    return _parse_json_object(envelope["response"])


def _extract_build_candidate(parser: UypoParser, source: str) -> tuple[RelationDecl, str, str]:
    """Parse and validate a candidate read-only build relation + invocation outside the live workspace.

    Returns ``(relation_decl, relation_source, invocation_expr_source)``.
    """
    cleaned = _strip_code_fence(source)
    if not cleaned:
        raise ValueError("Empty construction proposal.")
    parsed = parser.parse(cleaned, mode="Strict")
    if not parsed.ok or parsed.program is None:
        detail = parsed.stall.detail if parsed.stall else "Parse error"
        raise ValueError(f"Invalid Uypocode proposal: {detail}")

    stmts = parsed.program.statements
    if len(stmts) != 2:
        raise ValueError("Expected one read-only Relation declaration and one invocation.")

    rel_decl, invoke_stmt = stmts[0], stmts[1]
    if not isinstance(rel_decl, RelationDecl):
        raise ValueError("First statement must be a Relation declaration.")
    if isinstance(invoke_stmt, (AssignStmt, BindStmt, DictionaryDecl, FunctionDecl, ImportStmt, RelationDecl, StructureDecl)):
        raise ValueError("Second statement must be a read-only plan invocation.")

    effect_names = {m.name for m in rel_decl.modifiers}
    if "Read" not in effect_names or any(e in effect_names for e in ("Write", "External")):
        raise ValueError("Generated relation must be declared : Read with no Write or External effects.")

    # Reject mutations or declarations inside the relation body.
    def _scan_body(node: Any) -> None:
        if isinstance(node, (AssignStmt, DictionaryDecl, FunctionDecl, ImportStmt, RelationDecl, StructureDecl)):
            raise ValueError("Generated relation body may not mutate state or declare symbols.")
        if hasattr(node, "__dataclass_fields__"):
            for fname in node.__dataclass_fields__:
                child = getattr(node, fname)
                if isinstance(child, (list, tuple)):
                    for item in child:
                        _scan_body(item)
                else:
                    _scan_body(child)

    _scan_body(rel_decl.body)

    if len(rel_decl.target_path) < 2:
        raise ValueError("Invalid relation target or name.")
    target_type = ".".join(rel_decl.target_path[:-1])
    rel_name = rel_decl.target_path[-1]
    if not target_type or not rel_name:
        raise ValueError("Invalid relation target or name.")

    # Canonicalize directly from the parsed AST so comments or formatting
    # variations never confuse statement splitting. Unwrap `Build(<plan>)` or
    # `Apply(<plan>)` so isolated evaluation checks the plan without applying it.
    rel_source = format_node(rel_decl)
    plan_node = invoke_stmt
    if isinstance(invoke_stmt, CallExpr):
        callee = getattr(invoke_stmt.callee, "name", None)
        if callee in ("Build", "Apply"):
            if len(invoke_stmt.args) != 1:
                raise ValueError(f"{callee}(...) invocation must take one plan expression.")
            plan_node = invoke_stmt.args[0].value
    inv_source = format_node(plan_node)

    return rel_decl, rel_source, inv_source


@dataclass
class PendingBuild:
    """State for an in-progress multi-turn construction request (usable from CLI or Web UI)."""

    request_id: str
    utterance: str
    review: dict[str, Any]
    history: list[tuple[str, str]]


def _uypo_literal(value: Any) -> str:
    """Serialize a Python primitive/list/dict into a canonical Uypocode expression literal."""
    if value is None:
        return "Null"
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_uypo_literal(x) for x in value) + "]"
    if isinstance(value, dict):
        parts = [f"{k} = {_uypo_literal(v)}" for k, v in value.items()]
        return "(" + ", ".join(parts) + ")"
    raise ValueError(f"Cannot convert {type(value).__name__} to Uypocode literal.")


def _check_existing_save(path: Path) -> None:
    if not path.is_file():
        raise ValueError(f"Save file missing: {path}")
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            tables = {
                row[0]
                for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "uypo_manifest_journal" not in tables:
                if "registry_modules" in tables:
                    raise ValueError(
                        "Save was created by the legacy v6 processor. Resume it with its original processor."
                    )
                raise ValueError("Save file is not a valid Uypocessor manifest workspace.")
            count = db.execute(
                "SELECT COUNT(*) FROM uypo_manifest_journal WHERE kind = 'boot'"
            ).fetchone()[0]
            if count < 1:
                raise ValueError("Save lacks boot definitions.")
    except sqlite3.Error as exc:
        raise ValueError(f"Cannot read save {path}: {exc}") from exc


class ManifestSession:
    """Interactive session for any Uypocode 6.0 manifest world (Animals, Farm Haven, etc.)."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        model: str | None = None,
        threshold: float = 0.8,
        max_steps: int = DEFAULT_MAX_STEPS,
    ):
        if not 0.0 <= threshold <= 1.0:
            raise ValueError("threshold must be between 0.0 and 1.0")
        if max_steps < 1:
            raise ValueError("max_steps must be positive")
        self.db_path = str(db_path)
        self.model = model
        self.threshold = float(threshold)
        self.max_steps = max_steps
        self.parser = UypoParser()
        self._session_ns = uuid.uuid4()
        self.revision = 0
        self.build = self._build_cli if model else None
        self.pending_build: PendingBuild | None = None

        self.db = sqlite3.connect(self.db_path, timeout=15, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS uypo_manifest_journal (
                    seq INTEGER PRIMARY KEY,
                    seed TEXT UNIQUE NOT NULL,
                    source TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    budget INTEGER NOT NULL
                )"""
            )
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS uypo_manifest_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )"""
            )
            self._reset()
            self._sync()
        except Exception:
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    @property
    def workspace(self):
        return self.evaluator.workspace

    def _reset(self) -> None:
        self.evaluator = CompatEvaluator(parser=self.parser, max_steps=self.max_steps)
        self.revision = 0

    def _eval_program_raw(self, evaluator: CompatEvaluator, source: str, seed: str, budget: int):
        parsed = self.parser.parse(source, mode="Strict")
        if not parsed.ok or parsed.program is None:
            detail = parsed.stall.detail if parsed.stall else "Parse error"
            raise ValueError(detail)
        evaluator.max_steps = budget
        try:
            with stable_ids(seed):
                val = evaluator.eval_program(parsed.program)
        except RecursionError as exc:
            raise ValueError("Evaluation recursion budget exceeded.") from exc
        except (ArithmeticError, LookupError, TypeError, ValueError) as exc:
            raise ValueError(str(exc)) from exc
        finally:
            evaluator.workspace.host.emitted.clear()
        if isinstance(val, UypoStall):
            raise ValueError(val.detail or val.reason)
        return val

    def _sync(self) -> None:
        rows = self.db.execute(
            "SELECT seq, seed, source, budget FROM uypo_manifest_journal WHERE seq > ? ORDER BY seq",
            (self.revision,),
        ).fetchall()
        for row in rows:
            self._eval_program_raw(self.evaluator, row["source"], row["seed"], row["budget"])
            self.revision = row["seq"]

    def _clone_evaluator(self) -> CompatEvaluator:
        """Build an isolated, disposable evaluator replayed to the current journal revision."""
        clone = CompatEvaluator(parser=self.parser, max_steps=self.max_steps)
        rows = self.db.execute(
            "SELECT seed, source, budget FROM uypo_manifest_journal WHERE seq <= ? ORDER BY seq",
            (self.revision,),
        ).fetchall()
        for row in rows:
            self._eval_program_raw(clone, row["source"], row["seed"], row["budget"])
        clone.workspace.host.granted_capabilities.clear()
        return clone

    def _read_call(self, source: str) -> Any:
        """Run a read-only expression without writing to SQLite or triggering replay."""
        self._sync()
        seed = uuid.uuid5(self._session_ns, f"read:{self.revision}:{source}").hex
        parsed = self.parser.parse(source, mode="Strict")
        if not parsed.ok or parsed.program is None:
            detail = parsed.stall.detail if parsed.stall else "Parse error"
            raise ValueError(detail)
        self.evaluator.max_steps = self.max_steps
        try:
            with stable_ids(seed):
                val = self.evaluator.eval_program(parsed.program)
        except RecursionError as exc:
            raise ValueError("Evaluation recursion budget exceeded.") from exc
        finally:
            self.evaluator.workspace.host.emitted.clear()
        if isinstance(val, UypoStall):
            raise ValueError(val.detail or val.reason)
        return to_plain_data(val)

    def _commit_call(self, source: str, *, kind: str = "turn") -> Any:
        """Run one atomic submission and persist it to the SQLite journal."""
        dirty = True
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self._sync()
                seed = uuid.uuid5(self._session_ns, f"{self.revision}:{kind}:{source}").hex
                val = self._eval_program_raw(self.evaluator, source, seed, self.max_steps)
                plain = to_plain_data(val)
                json.dumps(plain, allow_nan=False)
                cursor = self.db.execute(
                    "INSERT INTO uypo_manifest_journal(seed, source, kind, budget) VALUES (?, ?, ?, ?)",
                    (seed, source, kind, self.max_steps),
                )
            self.revision = cursor.lastrowid
            dirty = False
            return plain
        finally:
            if dirty:
                self._reset()
                self._sync()

    def _load(self, path: Path | str, *, boot: bool = False) -> Any:
        text = Path(path).read_text(encoding="utf-8-sig")
        return self._commit_call(text, kind="boot" if boot else "load")

    def _call(self, source: str) -> Any:
        return self._commit_call(source, kind="turn")

    # ------------------------------------------------------------------
    # Standard Animals play.py Session API
    # ------------------------------------------------------------------

    def view(self) -> dict[str, Any]:
        return self._read_call('World.Perceive("player")')

    def preview(self, text: str) -> dict[str, Any]:
        return self._read_call(f"Evaluate(CommandAction({json.dumps(text)}))")

    def play(self, text: str) -> str:
        decision = self.preview(text)
        if not isinstance(decision, dict) or not decision.get("Allowed"):
            raise ValueError("That move is unavailable. Choose a listed move, look or help.")
        return self._commit_call(f"Apply(CommandAction({json.dumps(text)}))", kind="turn")

    # ------------------------------------------------------------------
    # Extended Engine & HTML Renderer Helpers
    # ------------------------------------------------------------------

    def can_undo(self) -> bool:
        row = self.db.execute(
            "SELECT 1 FROM uypo_manifest_journal WHERE kind != 'boot' LIMIT 1"
        ).fetchone()
        return row is not None

    def undo(self) -> dict[str, Any]:
        """Roll back the most recent non-boot submission and replay cleanly."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT seq, source, kind FROM uypo_manifest_journal ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            if row is None or row["kind"] == "boot":
                raise ValueError("Nothing to undo.")
            self.db.execute("DELETE FROM uypo_manifest_journal WHERE seq = ?", (row["seq"],))
        self.pending_build = None
        self._reset()
        self._sync()
        return {"undone_revision": row["seq"], "source": row["source"], "revision": self.revision}

    def inspect_object(self, name: str) -> dict[str, Any]:
        """Inspect a named top-level workspace instance via Inspect(name) or plain data."""
        if not _IDENT_RE.match(name):
            raise ValueError(f"Invalid object name: {name!r}")
        bindings = self.workspace.root_env.bindings
        if name not in bindings:
            raise ValueError(f"Unknown object: {name}")
        target = bindings[name]
        if not isinstance(target, UypoInstance):
            raise ValueError(f"{name} is not an inspectable world object.")
        try:
            return self._read_call(f"Inspect({name})")
        except ValueError:
            return to_plain_data(target)

    def world_snapshot(self) -> dict[str, Any]:
        """Return view + map + inspectable objects for UI/HTML renderers without journaling."""
        view = self.view()
        bindings = self.workspace.root_env.bindings
        places = None
        if "Places" in bindings:
            places = to_plain_data(bindings["Places"])
        inspectables = sorted(
            name
            for name, val in bindings.items()
            if isinstance(val, UypoInstance) and name != "World"
        )
        return {
            "view": view,
            "revision": self.revision,
            "can_undo": self.can_undo(),
            "can_build": bool(self.model) and "Construction" in view,
            "places": places,
            "inspectables": inspectables,
            "pending_build": (
                {
                    "request_id": self.pending_build.request_id,
                    "utterance": self.pending_build.utterance,
                    "question": self.pending_build.review.get("Question", ""),
                    "history": self.pending_build.history,
                }
                if self.pending_build is not None
                else None
            ),
        }

    # ------------------------------------------------------------------
    # Construction (/build) via Semantic_Interface + Isolated Validation
    # ------------------------------------------------------------------

    def _build_prompt(
        self,
        facts: dict[str, Any],
        utterance: str,
        history: list[tuple[str, str]],
    ) -> str:
        parts = [BUILD_PROMPT_TASK, "World: " + json.dumps(facts, ensure_ascii=False)]
        parts.append("Player request in JSON: " + json.dumps(utterance, ensure_ascii=False))
        if history:
            clarifications = [{"question": q, "answer": a} for q, a in history]
            parts.append("Prior clarifications in JSON: " + json.dumps(clarifications, ensure_ascii=False))
        return "\n".join(parts)

    def _validate_in_isolation(
        self, rel_decl: RelationDecl, rel_source: str, inv_source: str
    ) -> dict[str, Any]:
        target_name = ".".join(rel_decl.target_path[:-1])
        rel_name = rel_decl.target_path[-1]
        clone = self._clone_evaluator()
        sdef = clone.workspace.resolve_structure(target_name)
        if not isinstance(sdef, StructureDef):
            raise ValueError(f"Unknown target structure '{target_name}' for generated relation.")
        if clone.workspace.resolve_relation(sdef, rel_name) is not None:
            raise ValueError(f"Relation '{target_name}.{rel_name}' already exists.")
        seed_a = uuid.uuid5(self._session_ns, f"validate:rel:{self.revision}:{rel_source}").hex
        seed_b = uuid.uuid5(self._session_ns, f"validate:inv:{self.revision}:{inv_source}").hex
        self._eval_program_raw(clone, rel_source, seed_a, self.max_steps)
        checked = self._eval_program_raw(clone, inv_source, seed_b, self.max_steps)
        plan = to_plain_data(checked)
        if not isinstance(plan, dict):
            raise ValueError("Generated relation invocation did not return a plan Record.")
        return plan

    def build_step(self, player_text: str) -> dict[str, Any]:
        """Advance one turn of a /build request (works in both CLI and HTTP handlers).

        Returns a dict with ``status`` in ``{"clarify", "committed"}`` and either
        ``question`` or ``result``/``proposal``. Raises ``ValueError`` on blocked
        or invalid proposals without mutating the workspace.
        """
        if not self.model:
            raise ValueError("Construction requires a configured --model.")
        cleaned = player_text.strip()
        if not cleaned:
            raise ValueError("Enter a construction request or clarification.")

        facts = self._read_call("Construction()")
        if self.pending_build is None:
            request_id = f"build-{uuid.uuid4().hex[:8]}"
            utterance = cleaned
            history: list[tuple[str, str]] = []
            req_expr = f"SemanticRequest({json.dumps(request_id)}, \"player\", {json.dumps(utterance)})"
        else:
            request_id = self.pending_build.request_id
            utterance = self.pending_build.utterance
            question_asked = self.pending_build.review.get("Question", "")
            history = [*self.pending_build.history, (question_asked, cleaned)]
            # Reconstruct request with full clarification history via ClarifySemantic.
            req_expr = f"SemanticRequest({json.dumps(request_id)}, \"player\", {json.dumps(utterance)})"
            for q, a in history:
                req_expr = (
                    f"ClarifySemantic("
                    f"ReviewSemantic(SemanticProposal({req_expr}, \"\", (), 0.0, Question = {json.dumps(q)}), {self.threshold!r}), "
                    f"{json.dumps(a)})"
                )

        prompt = self._build_prompt(facts, utterance, history)
        reply = _query_ollama(self.model, prompt)

        raw_conf = reply.get("confidence", 0.0)
        if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)):
            raise ValueError("Model returned non-numeric confidence.")
        confidence = float(raw_conf)
        if not (0.0 <= confidence <= 1.0):
            raise ValueError("Model confidence outside [0.0, 1.0].")

        question = str(reply.get("question") or reply.get("emit_text") or reply.get("thought") or "").strip()
        interpretation = str(reply.get("interpretation") or utterance).strip()
        assumptions = reply.get("assumptions") or []
        if not isinstance(assumptions, list) or not all(isinstance(x, str) for x in assumptions):
            assumptions = []
        action_uypo = str(reply.get("action_uypo") or "").strip()

        # Always run ReviewSemantic BEFORE evaluating any proposed code.
        pre_question = question if (confidence < self.threshold or not action_uypo) else ""
        if confidence < self.threshold and not pre_question:
            pre_question = "What should be built, where, with which material, and from which source?"
        pre_draft_expr = (
            f"SemanticProposal({req_expr}, {json.dumps(interpretation)}, (), {confidence!r}, "
            f"Assumptions = {_uypo_literal(assumptions)}, "
            f"Relations = {_uypo_literal([action_uypo] if action_uypo else [])}, "
            f"Question = {json.dumps(pre_question)})"
        )
        review = self._read_call(f"ReviewSemantic({pre_draft_expr}, {self.threshold!r})")
        if review["Status"] == "Productive_Stall":
            self.pending_build = PendingBuild(
                request_id=request_id,
                utterance=utterance,
                review=review,
                history=history,
            )
            return {
                "status": "clarify",
                "request_id": request_id,
                "question": review["Question"],
                "review": review,
            }

        # Confidence passed: parse and validate candidate in isolation.
        rel_decl, rel_source, inv_source = _extract_build_candidate(self.parser, action_uypo)
        checked_plan = self._validate_in_isolation(rel_decl, rel_source, inv_source)
        plan_lit = _uypo_literal(checked_plan)

        draft_expr = (
            f"SemanticProposal({req_expr}, {json.dumps(interpretation)}, {plan_lit}, {confidence!r}, "
            f"Assumptions = {_uypo_literal(assumptions)}, "
            f"Relations = {_uypo_literal([rel_source])}, "
            f"Invocation = {json.dumps(inv_source)})"
        )
        preview_out = self._read_call(f"PreviewSemantic({draft_expr}, {self.threshold!r}, {plan_lit})")
        status = preview_out["Status"]
        if status == "Productive_Stall":
            self.pending_build = PendingBuild(
                request_id=request_id,
                utterance=utterance,
                review=preview_out,
                history=history,
            )
            return {
                "status": "clarify",
                "request_id": request_id,
                "question": preview_out["Question"],
                "review": preview_out,
            }
        if status == "Blocked":
            self.pending_build = None
            reqs = (preview_out.get("Decision") or {}).get("Requirements") or {}
            failed = [k for k, v in reqs.items() if v is False]
            detail = ", ".join(failed) if failed else "World requirements not met."
            raise ValueError(f"World checks failed: {detail}")
        if status != "Ready":
            self.pending_build = None
            raise ValueError(f"Unexpected semantic review status: {status}")

        # Atomic commit: register the validated relation and apply the checked plan together.
        commit_source = f"{rel_source}\nApply({inv_source})"
        result_text = self._commit_call(commit_source, kind="build")
        self.pending_build = None
        return {
            "status": "committed",
            "request_id": request_id,
            "relation": rel_source,
            "invocation": inv_source,
            "plan": checked_plan,
            "result": result_text,
        }

    def cancel_build(self) -> None:
        self.pending_build = None

    def _build_cli(self, ask: Callable[[str], str]) -> str:
        self.pending_build = None
        prompt = "What would you like to build? "
        try:
            while True:
                answer = ask(prompt)
                if not answer or answer.strip().lower() in ("/cancel", "cancel"):
                    self.pending_build = None
                    return "Construction cancelled."
                step = self.build_step(answer)
                if step["status"] == "clarify":
                    q = step["question"].strip()
                    if not q.endswith("?"):
                        q = "What should be built, where, with which material, and from which source?"
                    prompt = f"Productive_Stall | {q} "
                    continue
                return step["result"]
        except Exception:
            self.pending_build = None
            raise


@contextmanager
def open_world(world: Path | None, save: Path | None, *, model: str | None = None, threshold: float = 0.8):
    """Context manager matching Animals' ``play.py --adapter`` contract.

    - ``world`` is a ``Path`` to ``World_Manifest.json`` or a ``.uypo`` world file
      for a new game, or ``None`` to resume an existing ``save``.
    - ``save`` is a ``Path`` to a SQLite database file, or ``None`` for a
      temporary in-memory/tempdir session.
    """
    with TemporaryDirectory() as tmp:
        creating = world is not None
        if save is not None:
            path = Path(save)
        else:
            if not creating:
                raise ValueError("Provide a save file to resume.")
            path = Path(tmp) / "session.db"

        try:
            if creating:
                _, files = resolve_manifest(Path(world))
                if save is not None:
                    try:
                        path.touch(exist_ok=False)
                    except FileExistsError:
                        raise ValueError(
                            f"Save already exists. Use --resume {path} or a new filename."
                        ) from None
            else:
                _check_existing_save(path)

            ready = False
            session: ManifestSession | None = None
            try:
                session = ManifestSession(path, model=model, threshold=threshold)
                if creating:
                    for file_path in files:
                        session._load(file_path, boot=True)
                view = session._read_call("Initialize()")
                if not isinstance(view, dict) or not REQUIRED_VIEW_FIELDS.issubset(view):
                    raise ValueError("The world did not return a complete initial view.")
                ready = True
                yield session
            finally:
                if session is not None:
                    session.close()
                if creating and not ready and save is not None:
                    path.unlink(missing_ok=True)
        except sqlite3.Error as exc:
            raise RuntimeError(f"Cannot use workspace {path}: {exc}") from exc
