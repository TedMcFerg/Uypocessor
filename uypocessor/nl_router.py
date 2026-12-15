"""Open-mode natural-language routing, refinement feedback, Slang backup, and Productive_Stall fallback."""
from __future__ import annotations

from dataclasses import dataclass, replace
from http.client import HTTPException
import json
import os
import re
from typing import Sequence
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .dictionary_index import (
    ContextBudgetManager,
    ContextSlice,
    DiscoveryContext,
    tokenize,
)
from .evaluator import UypoInstance, UypoProductiveStall, UypoRecord, UypoSketch
from .processor import Processor, Result
from .slang import SlangDictionary
from .uypo_parser import DictionaryDecl, ImportStmt
from .uypo_writer import project_module_schemas

DEFAULT_OLLAMA_MODEL = "ornith-1.5:9b"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
DEFAULT_CONFIDENCE_THRESHOLD = 0.50
DEFAULT_CATALOG_TOKEN_BUDGET = 900
MAX_RESPONSE_BYTES = 131_072
MAX_REPAIR_ATTEMPTS = 2
MAX_RUNTIME_REPAIRS = 1
MAX_PENDING_FRAGMENTS = 5
MAX_RECENT_TURNS = 5

_CODE_FENCE_RE = re.compile(r"^```(?:uypocode|uypo|json)?\s*\r?\n([\s\S]*?)\r?\n```$", re.IGNORECASE)

# Translator-originated runtime stalls that warrant a bounded self-correction retry
# during preview (real domain stalls like Insufficient_Water are never hidden).
_REPAIRABLE_RUNTIME_STALLS = frozenset({
    "Attribute_Error",
    "Missing_Field",
    "Unmodeled_Sketch_Operation",
    "Private_Symbol",
    "Undefined_Symbol",
    "Unknown_Field",
    "Unknown_Member",
    "Unknown_Method",
    "Missing_Argument",
    "Too_Many_Arguments",
    "Unexpected_Argument",
    "Duplicate_Argument",
    "Type_Mismatch",
    "Type_Error",
    "Not_Callable",
    "Missing_Required_Field",
    "Invalid_Arguments",
})


@dataclass(frozen=True)
class TurnRecord:
    """Compact summary of one prior console turn for rolling conversational context."""

    user_input: str
    compiled_source: str | None = None
    outcome_summary: str = ""


@dataclass(frozen=True)
class TranslationAssessment:
    """Structured confidence-gated output from the local Ollama translator."""

    confidence: float
    source: str = ""
    thought: str = ""
    reply: str | None = None
    supersedes_prior: bool = True


@dataclass(frozen=True)
class OpenTurnOutcome:
    """Outcome of processing one input line in Open mode."""

    result: Result
    translated_source: str | None = None
    confidence: float | None = None
    productive_stall: bool = False
    supersedes_prior: bool = False
    resolution_note: str | None = None
    learned_slang: str | None = None


def resolve_ollama_model(cli_model: str | None = None, *, no_ollama: bool = False) -> str | None:
    """Resolve the active local Ollama model (CLI flag > env var > default)."""
    if no_ollama:
        return None
    if cli_model is not None:
        cleaned = cli_model.strip()
        return cleaned or None
    env_model = os.environ.get("UYPOCESSOR_OLLAMA_MODEL", "").strip()
    return env_model or DEFAULT_OLLAMA_MODEL


def _clamp01(value: float) -> float:
    if value != value:  # NaN
        return 0.0
    return max(0.0, min(1.0, value))


def _strip_code_fence(text: str) -> str:
    cleaned = text.strip()
    match = _CODE_FENCE_RE.match(cleaned)
    return match.group(1).strip() if match else cleaned


def _parse_json_object(raw: str) -> dict:
    """Parse a JSON object resiliently, tolerating code fences and raw control chars."""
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
    if last_exc is not None:
        raise last_exc
    raise json.JSONDecodeError("Expected a JSON object from Ollama.", text, 0)


def _record_productive_stall(processor: Processor, reason: str, yield_note: str) -> Result:
    ps = UypoProductiveStall(reason=reason, yield_note=yield_note)
    processor.workspace.productive_stalls.append(ps)
    return Result(
        ok=True,
        value=ps.to_plain(),
        surface="Natural_Prose",
        revision=processor.revision,
    )


def summarize_result_for_history(result: Result) -> str:
    """Build a short, single-line summary of a turn result for rolling context."""
    if not result.ok:
        stall = result.stall or {}
        reason = stall.get("reason", "Stall")
        detail = stall.get("detail", "")
        text = f"Stall({reason}: {detail})" if detail and detail != reason else f"Stall({reason})"
        return text[:120]
    val = result.value
    if isinstance(val, dict) and val.get("__uypo__") == "Productive_Stall":
        return f"Productive_Stall({val.get('Reason', '')}: {val.get('Yield', '')})"[:120]
    if isinstance(val, dict) and val.get("__uypo__") == "Sketch":
        return f"Sketch {val.get('name', '')}({val.get('fields', {})})"[:120]
    if isinstance(val, dict) and val.get("__uypo__") == "Instance":
        return f"{val.get('__structure__', 'Instance')}"[:120]
    if isinstance(val, str):
        return val.replace("\n", " ")[:120]
    return json.dumps(val, ensure_ascii=False)[:120]


def _format_scalar_preview(val: object) -> str | None:
    if val is None:
        return "Null"
    if isinstance(val, bool):
        return "True" if val else "False"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, str):
        clipped = val if len(val) <= 48 else val[:45] + "..."
        return json.dumps(clipped, ensure_ascii=False)
    return None


def _active_value_summary(processor: Processor, *, max_chars: int = 1200) -> str:
    """Read-only summary of safe scalar bindings and live instance/sketch fields."""
    lines: list[str] = []
    for name, val in processor.workspace.root_env.bindings.items():
        scalar = _format_scalar_preview(val)
        if scalar is not None:
            lines.append(f"  - {name} = {scalar}")
        elif isinstance(val, UypoInstance):
            parts = []
            for fname, fval in val.fields.items():
                fscalar = _format_scalar_preview(fval)
                if fscalar is not None:
                    parts.append(f"{fname} = {fscalar}")
            summary = ", ".join(parts)
            lines.append(f"  - {name}: {val.struct_def.qualified_name}({summary})")
        elif isinstance(val, UypoSketch):
            parts = []
            for fname, fval in val.fields.items():
                fscalar = _format_scalar_preview(fval)
                if fscalar is not None:
                    parts.append(f"{fname} = {fscalar}")
            lines.append(f"  - {name}: Sketch({', '.join(parts)})")
        elif isinstance(val, UypoRecord):
            parts = []
            for fname, fval in val.fields.items():
                fscalar = _format_scalar_preview(fval)
                if fscalar is not None:
                    parts.append(f"{fname} = {fscalar}")
            lines.append(f"  - {name}: Record({', '.join(parts)})")
    text = "\n".join(lines)
    return text[:max_chars] if text else "  (none)"


def _format_schema_block(processor: Processor) -> str:
    schema = processor.schema(max_chars=4800).strip()
    if schema:
        first_line, _, rest = schema.partition("\n")
        schema_block = f"ACTIVE BINDINGS:\n{first_line}\n"
        if rest.strip():
            schema_block += f"\nPUBLIC DICTIONARIES & OPERATIONS:\n{rest}\n"
        return schema_block
    return "ACTIVE BINDINGS:\n(none)\n"


def _recent_operation_hints(recent_turns: Sequence[TurnRecord]) -> tuple[str, ...]:
    ops: list[str] = []
    for turn in recent_turns[-MAX_RECENT_TURNS:]:
        if turn.compiled_source:
            ops.append(turn.compiled_source)
        elif turn.user_input:
            ops.append(turn.user_input)
    return tuple(ops)


def build_budgeted_catalog_context(
    processor: Processor,
    text: str = "",
    *,
    prior_fragments: Sequence[str] = (),
    recent_turns: Sequence[TurnRecord] = (),
    token_budget: int = DEFAULT_CATALOG_TOKEN_BUDGET,
) -> ContextSlice:
    """Build a token-budgeted, non-truncating hierarchical dictionary slice for the model prompt."""
    loaded = tuple(processor.workspace.modules.keys())
    explicit = tuple(_mentioned_unloaded_modules(processor, text))
    ctx = DiscoveryContext(
        query=text,
        explicit_names=explicit,
        workspace_types=processor.active_workspace_types(),
        active_goals=tuple(prior_fragments),
        loaded_modules=loaded,
        recent_operations=_recent_operation_hints(recent_turns),
        exclude_loaded=True,
    )
    mgr = ContextBudgetManager(processor.dictionary_index)
    cslice = mgr.pack(ctx, token_budget=token_budget, max_level2=3, max_level1=40)
    processor._last_context_slice = cslice
    return cslice


def _format_catalog_block(
    processor: Processor,
    *,
    query: str = "",
    prior_fragments: Sequence[str] = (),
    recent_turns: Sequence[TurnRecord] = (),
    token_budget: int = DEFAULT_CATALOG_TOKEN_BUDGET,
) -> str:
    """Hierarchical, token-budgeted available dictionary block (never truncates mid-entry)."""
    cslice = build_budgeted_catalog_context(
        processor,
        query,
        prior_fragments=prior_fragments,
        recent_turns=recent_turns,
        token_budget=token_budget,
    )
    return cslice.rendered


def _newly_imported_modules(processor: Processor, source: str) -> list[str]:
    parsed = processor.parser.parse(source, mode="Strict")
    if not parsed.ok or not parsed.program:
        return []
    loaded = set(processor.workspace.modules.keys())
    found: list[str] = []
    for stmt in parsed.program.statements:
        if isinstance(stmt, ImportStmt):
            mod_name = ".".join(stmt.module_path)
            if mod_name not in loaded and mod_name not in found:
                found.append(mod_name)
    return found


def _mentioned_unloaded_modules(processor: Processor, text: str) -> list[str]:
    """Detect unloaded dictionary names explicitly referenced by the user's text."""
    loaded = set(processor.workspace.modules.keys())
    lowered = text.casefold()
    found: list[str] = []
    for entry in processor.catalog():
        name = entry["name"]
        if name in loaded or name in found:
            continue
        if re.search(rf"\b{re.escape(name.casefold())}\b", lowered):
            found.append(name)
    return found


def _project_unloaded_schemas(processor: Processor, module_names: Sequence[str], *, max_chars: int = 2000) -> str:
    parts = []
    for name in module_names:
        descs = processor.loader.by_name.get(name, ())
        if not descs:
            continue
        parts.append(project_module_schemas(descs[0].program, max_chars=max_chars))
    return "\n".join(parts)[:max_chars]


def _format_recent_turns(recent_turns: Sequence[TurnRecord]) -> str:
    if not recent_turns:
        return ""
    lines = []
    for turn in recent_turns[-MAX_RECENT_TURNS:]:
        step = f" -> `{turn.compiled_source}`" if turn.compiled_source else ""
        outcome = f" => {turn.outcome_summary}" if turn.outcome_summary else ""
        lines.append(f'  - User: "{turn.user_input}"{step}{outcome}')
    return "RECENT CONVERSATION:\n" + "\n".join(lines) + "\n\n"


def _build_prompt(
    processor: Processor,
    text: str,
    *,
    threshold: float,
    prior_fragments: Sequence[str] = (),
    recent_turns: Sequence[TurnRecord] = (),
    failed_source: str | None = None,
    error_kind: str = "syntax",
    error_detail: str | None = None,
) -> str:
    prior_block = ""
    if prior_fragments:
        lines = "\n".join(f"  - {frag}" for frag in prior_fragments)
        prior_block = (
            "PRIOR UNRESOLVED FRAGMENTS (combine only if LATEST INPUT clarifies them; "
            "otherwise ignore them and set supersedes_prior=true):\n"
            f"{lines}\n\n"
        )

    history_block = _format_recent_turns(recent_turns)

    repair_block = ""
    if failed_source and error_detail:
        heading = (
            "PREVIOUS DRAFT FAILED RUNTIME PREVIEW — FIX THE CODE (OR USE `Sketch` FOR NEW CONCEPTS / `reply` FOR QUESTIONS):"
            if error_kind == "runtime"
            else "PREVIOUS DRAFT FAILED STRICT UYPOCODE PARSING — FIX THE SYNTAX:"
        )
        repair_block = f"{heading}\nDraft:\n{failed_source}\nError: {error_detail}\n\n"

    schema_block = _format_schema_block(processor)
    values_block = _active_value_summary(processor)
    catalog_block = _format_catalog_block(
        processor,
        query=text,
        prior_fragments=prior_fragments,
        recent_turns=recent_turns,
    )
    mentioned = _mentioned_unloaded_modules(processor, text)
    referenced_schema = ""
    if mentioned:
        # Level 2 signatures are packed cleanly inside catalog_block; include full projected
        # schema only when explicitly referenced dictionaries need extra signature detail.
        projected = _project_unloaded_schemas(processor, mentioned, max_chars=1800)
        if projected:
            referenced_schema = (
                "REFERENCED DICTIONARY SIGNATURES (import before using):\n"
                f"{projected}\n\n"
            )
    return (
        "You are the Uypocode translator for a general-purpose live workspace processor.\n"
        f"Confidence threshold: {threshold:.2f}. Output ONLY one JSON object (no raw newlines in strings):\n"
        '{"confidence": 0.0..1.0, "source": "<Uypocode or empty>", "thought": "<1 sentence>", '
        '"reply": null or "<text>", "supersedes_prior": true or false}\n\n'
        "RULES:\n"
        "1. CAPABILITY / 'CAN I ...?' / 'WHAT CAN YOU DO?' -> leave `source` empty, answer in `reply` (NEVER mutate or invent dummy numbers).\n"
        "2. LIVE QUERIES -> emit Uypocode in `source`, `reply: null`. For 'what does the workspace look like?', emit `Workspace.Inspect()`.\n"
        "   NEVER invent nonexistent field chains (like `Obj.hear.what`)! If the user asks about an UNMODELED attribute, mental state, "
        "or interaction not present in LIVE WORKSPACE VALUES (e.g. 'What does Alice think...?', 'What does Bob hear?', 'Does Bob hear the bird?'), "
        "leave `source` empty, set `confidence` < threshold (or answer in `reply` if stating what IS vs IS NOT modeled), citing existing live facts "
        "(e.g. shared Location) and suggesting how to model it.\n"
        "3. OPERATIONS & IMPORTS -> declared `Function`/`Relation` ops run in memory and are allowed (`Does_Not_Grant` only excludes external hardware/IO). "
        "You may `Import` an AVAILABLE DICTIONARY and use it in the same turn.\n"
        "4. OPEN-WORLD `Sketch` vs `Structure`:\n"
        "   - Phrases like 'New <kind> <name>' (e.g. 'New location forest', 'New crop carrot') ALWAYS create a new `Sketch` entity "
        "(`Sketch Forest : Kind = \"location\"`), NEVER mutate an unrelated previous entity's field!\n"
        "   - Existing `Sketch` in LIVE WORKSPACE VALUES (when explicitly named): NEVER re-declare `Sketch Name` — update/add fields directly "
        "(`Aria.Weapon = \"shield\"`, `Aria.HP = Aria.HP - 15`).\n"
        "   - Formal `Structure` uses `;` or newlines between fields (NEVER commas!): `Structure Character { Role: Text; HP: Number; Weapon: Text }`.\n"
        "   - Crystallize a Sketch into a Structure: `Aria := Aria.Crystallize(-> Character)`.\n"
        "   - Never output `Dictionary` declarations.\n"
        "5. OTHER SYNTAX: `X := expr` (bind a bare variable name — NEVER write a type before `X` and NEVER use `:=` on a dotted field like `Obj.F := ...`), "
        "`X = expr` / `Obj.Field = expr` (update), `10..20` / `5 +- 1` / `~50` (intervals), `Band(\"Warm\", Low = 20, High = 30)`, `[1, 2]`, `(K = 1)`.\n"
        "6. AMBIGUITY: if required values/targets are missing (e.g. 'adjust it a bit'), set `confidence` < threshold, `source: \"\"`, `reply: null`.\n\n"
        "EXAMPLES:\n"
        'Input: "what does the workspace look like?" -> {"confidence": 0.95, "source": "Workspace.Inspect()", "thought": "Inspect live workspace.", "reply": null, "supersedes_prior": true}\n'
        'Input: "new location forest" -> {"confidence": 0.93, "source": "Sketch Forest : Kind = \\"location\\"", "thought": "Create new Sketch Forest instead of mutating another entity.", "reply": null, "supersedes_prior": true}\n'
        'Input: "move Aria to the ridge" (Aria is already a Sketch) -> {"confidence": 0.92, "source": "Aria.Location = \\"ridge\\"", "thought": "Update existing Sketch Aria.", "reply": null, "supersedes_prior": true}\n'
        'Input: "create a Hero structure with Role and HP, then crystallize Aria into it" -> {"confidence": 0.92, "source": "Structure Hero { Role: Text; HP: Number }\\nAria := Aria.Crystallize(-> Hero)", "thought": "Declare Structure Hero with semicolon-separated fields and crystallize Aria.", "reply": null, "supersedes_prior": true}\n'
        'Input: "make a queue called Jobs using Computer_Basics and add build" -> {"confidence": 0.94, "source": "Import Computer_Basics@\\"1.0.0\\" as CB\\nJobs := CB.Queue.New()\\nJobs.Enqueue(\\"build\\")", "thought": "Import Computer_Basics, instantiate Queue with :=, and call Enqueue.", "reply": null, "supersedes_prior": true}\n'
        'Input: "does Aria hear the wolf?" (both have Location = "ridge", no Sound/Hearing modeled) -> {"confidence": 0.30, "source": "", "thought": "Aria and Wolf share Location \'ridge\', but neither Sound nor a Hearing relation is modeled yet; set Wolf.Sound or check Aria.Location == Wolf.Location.", "reply": null, "supersedes_prior": true}\n'
        'Input: "can I take items out of Bin?" -> {"confidence": 0.92, "source": "", "thought": "Capability question.", "reply": "Yes — call Bin.Take(...) or update Bin.Count directly.", "supersedes_prior": true}\n'
        'Input: "adjust it a bit" -> {"confidence": 0.20, "source": "", "thought": "Missing target and numeric amount.", "reply": null, "supersedes_prior": false}\n\n'
        f"{schema_block}\n"
        f"LIVE WORKSPACE VALUES:\n{values_block}\n\n"
        f"{referenced_schema}"
        f"{catalog_block}"
        f"{history_block}"
        f"{prior_block}"
        f"{repair_block}"
        f"LATEST INPUT:\n{text}\n"
    )


def _build_refinement_prompt(
    processor: Processor,
    text: str,
    *,
    threshold: float,
    stall_reason: str,
    stall_yield: str,
    slang_block: str = "",
    prior_fragments: Sequence[str] = (),
    recent_turns: Sequence[TurnRecord] = (),
    failed_source: str | None = None,
    error_detail: str | None = None,
) -> str:
    schema_block = _format_schema_block(processor)
    values_block = _active_value_summary(processor)
    slang_section = (
        f"SLANG BACKUP DICTIONARY (learned project aliases — use when the input is an analogous phrase):\n{slang_block}\n\n"
        if slang_block
        else "SLANG BACKUP DICTIONARY:\n  (empty — you may still map clear domain synonyms using LIVE WORKSPACE VALUES)\n\n"
    )
    history_block = _format_recent_turns(recent_turns)
    prior_block = ""
    if prior_fragments:
        lines = "\n".join(f"  - {frag}" for frag in prior_fragments)
        prior_block = f"PRIOR UNRESOLVED FRAGMENTS:\n{lines}\n\n"

    repair_block = ""
    if failed_source and error_detail:
        repair_block = (
            "PREVIOUS REFINEMENT DRAFT FAILED VERIFICATION — FIX IT:\n"
            f"Draft:\n{failed_source}\nError: {error_detail}\n\n"
        )

    return (
        "You are running the REFINEMENT & SLANG BACKUP PASS after an initial Productive_Stall.\n"
        f"Execution confidence threshold: {threshold:.2f}.\n\n"
        "Respond with ONLY a single JSON object (single-line strings, no raw newlines inside strings) with keys:\n"
        '{"confidence": 0.0..1.0, "source": "<executable Uypocode or empty>", '
        '"thought": "<1 concise sentence explaining the mapping or actionable next step>", '
        '"reply": null, "supersedes_prior": true or false}\n\n'
        "REFINEMENT RULES:\n"
        "1. CHECK SLANG BACKUP FIRST: If the user's phrase is synonymous with an entry in the Slang Backup "
        "Dictionary (e.g. 'water the crops', 'water the carrots', 'water the veggies' matching 'water the plants'), "
        "map it to the same canonical Uypocode `source` with `confidence >= 0.85`.\n"
        "2. RESOLVE DOMAIN SYNONYMS WITH EXISTING WORKSPACE BINDINGS (EVEN IF SLANG IS EMPTY): Users naturally "
        "refer to modeled concepts with everyday words (e.g. 'plants', 'crops', 'carrots', 'veggies' for garden beds; "
        "'animals', 'livestock' for a herd). If there is ONE clear matching declared operation AND its required arguments "
        "already exist as live workspace bindings under LIVE WORKSPACE VALUES, call that operation with those existing "
        "binding names (e.g. `Obj.Op(BindingA, BindingB)`) with `confidence >= 0.80`.\n"
        "3. OPEN-WORLD CREATION & SKETCH UPDATES: If the user introduces a new object not in the dictionaries, create a `Sketch`. "
        "If the target ALREADY EXISTS as a `Sketch` in LIVE WORKSPACE VALUES, update or add a field on it directly "
        "(e.g. `Carrot.Location = \"bed\"`, `Carrot.Water = 1`, `Hero.Status = \"rested\"`) instead of re-declaring `Sketch`!\n"
        "4. NEVER INVENT MAGIC NUMBERS OR NONEXISTENT FIELDS: Only use numbers stated by the user OR existing workspace bindings, "
        "and NEVER invent unmodeled field chains like `Bob.hear.what`. If the user asks about an unmodeled sensory/mental interaction "
        "(e.g. hearing, thinking) or an unspecified vague amount ('a little bit', 'some'), DO NOT guess — keep `confidence` below "
        "threshold, leave `source` empty, and state what IS known in LIVE WORKSPACE VALUES plus how to model the missing part.\n"
        "5. Never output `Dictionary` declarations.\n\n"
        "EXAMPLES:\n"
        'Input: "feed the animals" (Live values: Herd = 5, Portion = 2, Barn: Farm.Pen; Relation Pen.Feed(Count, Size))\n'
        'JSON: {"confidence": 0.88, "source": "Barn.Feed(Herd, Portion)", "thought": "Mapped \'animals\' to Barn.Feed using active bindings Herd and Portion.", "reply": null, "supersedes_prior": true}\n\n'
        'Input: "nourish the livestock" (Slang has "feed the animals" => Barn.Feed(Herd, Portion))\n'
        'JSON: {"confidence": 0.92, "source": "Barn.Feed(Herd, Portion)", "thought": "Matched slang backup alias for feeding via Barn.Feed(Herd, Portion).", "reply": null, "supersedes_prior": true}\n\n'
        'Input: "feed them a little bit" (Live values: Herd = 5, Portion = 2)\n'
        'JSON: {"confidence": 0.20, "source": "", "thought": "\'a little bit\' is vague; specify a count and portion, or say \'feed the animals\' to use Herd (5) and Portion (2).", "reply": null, "supersedes_prior": false}\n\n'
        f"{schema_block}\n"
        f"LIVE WORKSPACE VALUES:\n{values_block}\n\n"
        f"{slang_section}"
        f"{history_block}"
        f"{prior_block}"
        f"{repair_block}"
        f"INITIAL PRODUCTIVE STALL:\n  Reason: {stall_reason}\n  Yield: {stall_yield}\n\n"
        f"ORIGINAL USER INPUT:\n{text}\n"
    )


def _call_ollama_json(model: str, prompt: str, *, timeout: int = 60) -> TranslationAssessment:
    body = json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.1, "num_predict": 512, "num_ctx": 4096},
    }).encode("utf-8")

    reply_obj: dict | None = None
    for attempt in range(2):
        request = Request(
            DEFAULT_OLLAMA_URL,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                data = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            if exc.code >= 500 and attempt == 0:
                continue
            raise
        if len(data) > MAX_RESPONSE_BYTES:
            raise ValueError("Ollama response too large.")
        envelope = json.loads(data)
        if not isinstance(envelope, dict) or not isinstance(envelope.get("response"), str):
            raise ValueError("Invalid Ollama response envelope.")
        try:
            reply_obj = _parse_json_object(envelope["response"])
            break
        except json.JSONDecodeError:
            if attempt == 1:
                raise

    assert reply_obj is not None
    raw_conf = reply_obj.get("confidence", 0.0)
    try:
        confidence = _clamp01(float(raw_conf)) if not isinstance(raw_conf, bool) else 0.0
    except (TypeError, ValueError):
        confidence = 0.0

    raw_source = ""
    for key in ("source", "action_uypo", "uypocode", "code"):
        candidate_val = reply_obj.get(key)
        if isinstance(candidate_val, str) and candidate_val.strip():
            raw_source = candidate_val
            break
    source = _strip_code_fence(raw_source) if raw_source else ""

    thought = str(reply_obj.get("thought") or "").strip()
    raw_reply = reply_obj.get("reply", reply_obj.get("emit_text"))
    reply = str(raw_reply).strip() if isinstance(raw_reply, str) and raw_reply.strip() else None
    supersedes_prior = bool(reply_obj.get("supersedes_prior", True))
    return TranslationAssessment(
        confidence=confidence,
        source=source,
        thought=thought,
        reply=reply,
        supersedes_prior=supersedes_prior,
    )


def translate_natural_language(
    processor: Processor,
    text: str,
    *,
    model: str,
    threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    prior_fragments: Sequence[str] = (),
    recent_turns: Sequence[TurnRecord] = (),
    failed_source: str | None = None,
    error_kind: str = "syntax",
    syntax_error: str | None = None,
    timeout: int = 60,
) -> TranslationAssessment:
    """Request one bounded, JSON-formatted translation assessment from local Ollama."""
    prompt = _build_prompt(
        processor,
        text,
        threshold=threshold,
        prior_fragments=prior_fragments,
        recent_turns=recent_turns,
        failed_source=failed_source,
        error_kind=error_kind,
        error_detail=syntax_error,
    )
    return _call_ollama_json(model, prompt, timeout=timeout)


def refine_productive_stall(
    processor: Processor,
    text: str,
    *,
    model: str,
    threshold: float,
    stall_reason: str,
    stall_yield: str,
    slang: SlangDictionary | None = None,
    prior_fragments: Sequence[str] = (),
    recent_turns: Sequence[TurnRecord] = (),
    failed_source: str | None = None,
    syntax_error: str | None = None,
    timeout: int = 60,
) -> TranslationAssessment:
    """Run one grounded refinement pass using live workspace values and the Slang backup dictionary."""
    prompt = _build_refinement_prompt(
        processor,
        text,
        threshold=threshold,
        stall_reason=stall_reason,
        stall_yield=stall_yield,
        slang_block=slang.format_for_prompt() if slang is not None else "",
        prior_fragments=prior_fragments,
        recent_turns=recent_turns,
        failed_source=failed_source,
        error_detail=syntax_error,
    )
    return _call_ollama_json(model, prompt, timeout=timeout)


def _validate_candidate_source(processor: Processor, source: str) -> tuple[bool, str | None]:
    parsed = processor.parser.parse(source, mode="Strict")
    if not parsed.ok or not parsed.program or not parsed.program.statements:
        detail = parsed.stall.detail if parsed.stall else "Empty or invalid Uypocode program."
        return False, detail
    if any(isinstance(s, DictionaryDecl) for s in parsed.program.statements):
        return False, "Disallowed_Declaration"
    return True, None


def _is_repairable_runtime_stall(trial: Result, *, newly_imported: set[str] | frozenset[str] = frozenset()) -> bool:
    if trial.ok or not trial.stall:
        return False
    reason = trial.stall.get("reason")
    if trial.resolution is not None and trial.resolution.action == "Request_Relation_Draft":
        # Allow repair ONLY when the miss is on a module newly imported in this turn
        # whose exact relation names the translator had not seen yet.
        owner_mod = trial.resolution.receiver_type.partition(".")[0]
        return owner_mod in newly_imported
    return reason in _REPAIRABLE_RUNTIME_STALLS


def _preview_and_commit(
    processor: Processor,
    source: str,
    *,
    preview: bool,
    newly_imported: set[str] | frozenset[str] = frozenset(),
) -> tuple[Result, bool]:
    """Preview candidate first; preserve ephemeral session stalls across preview reset."""
    saved_ps = list(processor.workspace.productive_stalls)
    trial = processor.execute(source, guided=False, preview=True)
    existing_ids = {ps.record_id for ps in processor.workspace.productive_stalls}
    for ps in saved_ps:
        if ps.record_id not in existing_ids:
            processor.workspace.productive_stalls.append(ps)
    if trial.ok:
        if preview:
            return replace(trial, surface="Natural_Prose"), False
        committed = processor.execute(source, guided=False, expected_revision=trial.revision)
        return replace(committed, surface="Natural_Prose"), False
    if _is_repairable_runtime_stall(trial, newly_imported=newly_imported):
        return replace(trial, surface="Natural_Prose"), True
    return replace(trial, surface="Natural_Prose"), False


def _try_slang_exact(
    processor: Processor,
    text: str,
    slang: SlangDictionary | None,
    *,
    preview: bool,
) -> OpenTurnOutcome | None:
    if slang is None:
        return None
    entry = slang.lookup(text)
    if entry is None:
        return None
    ok, _ = _validate_candidate_source(processor, entry.target)
    if not ok:
        return None
    executed = processor.execute(entry.target, guided=False, preview=preview)
    executed = replace(executed, surface="Natural_Prose")
    return OpenTurnOutcome(
        result=executed,
        translated_source=entry.target,
        confidence=1.0,
        supersedes_prior=executed.ok,
        resolution_note=f'slang backup: "{entry.phrase}"',
    )


def handle_open_input(
    processor: Processor,
    text: str,
    *,
    model: str | None = None,
    threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    preview: bool = False,
    prior_fragments: Sequence[str] = (),
    recent_turns: Sequence[TurnRecord] = (),
    slang: SlangDictionary | None = None,
) -> OpenTurnOutcome:
    """Route deterministic Uypocode/CNL/Sketch locally; send natural prose to Ollama, Slang backup, or Productive_Stall."""
    decision = processor.parser.classify_route(text, mode="Open")
    if decision.route == "deterministic_local":
        result = processor.execute(text, guided=True, preview=preview)
        return OpenTurnOutcome(result=result, supersedes_prior=result.ok)

    if not model:
        exact = _try_slang_exact(processor, text, slang, preview=preview)
        if exact is not None:
            return exact
        res = _record_productive_stall(
            processor,
            "Natural_Language_Unresolved",
            "Could not parse input deterministically and Ollama is disabled. "
            "Rephrase in Uypocode/Precise English or enable Ollama.",
        )
        return OpenTurnOutcome(result=res, productive_stall=True, supersedes_prior=False)

    # Pass 1: Primary LLM translation with bounded syntax & preview runtime-error repair.
    failed_source: str | None = None
    error_kind = "syntax"
    error_detail: str | None = None
    runtime_repairs = 0
    syntax_repairs = 0
    pass1_stall: tuple[str, str, float | None, bool] | None = None

    while True:
        try:
            assessment = translate_natural_language(
                processor,
                text,
                model=model,
                threshold=threshold,
                prior_fragments=prior_fragments,
                recent_turns=recent_turns,
                failed_source=failed_source,
                error_kind=error_kind,
                syntax_error=error_detail,
            )
        except (OSError, HTTPException, ValueError, TypeError, KeyError, RecursionError) as exc:
            exact = _try_slang_exact(processor, text, slang, preview=preview)
            if exact is not None:
                return exact
            res = _record_productive_stall(
                processor,
                "Semantic_Provider_Unavailable",
                f"Unable to resolve natural language via Ollama ({model}): {exc}",
            )
            return OpenTurnOutcome(result=res, productive_stall=True, supersedes_prior=False)

        if assessment.confidence < threshold:
            note = (
                assessment.thought
                or f"Confidence {assessment.confidence:.2f} is below threshold {threshold:.2f}; please clarify."
            )
            pass1_stall = ("Low_Confidence_Intent", note, assessment.confidence, assessment.supersedes_prior)
            break

        if not assessment.source:
            if assessment.reply:
                res = Result(
                    ok=True,
                    value=assessment.reply,
                    surface="Natural_Prose",
                    revision=processor.revision,
                )
                return OpenTurnOutcome(
                    result=res,
                    confidence=assessment.confidence,
                    supersedes_prior=assessment.supersedes_prior,
                )
            note = (
                assessment.thought
                or "Could not map the request to an executable Uypocode command; please clarify."
            )
            pass1_stall = ("Unresolved_Natural_Language", note, assessment.confidence, assessment.supersedes_prior)
            break

        ok, err = _validate_candidate_source(processor, assessment.source)
        if ok:
            newly_imported = _newly_imported_modules(processor, assessment.source)
            executed, repairable = _preview_and_commit(
                processor, assessment.source, preview=preview, newly_imported=set(newly_imported),
            )
            if not repairable:
                return OpenTurnOutcome(
                    result=executed,
                    translated_source=assessment.source,
                    confidence=assessment.confidence,
                    supersedes_prior=executed.ok,
                )
            stall_info = executed.stall or {}
            stall_desc = f"{stall_info.get('reason', 'Runtime_Error')}: {stall_info.get('detail', '')}".strip(": ")
            if newly_imported:
                extra_schema = _project_unloaded_schemas(processor, newly_imported)
                if extra_schema:
                    stall_desc += f"\nEXACT PUBLIC SIGNATURES OF NEWLY IMPORTED DICTIONARIES:\n{extra_schema}"
            if runtime_repairs < MAX_RUNTIME_REPAIRS:
                runtime_repairs += 1
                failed_source = assessment.source
                error_kind = "runtime"
                error_detail = stall_desc
                continue
            pass1_stall = (
                "Unresolved_Natural_Language",
                f"Translated code `{assessment.source}` failed preview ({stall_info.get('reason', 'Runtime_Error')}); retrying with workspace context.",
                assessment.confidence,
                assessment.supersedes_prior,
            )
            break

        if err == "Disallowed_Declaration":
            res = _record_productive_stall(
                processor,
                "Disallowed_Declaration",
                "Natural-language translations cannot declare dictionaries inline; place dictionaries under dictionaries/.",
            )
            return OpenTurnOutcome(
                result=res,
                confidence=assessment.confidence,
                productive_stall=True,
                supersedes_prior=assessment.supersedes_prior,
            )

        if syntax_repairs < MAX_REPAIR_ATTEMPTS:
            syntax_repairs += 1
            failed_source = assessment.source
            error_kind = "syntax"
            error_detail = err
            continue
        pass1_stall = (
            "Translation_Syntax_Unresolved",
            f"Model draft failed strict Uypocode verification ({err}); please rephrase.",
            assessment.confidence,
            assessment.supersedes_prior,
        )
        break

    assert pass1_stall is not None
    stall_reason, stall_yield, stall_conf, stall_supersedes = pass1_stall

    # Pass 2 (Backup): Check exact Slang dictionary match first (0 extra LLM tokens).
    exact = _try_slang_exact(processor, text, slang, preview=preview)
    if exact is not None:
        return exact

    # Pass 2 (Refinement): Feed Productive_Stall + live workspace values + Slang backup back to Ollama.
    if stall_reason in ("Low_Confidence_Intent", "Unresolved_Natural_Language"):
        ref_failed: str | None = None
        ref_error: str | None = None
        for _ in range(2):
            try:
                refined = refine_productive_stall(
                    processor,
                    text,
                    model=model,
                    threshold=threshold,
                    stall_reason=stall_reason,
                    stall_yield=stall_yield,
                    slang=slang,
                    prior_fragments=prior_fragments,
                    recent_turns=recent_turns,
                    failed_source=ref_failed,
                    syntax_error=ref_error,
                )
            except (OSError, HTTPException, ValueError, TypeError, KeyError, RecursionError):
                break

            if refined.confidence < threshold or not refined.source:
                if refined.thought:
                    stall_yield = refined.thought
                    stall_conf = refined.confidence
                    stall_supersedes = refined.supersedes_prior
                break

            ok, err = _validate_candidate_source(processor, refined.source)
            if ok:
                newly_imported = _newly_imported_modules(processor, refined.source)
                executed, repairable = _preview_and_commit(
                    processor, refined.source, preview=preview, newly_imported=set(newly_imported),
                )
                if not repairable:
                    learned = None
                    if executed.ok and not preview and slang is not None:
                        try:
                            slang.add(text, refined.source, note=refined.thought)
                            learned = text
                        except ValueError:
                            learned = None
                    note = f"refined: {refined.thought}" if refined.thought else "refined"
                    return OpenTurnOutcome(
                        result=executed,
                        translated_source=refined.source,
                        confidence=refined.confidence,
                        supersedes_prior=executed.ok,
                        resolution_note=note,
                        learned_slang=learned,
                    )
                stall_info = executed.stall or {}
                ref_failed = refined.source
                ref_error = f"{stall_info.get('reason', 'Runtime_Error')}: {stall_info.get('detail', '')}".strip(": ")
                if newly_imported:
                    extra_schema = _project_unloaded_schemas(processor, newly_imported)
                    if extra_schema:
                        ref_error += f"\nEXACT PUBLIC SIGNATURES OF NEWLY IMPORTED DICTIONARIES:\n{extra_schema}"
                continue
            if err == "Disallowed_Declaration":
                break
            ref_failed = refined.source
            ref_error = err

    res = _record_productive_stall(processor, stall_reason, stall_yield)
    return OpenTurnOutcome(
        result=res,
        confidence=stall_conf,
        productive_stall=True,
        supersedes_prior=stall_supersedes,
    )
