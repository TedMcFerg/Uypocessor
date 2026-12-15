"""Kernel-driven general Uypocode processor engine.

Loads its own behavior from a processor home folder (``kernel/``, ``dictionaries/``,
``workspace/``), executes any ``.uypo`` program or ``World_Manifest.json`` bundle,
grounds all LLM adjudication in the live workspace and dictionaries, enforces
Uypocode invariants as ground truth, and revisits open workspace notes.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from typing import Any, Callable, Sequence
import uuid

from .adapters import (
    ApplicationAdapter,
    WORLD_INTERFACE_DICTIONARY_RANK,
    build_world_proposal_expr,
    compact_world_core,
    compact_world_object,
    resolve_adapter_for_session,
)
from .animals_adapter import (
    CompatEvaluator,
    REQUIRED_VIEW_FIELDS,
    _extract_build_candidate,
)
from .app_manifest import (
    AppManifest,
    SUPPORTED_CAPABILITIES,
    find_manifest_in_dir,
    load_app_manifest,
)
from .evaluator import (
    FunctionDef,
    StructureDef,
    UypoInstance,
    UypoModule,
    UypoRecord,
    UypoSketch,
    UypoStall,
    stable_ids,
    to_plain_data,
)
from .llm_provider import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_OLLAMA_MODEL,
    LLMProvider,
    NullProvider,
    create_provider,
    strip_code_fence,
)
from .paths import ENV_DICT_PATHS, resolve_home_dir, split_env_paths
from .uypo_loader import UypoLoader
from .uypo_parser import (
    DictionaryDecl,
    FunctionDecl,
    RelationDecl,
    StructureDecl,
    UypoParser,
)

PROTOCOL_VERSION = "0.2.0"
DEFAULT_MAX_STEPS = 50_000
DEFAULT_CONTEXT_WINDOW = 4096
DEFAULT_MAX_CHUNK_PASSES = 6
CHARS_PER_TOKEN_ESTIMATE = 3.0
DEFAULT_HOME_DIR = Path(__file__).resolve().parents[1]
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def uypo_literal(value: Any) -> str:
    """Safely encode Python data as an inert Uypocode 6.0/6.1 literal."""
    if value is None:
        return "Null"
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise ValueError("Non-finite number in Uypocode literal.")
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(uypo_literal(item) for item in value) + "]"
    if isinstance(value, dict):
        parts = []
        for key, val in value.items():
            if not isinstance(key, str) or not _IDENT_RE.match(key):
                raise ValueError(f"Invalid Uypocode record key: {key!r}")
            parts.append(f"{key} = {uypo_literal(val)}")
        return "(" + ", ".join(parts) + ")"
    raise ValueError(f"Unsupported Uypocode literal type: {type(value).__name__}")


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _estimate_tokens(text: str) -> int:
    return max(1, int(math.ceil(len(text) / CHARS_PER_TOKEN_ESTIMATE)))


def _slice_mapping_chunks(prefix: str, data: dict[str, Any], max_chunk_chars: int = 1200) -> list[tuple[str, dict[str, Any]]]:
    """Split a dict into bounded JSON chunks so large workspaces stay within model context."""
    chunks: list[tuple[str, dict[str, Any]]] = []
    cur: dict[str, Any] = {}
    cur_len = 2
    idx = 1
    for key, val in data.items():
        item_len = len(_compact_json({key: val}))
        if cur and cur_len + item_len > max_chunk_chars:
            chunks.append((f"{prefix}:{idx}", cur))
            idx += 1
            cur = {}
            cur_len = 2
        cur[key] = val
        cur_len += item_len
    if cur:
        chunks.append((f"{prefix}:{idx}", cur))
    return chunks


def _slice_list_chunks(prefix: str, items: Sequence[Any], max_chunk_chars: int = 1200) -> list[tuple[str, list[Any]]]:
    """Split a list into bounded JSON chunks."""
    chunks: list[tuple[str, list[Any]]] = []
    cur: list[Any] = []
    cur_len = 2
    idx = 1
    for item in items:
        item_len = len(_compact_json(item)) + 1
        if cur and cur_len + item_len > max_chunk_chars:
            chunks.append((f"{prefix}:{idx}", cur))
            idx += 1
            cur = []
            cur_len = 2
        cur.append(item)
        cur_len += item_len
    if cur:
        chunks.append((f"{prefix}:{idx}", cur))
    return chunks


@dataclass(frozen=True)
class KernelHome:
    """Configuration and assets discovered from a Uypocessor home folder."""

    root: Path
    kernel_dir: Path
    manifest: dict[str, Any]
    kernel_module_path: Path | None
    dictionary_paths: tuple[Path, ...]
    workspace_dir: Path
    default_workspace: Path
    adjudicate_prompt: str
    narrate_prompt: str
    revisit_notes_prompt: str
    digest_chunk_prompt: str = ""
    kernel_id: str = "general"
    kernel_name: str = "Uypocessor General Kernel"
    catalog_paths: tuple[str, ...] = ("catalog", "../Dictionaries")
    kernels_dir: Path | None = None
    uypos_dir: Path | None = None
    default_provider: str = "ollama"
    default_model: str | None = DEFAULT_OLLAMA_MODEL
    context_window: int = DEFAULT_CONTEXT_WINDOW
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS
    timeout_seconds: int = 300
    temperature: float = 0.2
    confidence_threshold: float = 0.8
    max_batch_proposals: int = 12
    max_steps: int = DEFAULT_MAX_STEPS
    max_chunk_passes: int = DEFAULT_MAX_CHUNK_PASSES
    verify_narration: bool = True
    revisit_open_notes: bool = True
    defer_on_block_default: bool = False
    guardrails: tuple[str, ...] = ()


def _read_prompt(bases: Sequence[Path], rel: str | None, fallback: str) -> str:
    if rel:
        for base in bases:
            candidate = (base / rel).resolve()
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8-sig").strip()
    return fallback


def load_kernel_home(
    home_dir: str | Path | None = None,
    *,
    kernel_name: str | None = None,
) -> KernelHome:
    """Discover and load a Uypocessor home folder (``kernel/``, ``kernels/``, ``dictionaries/``, ``uypos/``, ``workspace/``)."""
    raw = resolve_home_dir(home_dir)
    if not raw.is_dir():
        raise ValueError(f"Kernel home folder does not exist: {raw}")

    # Accept either the home root containing `kernel/` or the `kernel/` directory itself.
    if (raw / "kernel" / "kernel_manifest.json").is_file():
        root = raw
        kernel_dir = raw / "kernel"
        manifest_path = kernel_dir / "kernel_manifest.json"
    elif (raw / "kernel_manifest.json").is_file():
        kernel_dir = raw
        root = raw.parent
        manifest_path = kernel_dir / "kernel_manifest.json"
    else:
        # Fall back to the built-in kernel inside the Uypocessor package while
        # preserving the caller's folder for dictionaries/workspace.
        root = raw
        builtin_kernel = DEFAULT_HOME_DIR / "kernel"
        kernel_dir = builtin_kernel if (builtin_kernel / "kernel_manifest.json").is_file() else raw
        manifest_path = kernel_dir / "kernel_manifest.json"

    base_manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            parsed = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            if isinstance(parsed, dict):
                base_manifest = parsed
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid kernel manifest {manifest_path}: {exc}") from exc

    selected_manifest_path = manifest_path
    selected_kernel_dir = kernel_dir
    manifest: dict[str, Any] = dict(base_manifest)

    if kernel_name is not None and str(kernel_name).strip():
        from .registry import resolve_kernel_manifest
        selected_manifest_path = resolve_kernel_manifest(root, str(kernel_name).strip())
        selected_kernel_dir = selected_manifest_path.parent
        try:
            override = json.loads(selected_manifest_path.read_text(encoding="utf-8-sig"))
            if not isinstance(override, dict):
                raise ValueError(f"Invalid kernel manifest {selected_manifest_path}")
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid kernel manifest {selected_manifest_path}: {exc}") from exc
        # Merge nested sections so custom kernels inherit defaults from base kernel/
        merged = dict(base_manifest)
        for key, val in override.items():
            if isinstance(val, dict) and isinstance(merged.get(key), dict):
                merged[key] = {**merged[key], **val}
            else:
                merged[key] = val
        manifest = merged

    kernel_mod_rel = manifest.get("kernel_module")
    kernel_module_path: Path | None = None
    if isinstance(kernel_mod_rel, str) and kernel_mod_rel.strip():
        for base in (selected_kernel_dir, root, kernel_dir.parent, kernel_dir, DEFAULT_HOME_DIR):
            cand = (base / kernel_mod_rel).resolve()
            if cand.is_file():
                kernel_module_path = cand
                break

    dict_paths: list[Path] = []
    seen_paths: set[Path] = set()
    for env_dir in split_env_paths(ENV_DICT_PATHS):
        cand = env_dir.resolve()
        if cand.is_dir() and cand not in seen_paths:
            dict_paths.append(cand)
            seen_paths.add(cand)
    for rel in manifest.get("dictionary_paths") or ["dictionaries"]:
        cand = (root / rel).resolve()
        if cand.is_dir() and cand not in seen_paths:
            dict_paths.append(cand)
            seen_paths.add(cand)
    builtin_dicts = (DEFAULT_HOME_DIR / "dictionaries").resolve()
    if builtin_dicts.is_dir() and builtin_dicts not in seen_paths:
        dict_paths.append(builtin_dicts)
        seen_paths.add(builtin_dicts)

    workspace_dir = (root / str(manifest.get("workspace_dir") or "workspace")).resolve()
    default_ws_rel = str(manifest.get("default_workspace") or "workspace/default.db")
    default_workspace = (root / default_ws_rel).resolve()
    kernels_dir = (root / str(manifest.get("kernels_dir") or "kernels")).resolve()
    uypos_dir = (root / str(manifest.get("uypos_dir") or "uypos")).resolve()
    raw_catalog_paths = manifest.get("catalog_paths")
    catalog_paths = (
        tuple(str(p) for p in raw_catalog_paths if str(p).strip())
        if isinstance(raw_catalog_paths, list)
        else ("catalog", "../Dictionaries")
    )

    llm_cfg = manifest.get("llm") if isinstance(manifest.get("llm"), dict) else {}
    pipe_cfg = manifest.get("pipeline") if isinstance(manifest.get("pipeline"), dict) else {}
    prompts_cfg = manifest.get("prompts") if isinstance(manifest.get("prompts"), dict) else {}
    prompt_bases = (selected_kernel_dir, kernel_dir, DEFAULT_HOME_DIR / "kernel")

    adjudicate_prompt = _read_prompt(
        prompt_bases,
        prompts_cfg.get("adjudicate"),
        "Map player inputs to Uypocode proposals JSON: {proposals, note_updates, perspective}.",
    )
    narrate_prompt = _read_prompt(
        prompt_bases,
        prompts_cfg.get("narrate"),
        "Narrate ONLY actual committed Uypocode outcomes as JSON: {narration, perspective, feedback}.",
    )
    revisit_prompt = _read_prompt(
        prompt_bases,
        prompts_cfg.get("revisit_notes"),
        "Review OpenNotes against current workspace state and return JSON: {updates}.",
    )
    digest_prompt = _read_prompt(
        prompt_bases,
        prompts_cfg.get("digest_chunk"),
        "Extract ONLY relevant facts or signatures from this workspace chunk as JSON: {relevant, facts}.",
    )

    guardrails_raw = manifest.get("guardrails")
    guardrails = tuple(str(g) for g in guardrails_raw) if isinstance(guardrails_raw, list) else ()

    default_provider = str(llm_cfg.get("provider") or "ollama")
    raw_default_model = llm_cfg.get("model")
    default_model = (
        raw_default_model.strip()
        if isinstance(raw_default_model, str) and raw_default_model.strip()
        else (DEFAULT_OLLAMA_MODEL if default_provider.strip().lower() == "ollama" else None)
    )
    context_window = max(1024, int(llm_cfg.get("context_window") or DEFAULT_CONTEXT_WINDOW))
    max_output_tokens = max(128, int(llm_cfg.get("max_output_tokens") or DEFAULT_MAX_OUTPUT_TOKENS))
    resolved_kernel_id = str(manifest.get("id") or (kernel_name or "general")).strip()
    resolved_kernel_name = str(manifest.get("name") or resolved_kernel_id).strip()

    return KernelHome(
        root=root,
        kernel_dir=selected_kernel_dir,
        manifest=manifest,
        kernel_module_path=kernel_module_path,
        dictionary_paths=tuple(dict_paths),
        workspace_dir=workspace_dir,
        default_workspace=default_workspace,
        adjudicate_prompt=adjudicate_prompt,
        narrate_prompt=narrate_prompt,
        revisit_notes_prompt=revisit_prompt,
        digest_chunk_prompt=digest_prompt,
        kernel_id=resolved_kernel_id,
        kernel_name=resolved_kernel_name,
        catalog_paths=catalog_paths,
        kernels_dir=kernels_dir,
        uypos_dir=uypos_dir,
        default_provider=default_provider,
        default_model=default_model,
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        timeout_seconds=int(llm_cfg.get("timeout_seconds") or 300),
        temperature=float(llm_cfg.get("temperature") if llm_cfg.get("temperature") is not None else 0.2),
        confidence_threshold=float(llm_cfg.get("confidence_threshold") if llm_cfg.get("confidence_threshold") is not None else 0.8),
        max_batch_proposals=int(pipe_cfg.get("max_batch_proposals") or 12),
        max_steps=int(pipe_cfg.get("max_steps") or DEFAULT_MAX_STEPS),
        max_chunk_passes=max(0, int(pipe_cfg.get("max_chunk_passes") if pipe_cfg.get("max_chunk_passes") is not None else DEFAULT_MAX_CHUNK_PASSES)),
        verify_narration=bool(pipe_cfg.get("verify_narration_against_committed_state", True)),
        revisit_open_notes=bool(pipe_cfg.get("revisit_open_notes_after_turn", True)),
        defer_on_block_default=bool(pipe_cfg.get("defer_on_block_default", False)),
        guardrails=guardrails,
    )


@dataclass(frozen=True)
class ProgramBundle:
    """Resolved target program (app/world manifest, folder bundle, or standalone .uypo script)."""

    kind: str  # "manifest", "folder", "script", "blank"
    source_path: Path | None
    files: tuple[Path, ...]
    extra_dict_paths: tuple[Path, ...] = ()
    entry_function: str | None = None
    manifest: dict[str, Any] | None = None
    app_manifest: AppManifest | None = None


def _resolve_manifest_file(manifest_path: Path, *, override_entry: Path | None = None) -> ProgramBundle:
    app_manifest = load_app_manifest(manifest_path, override_entry=override_entry)
    return ProgramBundle(
        kind="manifest",
        source_path=override_entry.resolve() if override_entry else app_manifest.manifest_path,
        files=app_manifest.ordered_files(),
        extra_dict_paths=app_manifest.extra_dict_paths(),
        entry_function=app_manifest.entry.init_function,
        manifest=app_manifest.raw,
        app_manifest=app_manifest,
    )


def _discover_folder_dictionaries(dict_dir: Path, parser: UypoParser) -> list[Path]:
    """Order ``dictionaries/*.uypo`` in dependency order when no manifest exists."""
    uypo_files = sorted(dict_dir.rglob("*.uypo"))
    if not uypo_files:
        return []
    loader = UypoLoader(search_paths=[dict_dir], parser=parser)
    loader.scan()

    # Use topological order for valid indexed modules, preserving canonical order for flat v6.0 files.
    ordered: list[Path] = []
    seen: set[Path] = set()
    if loader.index:
        descs = sorted(
            loader.index.values(),
            key=lambda d: (WORLD_INTERFACE_DICTIONARY_RANK.get(d.name, 100), d.name),
        )
        from .uypo_loader import DependencyRef
        refs = [DependencyRef(d.name, d.version) for d in descs]
        topo, err = loader.resolve_load_order(refs)
        if err is None and topo is not None:
            for d in topo:
                p = d.path.resolve()
                if p not in seen:
                    ordered.append(p)
                    seen.add(p)
    for path in uypo_files:
        resolved = path.resolve()
        if resolved not in seen:
            ordered.append(resolved)
            seen.add(resolved)
    return ordered


def resolve_program_target(target: str | Path | None, *, parser: UypoParser | None = None) -> ProgramBundle:
    """Resolve an ``app_manifest.json``, ``World_Manifest.json``, folder bundle, or ANY standalone ``.uypo`` file."""
    if target is None:
        return ProgramBundle(kind="blank", source_path=None, files=())

    path = Path(target).resolve()
    if path.is_dir():
        manifest = find_manifest_in_dir(path)
        if manifest is not None:
            return _resolve_manifest_file(manifest)
        # Folder without manifest: load dictionaries/ in dependency order + entry world/start file.
        p = parser or UypoParser()
        dict_dir = path / "dictionaries"
        files: list[Path] = []
        extra_dicts: tuple[Path, ...] = ()
        if dict_dir.is_dir():
            files.extend(_discover_folder_dictionaries(dict_dir, p))
            extra_dicts = (dict_dir,)
        entry: Path | None = None
        if (path / "start.uypo").is_file():
            entry = path / "start.uypo"
        else:
            worlds_dir = path / "worlds"
            candidates = sorted(worlds_dir.glob("*.uypo")) if worlds_dir.is_dir() else sorted(path.glob("*.uypo"))
            if len(candidates) == 1:
                entry = candidates[0]
            elif len(candidates) > 1:
                names = ", ".join(c.name for c in candidates)
                raise ValueError(
                    f"Folder {path} has no manifest and multiple .uypo files ({names}). "
                    "Pass a specific .uypo file path or add an app_manifest.json."
                )
        if entry is not None:
            files.append(entry.resolve())
        return ProgramBundle(
            kind="folder",
            source_path=path,
            files=tuple(files),
            extra_dict_paths=extra_dicts,
            entry_function="Initialize" if any(f.stem == "World_Interface" for f in files) else None,
        )

    if not path.is_file():
        raise ValueError(f"Program target does not exist: {path}")

    if path.suffix.lower() == ".json":
        return _resolve_manifest_file(path)

    if path.suffix.lower() != ".uypo":
        raise ValueError(f"Unsupported program file {path.name!r}. Expected a .uypo file, .json manifest, or folder.")

    # Standalone .uypo inside a manifest bundle (app_manifest.json or World_Manifest.json)
    for parent in (path.parent, path.parent.parent):
        manifest = find_manifest_in_dir(parent)
        if manifest is not None:
            # Only bind to the manifest if this file isn't itself one of the manifest's preloaded dependencies.
            try:
                loaded_m = load_app_manifest(manifest)
                deps = set(loaded_m.dictionaries.preload)
                if path not in deps:
                    return _resolve_manifest_file(manifest, override_entry=path)
            except (OSError, json.JSONDecodeError, ValueError):
                pass

    # Pure standalone .uypo script (game or non-game)
    extra_dicts_list: list[Path] = []
    for candidate_dir in (path.parent / "dictionaries", path.parent.parent / "dictionaries"):
        if candidate_dir.is_dir():
            extra_dicts_list.append(candidate_dir.resolve())
            break
    return ProgramBundle(
        kind="script",
        source_path=path,
        files=(path,),
        extra_dict_paths=tuple(extra_dicts_list),
        entry_function=None,
    )


def _check_existing_workspace(path: Path) -> bool:
    """Return True if ``path`` is an existing initialized Uypocessor workspace, False if fresh."""
    if not path.exists():
        return False
    if path.stat().st_size == 0:
        return False
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            tables = {
                row[0]
                for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            if "uypo_manifest_journal" in tables:
                count = db.execute("SELECT COUNT(*) FROM uypo_manifest_journal").fetchone()[0]
                return count > 0
            if "registry_modules" in tables:
                raise ValueError(
                    "Workspace was created by the legacy v6 processor. Resume it with its original processor or use a new save file."
                )
            raise ValueError(f"File {path} is not a recognized Uypocessor SQLite workspace.")
    except sqlite3.Error as exc:
        raise ValueError(f"Cannot read workspace {path}: {exc}") from exc


def _extract_dict_name(parser: UypoParser, source: str) -> str | None:
    parsed = parser.parse(source, mode="Strict")
    if not parsed.ok or parsed.program is None:
        return None
    for stmt in parsed.program.statements:
        if isinstance(stmt, DictionaryDecl):
            return stmt.name
    return None


class KernelSession:
    """General kernel-driven Uypocode session supporting any ``.uypo`` program and LLM provider."""

    supports_turn = True

    def __init__(
        self,
        workspace_path: str | Path,
        *,
        home: KernelHome | None = None,
        provider: LLMProvider | None = None,
        threshold: float | None = None,
        extra_dict_paths: Sequence[Path] = (),
        max_steps: int | None = None,
        adapter_name: str | None = None,
    ):
        self.home = home or load_kernel_home()
        self.provider: LLMProvider = provider if provider is not None else NullProvider()
        self.threshold = float(self.home.confidence_threshold if threshold is None else threshold)
        if not 0.0 <= self.threshold <= 1.0:
            raise ValueError("threshold must be between 0.0 and 1.0")
        self.max_steps = int(max_steps or self.home.max_steps)
        if self.max_steps < 1:
            raise ValueError("max_steps must be positive")

        self.db_path = str(workspace_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.parser = UypoParser()
        self._session_ns = uuid.uuid4()
        self.revision = 0
        self._turn_counter = 0
        self._recent_history: list[dict[str, str]] = []
        self._llm_offline_fallback = False
        self.app_manifest: AppManifest | None = None
        self._adapter_name: str | None = adapter_name

        search_paths: list[Path] = []
        seen: set[Path] = set()
        for p in (*self.home.dictionary_paths, self.home.kernel_dir, *extra_dict_paths):
            rp = Path(p).resolve()
            if rp.is_dir() and rp not in seen:
                search_paths.append(rp)
                seen.add(rp)
        self._search_paths: list[Path] = search_paths
        self._extra_dict_paths: list[Path] = [Path(p).resolve() for p in extra_dict_paths if Path(p).is_dir()]

        self.db = sqlite3.connect(self.db_path, timeout=30, check_same_thread=False)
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
            self._restore_saved_dict_paths()
            self._restore_saved_manifest()
            self._reset()
            self._sync()
        except Exception:
            self.db.close()
            raise

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> KernelSession:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    @property
    def workspace(self):
        return self.evaluator.workspace

    @property
    def adapter(self) -> ApplicationAdapter:
        return resolve_adapter_for_session(self, self._adapter_name)

    def _restore_saved_manifest(self) -> None:
        row = self.db.execute(
            "SELECT value FROM uypo_manifest_meta WHERE key = 'manifest_path'"
        ).fetchone()
        if row is None or not row["value"]:
            return
        try:
            mp = Path(row["value"])
            if mp.is_file():
                self.app_manifest = load_app_manifest(mp)
        except (OSError, ValueError):
            pass

    def _restore_saved_dict_paths(self) -> None:
        row = self.db.execute(
            "SELECT value FROM uypo_manifest_meta WHERE key = 'extra_dict_paths'"
        ).fetchone()
        if row is None:
            return
        try:
            saved = json.loads(row["value"])
        except json.JSONDecodeError:
            return
        if isinstance(saved, list):
            seen = set(self._search_paths)
            for item in saved:
                p = Path(item).resolve()
                if p.is_dir() and p not in seen:
                    self._search_paths.append(p)
                    seen.add(p)

    def _add_dict_paths(self, paths: Sequence[Path]) -> None:
        seen = set(self._search_paths)
        changed = False
        for item in paths:
            p = Path(item).resolve()
            if p.is_dir() and p not in seen:
                self._search_paths.append(p)
                seen.add(p)
                changed = True
        if changed:
            self.loader.search_paths = list(self._search_paths)
            self.loader.scan()
            with self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO uypo_manifest_meta(key, value) VALUES (?, ?)",
                    ("extra_dict_paths", json.dumps([str(p) for p in self._search_paths])),
                )

    def _build_evaluator(self) -> tuple[CompatEvaluator, UypoLoader]:
        evaluator = CompatEvaluator(parser=self.parser, max_steps=self.max_steps)
        loader = UypoLoader(search_paths=self._search_paths, evaluator=evaluator, parser=self.parser)
        loader.scan()
        return evaluator, loader

    def _reset(self) -> None:
        self.evaluator, self.loader = self._build_evaluator()
        self.revision = 0

    def _eval_program_raw(self, evaluator: CompatEvaluator, source: str, seed: str, budget: int) -> Any:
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
        clone, _ = self._build_evaluator()
        rows = self.db.execute(
            "SELECT seed, source, budget FROM uypo_manifest_journal WHERE seq <= ? ORDER BY seq",
            (self.revision,),
        ).fetchall()
        for row in rows:
            self._eval_program_raw(clone, row["source"], row["seed"], row["budget"])
        clone.workspace.host.granted_capabilities.clear()
        return clone

    def _read_call(self, source: str) -> Any:
        self._sync()
        seed = uuid.uuid5(self._session_ns, f"read:{self.revision}:{source}").hex
        val = self._eval_program_raw(self.evaluator, source, seed, self.max_steps)
        return to_plain_data(val)

    def _commit_call(self, source: str, *, kind: str = "turn") -> Any:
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

    def _commit_batch_sources(self, entries: Sequence[tuple[str, str]], *, meta: dict[str, str] | None = None) -> None:
        """Load multiple Uypocode sources atomically in a single SQLite transaction."""
        dirty = True
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self._sync()
                seq = self.revision
                for kind, source in entries:
                    seed = uuid.uuid5(self._session_ns, f"{seq}:{kind}:{source}").hex
                    self._eval_program_raw(self.evaluator, source, seed, self.max_steps)
                    cursor = self.db.execute(
                        "INSERT INTO uypo_manifest_journal(seed, source, kind, budget) VALUES (?, ?, ?, ?)",
                        (seed, source, kind, self.max_steps),
                    )
                    seq = cursor.lastrowid
                if meta:
                    for k, v in meta.items():
                        self.db.execute(
                            "INSERT OR REPLACE INTO uypo_manifest_meta(key, value) VALUES (?, ?)",
                            (k, v),
                        )
            self.revision = seq
            dirty = False
        finally:
            if dirty:
                self._reset()
                self._sync()

    # ------------------------------------------------------------------
    # Bootstrapping & Dynamic .uypo Loading
    # ------------------------------------------------------------------

    def _verify_manifest_imports(self, manifest: AppManifest | None) -> None:
        if manifest is None or not manifest.dictionaries.imports:
            return
        for pin in manifest.dictionaries.imports:
            mod_name, sep, mod_ver = pin.partition("@")
            if sep:
                if (mod_name, mod_ver) not in self.loader.index:
                    raise ValueError(
                        f"Manifest requires dictionary '{pin}', which was not found in dictionary search paths."
                    )
            else:
                if mod_name not in self.loader.by_name:
                    raise ValueError(
                        f"Manifest requires dictionary '{mod_name}', which was not found in dictionary search paths."
                    )

    def bootstrap_fresh(self, target: str | Path | None = None) -> dict[str, Any]:
        """Initialize a fresh workspace with the kernel runtime + optional target program atomically."""
        bundle = resolve_program_target(target, parser=self.parser)
        self.app_manifest = bundle.app_manifest
        if bundle.extra_dict_paths:
            self._add_dict_paths(bundle.extra_dict_paths)
        self._verify_manifest_imports(bundle.app_manifest)

        entries: list[tuple[str, str]] = []
        loaded_dict_names: set[str] = set()

        # 1. Load processor kernel runtime module first (scoped Dictionary, does not pollute globals)
        if self.home.kernel_module_path is not None and self.home.kernel_module_path.is_file():
            k_src = self.home.kernel_module_path.read_text(encoding="utf-8-sig")
            k_name = _extract_dict_name(self.parser, k_src)
            entries.append(("kernel", k_src))
            entries.append(("kernel", "_KernelLedger := Kernel_Runtime.New_Ledger()"))
            if k_name:
                loaded_dict_names.add(k_name)

        # 2. Load target bundle files in order, deduplicating dictionaries by module name
        for path in bundle.files:
            src = path.read_text(encoding="utf-8-sig")
            dname = _extract_dict_name(self.parser, src)
            if dname and dname in loaded_dict_names:
                continue
            if dname:
                loaded_dict_names.add(dname)
            entries.append(("boot", src))

        meta = {
            "kernel_version": str(self.home.manifest.get("kernel_version") or PROTOCOL_VERSION),
            "home_dir": str(self.home.root),
            "program_kind": bundle.kind,
            "program_path": str(bundle.source_path) if bundle.source_path else "",
            "manifest_path": str(bundle.app_manifest.manifest_path) if bundle.app_manifest else "",
            "loaded_files": json.dumps([str(p) for p in bundle.files]),
        }
        if entries:
            self._commit_batch_sources(entries, meta=meta)
        else:
            with self.db:
                for k, v in meta.items():
                    self.db.execute(
                        "INSERT OR REPLACE INTO uypo_manifest_meta(key, value) VALUES (?, ?)",
                        (k, v),
                    )
        return self.initialize()

    def load_program(self, target: str | Path) -> dict[str, Any]:
        """Load any ``.uypo`` file, manifest, or folder into the active workspace atomically."""
        bundle = resolve_program_target(target, parser=self.parser)
        if bundle.app_manifest is not None:
            self.app_manifest = bundle.app_manifest
        if bundle.extra_dict_paths:
            self._add_dict_paths(bundle.extra_dict_paths)
        self._verify_manifest_imports(bundle.app_manifest)
        self._sync()
        already_loaded = set(self.workspace.modules.keys())
        entries: list[tuple[str, str]] = []
        for path in bundle.files:
            src = path.read_text(encoding="utf-8-sig")
            dname = _extract_dict_name(self.parser, src)
            if dname and dname in already_loaded:
                continue
            if dname:
                already_loaded.add(dname)
            entries.append(("load", src))
        meta = {
            "program_kind": bundle.kind,
            "program_path": str(bundle.source_path) if bundle.source_path else "",
            "manifest_path": str(bundle.app_manifest.manifest_path) if bundle.app_manifest else "",
        }
        if entries:
            self._commit_batch_sources(entries, meta=meta)
        return self.initialize()

    def initialize(self) -> dict[str, Any]:
        """Run the active adapter's initialization hook and return the initial view."""
        return self.adapter.initialize(self)

    def query(self, source: str) -> dict[str, Any]:
        """Fast read-only expression query against live workspace state (no journal write or full replay clone)."""
        try:
            plain = self._read_call(source)
            return {
                "ok": True,
                "value": plain,
                "revision": self.revision,
            }
        except ValueError as exc:
            return {
                "ok": False,
                "stall": {"reason": "Query_Error", "source": "KernelSession", "detail": str(exc)},
                "revision": self.revision,
            }

    def eval_source(
        self,
        source: str,
        *,
        preview: bool = False,
        guided: bool = False,
    ) -> dict[str, Any]:
        """Evaluate Uypocode source atomically (or read-only when ``preview=True``)."""
        self._sync()
        parsed = self.parser.parse(source, mode="Guided" if guided else "Strict")
        if not parsed.ok or parsed.program is None:
            stall = parsed.stall.to_uypo_dict() if parsed.stall else {"reason": "Syntax_Error", "detail": "Parse error"}
            return {"ok": False, "stall": stall, "surface": parsed.surface, "revision": self.revision}
        if not parsed.program.statements:
            return {
                "ok": False,
                "stall": {"reason": "Empty_Program", "source": "KernelSession", "detail": "Empty program."},
                "surface": parsed.surface,
                "revision": self.revision,
            }
        try:
            if preview:
                clone = self._clone_evaluator()
                seed = uuid.uuid5(self._session_ns, f"eval-preview:{self.revision}:{parsed.compiled_source}").hex
                val = self._eval_program_raw(clone, parsed.compiled_source, seed, self.max_steps)
                plain = to_plain_data(val)
                return {
                    "ok": True,
                    "value": plain,
                    "emitted": [],
                    "surface": parsed.surface,
                    "revision": self.revision,
                }
            plain = self._commit_call(parsed.compiled_source, kind="eval")
            return {
                "ok": True,
                "value": plain,
                "emitted": [],
                "surface": parsed.surface,
                "revision": self.revision,
            }
        except ValueError as exc:
            return {
                "ok": False,
                "stall": {"reason": "Evaluation_Error", "source": "KernelSession", "detail": str(exc)},
                "surface": parsed.surface,
                "revision": self.revision,
            }

    def can_undo(self) -> bool:
        row = self.db.execute(
            "SELECT kind FROM uypo_manifest_journal ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        return row is not None and row["kind"] not in ("kernel", "boot", "init")

    def undo(self) -> dict[str, Any]:
        """Roll back the most recent non-boot/non-kernel journal entry and replay."""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT seq, kind, source FROM uypo_manifest_journal ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            if row is None or row["kind"] in ("kernel", "boot", "init"):
                return {"ok": False, "error": "Nothing to undo.", "revision": self.revision}
            self.db.execute("DELETE FROM uypo_manifest_journal WHERE seq = ?", (row["seq"],))
        self._reset()
        self._sync()
        return {
            "ok": True,
            "undone_revision": row["seq"],
            "kind": row["kind"],
            "revision": self.revision,
            "view": self.view(),
        }

    # ------------------------------------------------------------------
    # Capability Detection & Vocabulary Introspection
    # ------------------------------------------------------------------

    def has_binding(self, name: str) -> bool:
        return name in self.workspace.root_env.bindings

    @property
    def has_world_interface(self) -> bool:
        return self.has_binding("World") and self.has_binding("Evaluate") and self.has_binding("Apply")

    @property
    def has_apply_batch(self) -> bool:
        return self.has_binding("ApplyBatch") and self.has_binding("EvaluateBatch")

    @property
    def has_world_ledger(self) -> bool:
        return self.has_binding("Ledger")

    @property
    def has_semantic_interface(self) -> bool:
        return self.has_binding("ReviewSemantic") and self.has_binding("PreviewSemantic")

    @property
    def has_construction(self) -> bool:
        return self.has_binding("CheckBuild") and self.has_binding("Build")

    def _active_ledger_name(self) -> str | None:
        if self.has_binding("Ledger"):
            return "Ledger"
        if self.has_binding("_KernelLedger"):
            return "_KernelLedger"
        return None

    def vocabulary_snapshot(self) -> dict[str, Any]:
        """Dynamically inspect all words defined by the loaded workspace and dictionaries."""
        self._sync()
        modules: list[dict[str, Any]] = []
        for mod_name, mod in sorted(self.workspace.modules.items()):
            if mod_name == "Kernel_Runtime":
                continue
            modules.append({
                "name": mod_name,
                "version": mod.version,
                "exports": list(mod.exports),
                "structures": sorted(mod.structures.keys()),
                "functions": sorted(mod.functions.keys()),
            })

        structures: dict[str, dict[str, Any]] = {}
        for sname, sdef in sorted(self.workspace.structures.items()):
            if sdef.module_name == "Kernel_Runtime":
                continue
            rels = []
            for rname, rdef in sorted(self.workspace.relations.get(sdef.qualified_name, {}).items()):
                params = ", ".join(p.name for p in rdef.decl.params)
                rels.append(f"{rname}({params}) : {','.join(rdef.effects) or 'Read'}")
            structures[sname] = {
                "parent": sdef.parent_name,
                "fields": sorted(sdef.fields.keys()),
                "relations": rels,
            }

        functions: list[str] = []
        bindings: dict[str, str] = {}
        for bname, val in sorted(self.workspace.root_env.bindings.items()):
            if bname.startswith("_Kernel") or bname == "Kernel_Runtime":
                continue
            if isinstance(val, FunctionDef):
                params = ", ".join(p.name for p in val.decl.params)
                eff = ",".join(val.effects) or "Read"
                functions.append(f"{bname}({params}) : {eff}")
            elif isinstance(val, StructureDef):
                continue
            elif isinstance(val, UypoModule):
                bindings[bname] = f"Module({val.name}@{val.version})"
            elif isinstance(val, UypoInstance):
                bindings[bname] = f"Instance({val.struct_def.name})"
            elif isinstance(val, UypoSketch):
                bindings[bname] = "Sketch"
            elif isinstance(val, UypoRecord):
                bindings[bname] = f"Record({', '.join(list(val.fields.keys())[:8])})"
            else:
                bindings[bname] = type(val).__name__

        available_dicts = [
            {"name": d.name, "version": d.version, "exports": list(d.exports)}
            for _, d in sorted(self.loader.index.items())
            if d.name not in self.workspace.modules and d.name != "Kernel_Runtime"
        ]
        return {
            "modules": modules,
            "structures": structures,
            "functions": functions,
            "bindings": bindings,
            "available_dictionaries": available_dicts,
        }

    # ------------------------------------------------------------------
    # Standard Read-Only Queries: view / context / notes / preview
    # ------------------------------------------------------------------

    def view(self) -> dict[str, Any]:
        """Return a structured read-only view via the active application adapter."""
        return self.adapter.view(self)

    def notes(self, limit: int = 12) -> dict[str, Any]:
        """Return the active workspace notes snapshot (Open, Facts, Recent, Total)."""
        self._sync()
        ledger = self._active_ledger_name()
        if ledger is not None:
            try:
                snap = self._read_call(f"{ledger}.SummarySnapshot({int(limit)})")
                if isinstance(snap, dict):
                    return snap
            except ValueError:
                pass
        return {"Open": [], "Facts": [], "Recent": [], "Total": 0}

    def open_notes(self) -> list[dict[str, Any]]:
        snap = self.notes(limit=12)
        items = snap.get("Open")
        return items if isinstance(items, list) else []

    def context(self) -> dict[str, Any]:
        """Return rich read-only context via the active application adapter."""
        return self.adapter.context(self)

    def preview(self, text: str) -> dict[str, Any]:
        """Read-only preview of a command or expression via the active application adapter."""
        return self.adapter.preview(self, text)

    def play(self, text: str) -> str:
        """Execute a single fixed command or direct expression."""
        envelope = self.turn([text])
        return envelope.get("narration") or envelope.get("feedback") or ""

    # ------------------------------------------------------------------
    # Note & Extension Execution Helpers
    # ------------------------------------------------------------------

    def _current_day(self) -> int:
        try:
            v = self.view()
            day = (v.get("State") or {}).get("Day", 0)
            return int(day) if isinstance(day, (int, float)) and day >= 0 else 0
        except Exception:
            return 0

    def _add_note(
        self,
        summary: str,
        *,
        kind: str = "open_thread",
        subject: str | None = None,
        status: str = "open",
        feedback: str = "",
    ) -> str:
        clean_summary = summary.strip() or "Workspace note"
        clean_kind = kind.strip().lower() if isinstance(kind, str) else "open_thread"
        if clean_kind not in ("outcome", "open_thread", "observation", "world_fact", "stall"):
            clean_kind = "open_thread"
        clean_status = status.strip().lower() if isinstance(status, str) else "open"
        if clean_status not in ("open", "revisited", "noted", "resolved", "superseded"):
            clean_status = "open"
        if self.has_world_interface and self.has_binding("NoteAction"):
            expr = (
                f"Apply(NoteAction({uypo_literal(clean_summary)}, Kind = {uypo_literal(clean_kind)}, "
                f"Subject = {uypo_literal(subject)}, Status = {uypo_literal(clean_status)}, "
                f"Feedback = {uypo_literal(feedback)}))"
            )
            return str(self._commit_call(expr, kind="note"))
        ledger = self._active_ledger_name()
        if ledger is not None:
            day = self._current_day()
            expr = (
                f"{ledger}.AddNote({uypo_literal(clean_kind)}, {uypo_literal(clean_summary)}, "
                f"Subject = {uypo_literal(subject)}, Day = {day}, "
                f"Status = {uypo_literal(clean_status)}, Feedback = {uypo_literal(feedback)})"
            )
            entry = self._commit_call(expr, kind="note")
            if isinstance(entry, dict):
                return str(entry.get("Feedback") or entry.get("Summary") or clean_summary)
        return feedback or clean_summary

    def _revisit_note(
        self,
        note_id: str,
        *,
        summary: str = "",
        resolved: bool = False,
        feedback: str = "",
    ) -> dict[str, Any] | None:
        clean_id = str(note_id).strip()
        if not clean_id:
            return None
        if self.has_binding("RevisitStall"):
            expr = (
                f"RevisitStall({uypo_literal(clean_id)}, Summary = {uypo_literal(summary)}, "
                f"Resolved = {uypo_literal(bool(resolved))}, Feedback = {uypo_literal(feedback)})"
            )
            res = self._commit_call(expr, kind="revisit")
            return res if isinstance(res, dict) else None
        ledger = self._active_ledger_name()
        if ledger is not None:
            if resolved:
                expr = (
                    f"{ledger}.ResolveNote({uypo_literal(clean_id)}, "
                    f"Resolution = {uypo_literal(summary)}, Feedback = {uypo_literal(feedback)})"
                )
            else:
                expr = (
                    f"{ledger}.RevisitNote({uypo_literal(clean_id)}, "
                    f"Summary = {uypo_literal(summary)}, Feedback = {uypo_literal(feedback)})"
                )
            res = self._commit_call(expr, kind="revisit")
            return res if isinstance(res, dict) else None
        return None

    def _clean_effect_value(self, value: Any, *, depth: int = 0) -> Any:
        if value is None or depth > 4:
            return None
        if isinstance(value, bool) or isinstance(value, (int, float)):
            return value
        if isinstance(value, str):
            trimmed = value.strip()
            return trimmed if trimmed else None
        if isinstance(value, dict):
            sub: dict[str, Any] = {}
            for sk, sv in value.items():
                if not isinstance(sk, str) or not _IDENT_RE.match(sk):
                    continue
                cleaned_sv = self._clean_effect_value(sv, depth=depth + 1)
                if cleaned_sv is not None:
                    sub[sk] = cleaned_sv
            return sub if sub else None
        if isinstance(value, list):
            items = []
            for elem in value:
                cleaned_el = self._clean_effect_value(elem, depth=depth + 1)
                if cleaned_el is not None:
                    items.append(cleaned_el)
            return items if items else None
        return None

    def _sanitize_effects(self, raw_effects: Any) -> dict[str, Any]:
        """Recursively keep only valid Uypocode-identifiable effect keys and values."""
        if not isinstance(raw_effects, dict):
            return {}
        clean: dict[str, Any] = {}
        for k, v in raw_effects.items():
            if not isinstance(k, str) or not _IDENT_RE.match(k) or v is None:
                continue
            cleaned_v = self._clean_effect_value(v, depth=1)
            if cleaned_v is not None:
                clean[k] = cleaned_v
        return clean

    def _build_world_proposal_expr(self, prop: dict[str, Any]) -> tuple[str, str]:
        """Translate one structured LLM proposal dict via the extracted World_Interface adapter."""
        return build_world_proposal_expr(
            prop,
            defer_on_block_default=self.home.defer_on_block_default,
            sanitize_effects=self._sanitize_effects,
        )

    def _execute_extend(self, prop: dict[str, Any], raw_input: str) -> dict[str, Any]:
        """Validate a generated Uypocode extension in isolation before touching the active workspace."""
        raw_conf = prop.get("confidence", 0.0)
        confidence = float(raw_conf) if isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool) else 0.0
        confidence = max(0.0, min(1.0, confidence))
        interpretation = str(prop.get("interpretation") or prop.get("summary") or raw_input).strip()
        question = str(prop.get("question") or "").strip()
        assumptions = prop.get("assumptions") if isinstance(prop.get("assumptions"), list) else []
        assumptions = [str(a).strip() for a in assumptions if isinstance(a, str) and a.strip()]
        source = strip_code_fence(str(prop.get("source") or prop.get("action_uypo") or ""))

        # Gate via Kernel_Runtime / Semantic_Interface before evaluating ANY generated code.
        if confidence < self.threshold or not source or question or assumptions:
            clarify_q = question or (
                f"Can you clarify before extending the workspace? ({assumptions[0]})"
                if assumptions
                else f"Needs clarification before building/extending: {interpretation}"
            )
            saved = self._add_note(
                f"Pending extension ({interpretation}): {clarify_q}",
                kind="stall",
                subject=str(prop.get("target") or "extension"),
                status="open",
                feedback=clarify_q,
            )
            return {
                "choice": "extend",
                "summary": interpretation,
                "status": "deferred",
                "detail": clarify_q,
                "result": saved,
            }

        # World_Interface construction path: strict isolated relation validation + PreviewSemantic
        if self.has_world_interface and self.has_construction:
            try:
                rel_decl, rel_source, inv_source = _extract_build_candidate(self.parser, source)
                target_name = ".".join(rel_decl.target_path[:-1])
                rel_name = rel_decl.target_path[-1]
                clone = self._clone_evaluator()
                sdef = clone.workspace.resolve_structure(target_name)
                if not isinstance(sdef, StructureDef):
                    raise ValueError(f"Unknown target structure '{target_name}' for generated relation.")
                if clone.workspace.resolve_relation(sdef, rel_name) is not None:
                    raise ValueError(f"Relation '{target_name}.{rel_name}' already exists.")
                seed_a = uuid.uuid5(self._session_ns, f"ext-rel:{self.revision}:{rel_source}").hex
                seed_b = uuid.uuid5(self._session_ns, f"ext-inv:{self.revision}:{inv_source}").hex
                self._eval_program_raw(clone, rel_source, seed_a, self.max_steps)
                checked = self._eval_program_raw(clone, inv_source, seed_b, self.max_steps)
                plan = to_plain_data(checked)
                if not isinstance(plan, dict):
                    raise ValueError("Generated relation invocation did not return a plan Record.")

                if self.has_semantic_interface:
                    req_id = f"ext-{uuid.uuid4().hex[:8]}"
                    req_expr = f"SemanticRequest({uypo_literal(req_id)}, \"player\", {uypo_literal(raw_input)})"
                    plan_lit = uypo_literal(plan)
                    draft_expr = (
                        f"SemanticProposal({req_expr}, {uypo_literal(interpretation)}, {plan_lit}, {confidence!r}, "
                        f"Relations = {uypo_literal([rel_source])}, Invocation = {uypo_literal(inv_source)})"
                    )
                    preview = self._read_call(f"PreviewSemantic({draft_expr}, {self.threshold!r}, {plan_lit})")
                    status = preview.get("Status")
                    if status == "Blocked":
                        reqs = (preview.get("Decision") or {}).get("Requirements") or {}
                        failed = [k for k, v in reqs.items() if v is False]
                        return {
                            "choice": "extend",
                            "summary": interpretation,
                            "status": "blocked",
                            "detail": "World checks failed: " + (", ".join(failed) or "requirements not met"),
                            "decision": preview.get("Decision"),
                        }
                    if status != "Ready":
                        return {
                            "choice": "extend",
                            "summary": interpretation,
                            "status": "deferred",
                            "detail": str(preview.get("Question") or status),
                        }

                # Atomic commit of relation registration + Apply(invocation)
                commit_source = f"{rel_source}\nApply({inv_source})"
                result_text = self._commit_call(commit_source, kind="extend")
                return {
                    "choice": "extend",
                    "summary": str(result_text),
                    "status": "applied",
                    "relation": rel_source,
                    "plan": plan,
                }
            except ValueError as exc:
                return {
                    "choice": "extend",
                    "summary": interpretation,
                    "status": "blocked",
                    "detail": str(exc),
                }

        # General non-world .uypo program extension: isolate in cloned evaluator first
        try:
            parsed = self.parser.parse(source, mode="Strict")
            if not parsed.ok or parsed.program is None or not parsed.program.statements:
                raise ValueError(parsed.stall.detail if parsed.stall else "Invalid Uypocode extension.")
            if any(isinstance(s, DictionaryDecl) for s in parsed.program.statements):
                raise ValueError("Inline Dictionary declarations are not allowed in runtime extensions.")
            clone = self._clone_evaluator()
            seed = uuid.uuid5(self._session_ns, f"ext-gen:{self.revision}:{source}").hex
            self._eval_program_raw(clone, source, seed, self.max_steps)
            result = self._commit_call(source, kind="extend")
            return {
                "choice": "extend",
                "summary": interpretation,
                "status": "applied",
                "result": result,
            }
        except ValueError as exc:
            return {
                "choice": "extend",
                "summary": interpretation,
                "status": "blocked",
                "detail": str(exc),
            }

    def _execute_generic_eval(self, prop: dict[str, Any]) -> dict[str, Any]:
        """Execute a validated Uypocode expression ONLY in non-world generic .uypo programs."""
        summary = str(prop.get("summary") or "Execute Uypocode").strip()
        if self.has_world_interface:
            return {
                "choice": "eval",
                "summary": summary,
                "status": "blocked",
                "detail": "Raw eval is forbidden inside World_Interface worlds; use play, improvise, note, or extend.",
            }
        source = strip_code_fence(str(prop.get("source") or ""))
        if not source:
            return {"choice": "eval", "summary": summary, "status": "blocked", "detail": "Empty Uypocode source."}
        try:
            parsed = self.parser.parse(source, mode="Strict")
            if not parsed.ok or parsed.program is None:
                raise ValueError(parsed.stall.detail if parsed.stall else "Parse error.")
            if any(isinstance(s, DictionaryDecl) for s in parsed.program.statements):
                raise ValueError("Inline Dictionary declarations are not allowed.")
            clone = self._clone_evaluator()
            seed = uuid.uuid5(self._session_ns, f"eval-prev:{self.revision}:{source}").hex
            self._eval_program_raw(clone, source, seed, self.max_steps)
            val = self._commit_call(source, kind="turn")
            return {"choice": "eval", "summary": summary, "status": "applied", "result": val}
        except ValueError as exc:
            return {"choice": "eval", "summary": summary, "status": "blocked", "detail": str(exc)}

    def _execute_world_batch(self, batch_items: list[tuple[str, str, dict[str, Any]]]) -> list[dict[str, Any]]:
        """Execute ordered play/improvise/note proposals via ApplyBatch (or Apply fallback)."""
        if not batch_items:
            return []
        if self.has_apply_batch:
            expr_list = "[" + ", ".join(expr for _, expr, _ in batch_items) + "]"
            raw_outcomes = self._commit_call(f"ApplyBatch({expr_list})", kind="turn")
            effects: list[dict[str, Any]] = []
            if isinstance(raw_outcomes, list):
                for idx, outcome in enumerate(raw_outcomes):
                    orig_choice, _, orig_prop = batch_items[idx] if idx < len(batch_items) else ("unknown", "", {})
                    status = str(outcome.get("Status") or "blocked").lower() if isinstance(outcome, dict) else "blocked"
                    result_text = str(outcome.get("Result") or "") if isinstance(outcome, dict) else ""
                    summary = result_text or str(orig_prop.get("summary") or orig_prop.get("command") or orig_choice)
                    entry: dict[str, Any] = {
                        "choice": str(outcome.get("Choice") or orig_choice) if isinstance(outcome, dict) else orig_choice,
                        "summary": summary,
                        "status": status,
                    }
                    if isinstance(outcome, dict) and outcome.get("Decision") is not None:
                        entry["decision"] = outcome["Decision"]
                    effects.append(entry)
                return effects

        # Fallback for worlds without ApplyBatch
        effects = []
        for choice, expr, prop in batch_items:
            try:
                decision = self._read_call(f"Evaluate({expr})")
                if isinstance(decision, dict) and decision.get("Allowed"):
                    res = self._commit_call(f"Apply({expr})", kind="turn")
                    effects.append({"choice": choice, "summary": str(res), "status": "applied"})
                elif prop.get("defer_on_block"):
                    summary = str(prop.get("summary") or prop.get("command") or "Deferred input")
                    saved = self._add_note(summary, kind="open_thread", status="open")
                    effects.append({"choice": choice, "summary": saved, "status": "deferred", "decision": decision})
                else:
                    effects.append({
                        "choice": choice,
                        "summary": str(prop.get("summary") or prop.get("command") or choice),
                        "status": "blocked",
                        "decision": decision,
                    })
            except ValueError as exc:
                effects.append({
                    "choice": choice,
                    "summary": str(prop.get("summary") or choice),
                    "status": "blocked",
                    "detail": str(exc),
                })
        return effects

    # ------------------------------------------------------------------
    # Core 4-Stage Turn Pipeline
    # ------------------------------------------------------------------

    def _offline_turn(self, cleaned: list[str]) -> dict[str, Any]:
        """Deterministic offline turn delegated to the active application adapter."""
        return self.adapter.offline_turn(self, cleaned)

    # ------------------------------------------------------------------
    # Token-Budgeted Workspace Chunking & Multi-Chunk Digest
    # ------------------------------------------------------------------

    def _prompt_char_budget(self, system_prompt: str) -> int:
        """Compute a conservative character budget for the user prompt inside context_window."""
        safety_margin = 256
        total_input_tokens = max(512, self.home.context_window - self.home.max_output_tokens - safety_margin)
        sys_tokens = _estimate_tokens(system_prompt)
        prompt_tokens = max(256, total_input_tokens - sys_tokens)
        return int(prompt_tokens * CHARS_PER_TOKEN_ESTIMATE)

    def _compact_note(self, note: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {
            "Id": note.get("Id", ""),
            "Kind": note.get("Kind", ""),
            "Status": note.get("Status", ""),
            "Summary": note.get("Summary", ""),
        }
        if note.get("Subject"):
            out["Subject"] = note["Subject"]
        return out

    def _compact_object(self, obj: dict[str, Any]) -> dict[str, Any]:
        return compact_world_object(obj)

    def _compact_world_core(self, full_ctx: dict[str, Any], open_notes: list[dict[str, Any]]) -> dict[str, Any]:
        return compact_world_core(full_ctx, open_notes)

    def _build_workspace_chunks(
        self,
        inputs: Sequence[str],
        full_ctx: dict[str, Any],
    ) -> tuple[dict[str, Any], list[tuple[str, int, Any]]]:
        """Split the workspace into a compact core plus prioritized semantic chunks via the active adapter."""
        return self.adapter.compact_context(self, inputs, full_ctx, self.open_notes())

    def _digest_overflow_chunks(
        self,
        inputs: Sequence[str],
        overflow: list[tuple[str, int, Any]],
    ) -> list[str]:
        """Run bounded LLM digest passes over overflow workspace chunks to extract relevant facts."""
        if not overflow or self.home.max_chunk_passes <= 0 or not self.provider.available:
            return []
        digest_budget = self._prompt_char_budget(self.home.digest_chunk_prompt)
        extracted: list[str] = []
        passes = 0
        idx = 0
        while idx < len(overflow) and passes < self.home.max_chunk_passes:
            batch: dict[str, Any] = {}
            while idx < len(overflow):
                cname, _, cdata = overflow[idx]
                candidate_batch = {**batch, cname: cdata}
                candidate_payload = {"inputs": list(inputs), "chunks": candidate_batch}
                if batch and len(_compact_json(candidate_payload)) > digest_budget:
                    break
                batch[cname] = cdata
                idx += 1
                if len(_compact_json({"inputs": list(inputs), "chunks": batch})) > digest_budget:
                    # Single chunk was too large; truncate its string serialization safely.
                    batch[cname] = _compact_json(cdata)[: max(400, digest_budget - 200)]
                    break
            passes += 1
            try:
                resp = self.provider.complete_json(
                    self.home.digest_chunk_prompt,
                    _compact_json({"inputs": list(inputs), "chunks": batch}),
                    temperature=self.home.temperature,
                )
            except RuntimeError as exc:
                if self._is_llm_network_error(exc):
                    raise
                continue
            except ValueError:
                continue
            if resp.get("relevant") and isinstance(resp.get("facts"), list):
                for fact in resp["facts"][:6]:
                    s = str(fact).strip()
                    if s and s not in extracted:
                        extracted.append(s)
        return extracted

    def _fit_payload_with_chunking(
        self,
        system_prompt: str,
        base_payload: dict[str, Any],
        chunks: list[tuple[str, int, Any]],
        inputs: Sequence[str],
    ) -> str:
        """Pack highest-priority workspace chunks into budget, digesting relevant overflow chunks."""
        budget = self._prompt_char_budget(system_prompt)
        ordered = sorted(enumerate(chunks), key=lambda pair: (-pair[1][1], pair[0]))
        attached: dict[str, Any] = {}
        overflow: list[tuple[str, int, Any]] = []

        # Minimum relevance threshold to even attach a chunk in World_Interface mode
        min_attach_prio = 50 if self.has_world_interface else 15
        for _, (cname, prio, cdata) in ordered:
            if prio < min_attach_prio:
                continue
            trial = {**base_payload, "chunks": {**attached, cname: cdata}}
            if len(_compact_json(trial)) <= budget:
                attached[cname] = cdata
            else:
                overflow.append((cname, prio, cdata))

        payload = dict(base_payload)
        if attached:
            payload["chunks"] = attached

        if overflow:
            facts = self._digest_overflow_chunks(inputs, overflow)
            if facts:
                kept_facts: list[str] = []
                for fact in facts:
                    trial = {**payload, "chunk_digest": [*kept_facts, fact]}
                    while (
                        len(_compact_json(trial)) > budget
                        and isinstance(payload.get("chunks"), dict)
                        and len(payload["chunks"]) > 1
                    ):
                        # Evict lowest-priority attached chunk to make room for digested overflow facts.
                        last_key = list(payload["chunks"].keys())[-1]
                        payload["chunks"].pop(last_key, None)
                        trial = {**payload, "chunk_digest": [*kept_facts, fact]}
                    if len(_compact_json(trial)) <= budget:
                        kept_facts.append(fact)
                if kept_facts:
                    payload["chunk_digest"] = kept_facts

        return self._clamp_json_to_budget(payload, budget)

    def _clamp_json_to_budget(self, payload: dict[str, Any], budget: int) -> str:
        """Guarantee serialized JSON is always valid and fits within the prompt character budget."""
        raw = _compact_json(payload)
        if len(raw) <= budget:
            return raw

        trimmed = json.loads(raw)
        # Drop/shrink optional sections in ascending order of importance while keeping valid JSON.
        if isinstance(trimmed.get("chunks"), dict):
            while trimmed["chunks"] and len(_compact_json(trimmed)) > budget:
                last_key = list(trimmed["chunks"].keys())[-1]
                trimmed["chunks"].pop(last_key, None)
            if not trimmed["chunks"]:
                trimmed.pop("chunks", None)
        if len(_compact_json(trimmed)) > budget and isinstance(trimmed.get("characters"), list):
            trimmed["characters"] = trimmed["characters"][:2]
        if len(_compact_json(trimmed)) > budget and isinstance(trimmed.get("context"), dict):
            ctx = trimmed["context"]
            for drop_key in ("Rules", "OtherCharactersRoster", "Place", "State"):
                if len(_compact_json(trimmed)) <= budget:
                    break
                ctx.pop(drop_key, None)
        # Trim large view/state dicts (e.g. generic .uypo workspaces with dozens of bindings)
        if len(_compact_json(trimmed)) > budget and isinstance(trimmed.get("current_state_after_turn"), dict):
            st = trimmed["current_state_after_turn"]
            while st and len(_compact_json(trimmed)) > budget:
                st.pop(next(reversed(st)), None)
            if not st:
                trimmed.pop("current_state_after_turn", None)
        for container_key in ("view", "state"):
            if len(_compact_json(trimmed)) > budget and isinstance(trimmed.get(container_key), dict):
                sub = trimmed[container_key]
                if isinstance(sub.get("State"), dict):
                    st = sub["State"]
                    while st and len(_compact_json(trimmed)) > budget:
                        st.pop(next(reversed(st)), None)
                    if not st:
                        sub.pop("State", None)
        if len(_compact_json(trimmed)) > budget and isinstance(trimmed.get("chunk_digest"), list):
            while trimmed["chunk_digest"] and len(_compact_json(trimmed)) > budget:
                trimmed["chunk_digest"].pop()
        if len(_compact_json(trimmed)) > budget and isinstance(trimmed.get("effects"), list):
            trimmed["effects"] = [
                {
                    "choice": e.get("choice"),
                    "status": e.get("status"),
                    "summary": str(e.get("summary") or "")[:160],
                }
                for e in trimmed["effects"]
                if isinstance(e, dict)
            ]
        raw = _compact_json(trimmed)
        if len(raw) <= budget:
            return raw
        # Last resort: return valid minimal JSON envelope within budget.
        minimal = {
            "inputs": trimmed.get("inputs") or (trimmed.get("turn") or {}).get("Inputs") or [],
            "truncated": True,
            "summary": raw[: max(128, budget - 96)],
        }
        return _compact_json(minimal)

    def revisit_open_notes_sweep(self, *, recent_effects: Sequence[dict[str, Any]] = ()) -> list[str]:
        """Re-evaluate active Ledger.OpenNotes() in bounded chunks against compact post-turn state."""
        if not self.provider.available or not self.home.revisit_open_notes:
            return []
        current_open = self.open_notes()
        if not current_open:
            return []

        budget = self._prompt_char_budget(self.home.revisit_notes_prompt)
        post_view = self.view()
        compact_state = {
            "World": post_view.get("World"),
            "Status": post_view.get("Status"),
            "Scene": post_view.get("Scene"),
            "State": post_view.get("State", {}),
        }
        compact_effects = [
            {"choice": e.get("choice"), "status": e.get("status"), "summary": e.get("summary")}
            for e in recent_effects
            if isinstance(e, dict)
        ]

        valid_ids = {str(n.get("Id")) for n in current_open if isinstance(n, dict) and n.get("Id")}
        feedback_lines: list[str] = []
        note_batches = _slice_list_chunks(
            "notes",
            [self._compact_note(n) for n in current_open if isinstance(n, dict)],
            max_chunk_chars=max(600, budget // 3),
        )
        for _, batch in note_batches[: max(1, self.home.max_chunk_passes)]:
            payload = {
                "open_notes": batch,
                "recent_effects": compact_effects,
                "state": compact_state,
            }
            prompt_text = self._clamp_json_to_budget(payload, budget)
            try:
                reply = self.provider.complete_json(
                    self.home.revisit_notes_prompt,
                    prompt_text,
                    temperature=self.home.temperature,
                )
            except RuntimeError as exc:
                if self._is_llm_network_error(exc):
                    raise
                continue
            except ValueError:
                continue
            updates = reply.get("updates")
            if not isinstance(updates, list):
                continue
            for upd in updates:
                if not isinstance(upd, dict):
                    continue
                nid = str(upd.get("note_id") or upd.get("Id") or "").strip()
                if nid not in valid_ids:
                    continue
                summary = str(upd.get("summary") or "").strip()
                resolved = bool(upd.get("resolved", False))
                fb = str(upd.get("feedback") or "").strip()
                try:
                    saved = self._revisit_note(nid, summary=summary, resolved=resolved, feedback=fb)
                    if fb:
                        feedback_lines.append(fb)
                    elif isinstance(saved, dict) and saved.get("Feedback"):
                        feedback_lines.append(str(saved["Feedback"]))
                except ValueError:
                    continue
        return feedback_lines

    @staticmethod
    def _is_llm_network_error(exc: Exception) -> bool:
        msg = str(exc).lower()
        return any(
            token in msg
            for token in (
                "network request failed",
                "10061",
                "connection refused",
                "urlopen error",
                "timed out",
                "actively refused",
            )
        )

    def _looks_like_direct_uypocode(self, text: str) -> bool:
        """Return True when ``text`` is explicit Uypocode that should execute deterministically without an LLM."""
        s = text.strip()
        if not s:
            return False
        parsed = self.parser.parse(s, mode="Strict")
        if not parsed.ok or not parsed.program or not parsed.program.statements:
            return False
        # Require explicit Uypocode syntax markers OR exact live workspace binding (when not in prose-game mode)
        syntax_markers = (":=", "=", "(", ")", ".", "[", "]", "{", "}", "+", "-", "*", "/", "%", "==", "!=", "<", ">")
        kw_prefixes = ("Import ", "Structure ", "Function ", "Relation ", "Transaction ", "Must ", "If ", "While ", "When ", "Return ", "Sketch ")
        if any(m in s for m in syntax_markers) or s.startswith(kw_prefixes):
            return True
        if not self.has_world_interface:
            if s in self.evaluator.workspace.root_env.bindings or s in ("True", "False", "Null"):
                return True
            if s[0].isdigit() or (s[0] == '"' and s[-1] == '"'):
                return True
        return False

    def _offline_turn_response(self, cleaned: list[str], *, fallback_note: str = "") -> dict[str, Any]:
        out = self._offline_turn(cleaned)
        out.setdefault("confidence", 1.0)
        out.setdefault("goal_status", "done")
        out.setdefault("needs_user", False)
        out.setdefault("question", "")
        out.setdefault("options", [])
        if fallback_note:
            existing_fb = str(out.get("feedback") or "").strip()
            out["feedback"] = f"{existing_fb} {fallback_note}".strip() if existing_fb else fallback_note
        return out

    def turn(
        self,
        inputs: Sequence[str],
        *,
        goal_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Run the full Encode (Chunked) -> Adjudicate -> Decode/Execute -> Revisit & Narrate pipeline."""
        cleaned = [str(item).strip() for item in inputs if str(item).strip()]
        if not cleaned:
            raise ValueError("Provide at least one input for a turn.")

        # Direct Uypocode expressions or latched offline sessions execute deterministically without LLM calls.
        if (
            not self.provider.available
            or self._llm_offline_fallback
            or all(self._looks_like_direct_uypocode(item) for item in cleaned)
        ):
            return self._offline_turn_response(cleaned)

        self._turn_counter += 1
        turn_id = f"turn-{self.revision}-{self._turn_counter}"

        # Stage A: Encode workspace in focused chunks within the model's context budget
        full_context = self.context()
        turn_bundle: dict[str, Any] = {
            "TurnId": turn_id,
            "Actor": "player",
            "Inputs": cleaned,
        }
        if self.has_binding("SemanticTurn"):
            try:
                bundled = self._read_call(
                    f"SemanticTurn({uypo_literal(turn_id)}, \"player\", {uypo_literal(cleaned)})"
                )
                if isinstance(bundled, dict):
                    turn_bundle = {
                        "TurnId": bundled.get("TurnId", turn_id),
                        "Actor": bundled.get("Actor", "player"),
                        "Inputs": bundled.get("Inputs", cleaned),
                    }
            except ValueError:
                pass

        core_context, chunks = self._build_workspace_chunks(cleaned, full_context)
        encode_base: dict[str, Any] = {
            "turn": turn_bundle,
            "threshold": self.threshold,
            "world_interface_active": self.has_world_interface,
            "context": core_context,
        }
        if goal_context:
            encode_base["goal_context"] = goal_context
        if self._recent_history:
            encode_base["recent_turns"] = self._recent_history[-3:]
        # Stage A.2 & B: Chunk-fit + LLM Adjudication (Hybrid Option C) with fast offline fallback
        try:
            adjudicate_prompt_json = self._fit_payload_with_chunking(
                self.home.adjudicate_prompt,
                encode_base,
                chunks,
                cleaned,
            )
            adjudication = self.provider.complete_json(
                self.home.adjudicate_prompt,
                adjudicate_prompt_json,
                temperature=self.home.temperature,
            )
        except RuntimeError as exc:
            if not self._is_llm_network_error(exc):
                raise
            self._llm_offline_fallback = True
            return self._offline_turn_response(
                cleaned,
                fallback_note=(
                    f"Ollama is not running locally; switched this session to offline mode "
                    f"(start Ollama to enable LLM narration)."
                ),
            )
        raw_proposals = adjudication.get("proposals")
        proposals = raw_proposals if isinstance(raw_proposals, list) else []
        proposals = proposals[: self.home.max_batch_proposals]
        note_updates = adjudication.get("note_updates") if isinstance(adjudication.get("note_updates"), list) else []
        perspective = str(adjudication.get("perspective") or "").strip()

        raw_conf = adjudication.get("confidence")
        has_explicit_conf = isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool)
        confidence = max(0.0, min(1.0, float(raw_conf))) if has_explicit_conf else 1.0
        raw_goal_status = str(adjudication.get("goal_status") or "done").strip().lower()
        goal_status = raw_goal_status if raw_goal_status in ("done", "continue", "needs_user") else "done"
        question = str(adjudication.get("question") or "").strip()
        raw_opts = adjudication.get("options")
        options = [str(o).strip() for o in raw_opts if isinstance(o, str) and o.strip()] if isinstance(raw_opts, list) else []

        # Confidence Gate: pause and return decision to the user when below threshold or explicit needs_user
        if goal_status == "needs_user" or (has_explicit_conf and confidence < self.threshold):
            joined_inputs = " ; ".join(cleaned)
            clarify_q = question or (
                f"My confidence ({confidence:.2f}) is below the threshold ({self.threshold:.2f}) "
                f"to decide automatically for: {joined_inputs}. How would you like to proceed?"
            )
            try:
                self._add_note(
                    f"Decision needed ({confidence:.2f}): {clarify_q}",
                    kind="stall",
                    subject="decision",
                    status="open",
                    feedback=clarify_q,
                )
            except ValueError:
                pass
            return {
                "narration": clarify_q,
                "perspective": perspective,
                "effects": [{
                    "choice": "decision",
                    "summary": clarify_q,
                    "status": "deferred",
                    "confidence": confidence,
                }],
                "notes": self.open_notes(),
                "feedback": f"Paused for user decision (confidence {confidence:.2f} < {self.threshold:.2f})."
                if confidence < self.threshold else "Paused for user decision.",
                "view": self.view(),
                "confidence": confidence,
                "goal_status": "needs_user",
                "needs_user": True,
                "question": clarify_q,
                "options": options,
            }

        # Stage C: Decode & Execute against live Uypocode workspace
        effects: list[dict[str, Any]] = []
        pending_batch: list[tuple[str, str, dict[str, Any]]] = []
        joined_inputs = " ; ".join(cleaned)

        def flush_batch() -> None:
            nonlocal pending_batch
            if pending_batch:
                effects.extend(self._execute_world_batch(pending_batch))
                pending_batch = []

        listed_actions = {
            str(a).strip().lower()
            for a in (full_context.get("Actions") or [])
            if isinstance(a, str)
        }
        for prop in proposals:
            if not isinstance(prop, dict):
                continue
            choice = str(prop.get("choice") or "").strip().lower()
            # Normalize common small-model slips like {"choice": "look"} or {"choice": "go barn"}
            if self.has_world_interface and choice in (listed_actions | {"look", "help"}):
                prop = {**prop, "choice": "play", "command": choice}
                choice = "play"
            if choice in ("extend", "build"):
                flush_batch()
                effects.append(self._execute_extend(prop, joined_inputs))
            elif choice == "eval":
                flush_batch()
                effects.append(self._execute_generic_eval(prop))
            elif choice in ("play", "improvise", "note"):
                if self.has_world_interface:
                    try:
                        norm_choice, expr = self._build_world_proposal_expr(prop)
                        pending_batch.append((norm_choice, expr, prop))
                    except ValueError as exc:
                        flush_batch()
                        effects.append({
                            "choice": choice,
                            "summary": str(prop.get("summary") or choice),
                            "status": "blocked",
                            "detail": str(exc),
                        })
                else:
                    flush_batch()
                    if choice == "note":
                        saved = self._add_note(
                            str(prop.get("summary") or joined_inputs),
                            kind=str(prop.get("kind") or "outcome"),
                            subject=prop.get("subject"),
                            status=str(prop.get("status") or "noted"),
                            feedback=str(prop.get("feedback") or ""),
                        )
                        effects.append({"choice": "note", "summary": saved, "status": "applied"})
                    else:
                        effects.append({
                            "choice": choice,
                            "summary": str(prop.get("summary") or choice),
                            "status": "blocked",
                            "detail": "World_Interface is not loaded; use 'eval', 'extend', or 'note'.",
                        })
            else:
                flush_batch()
                effects.append({
                    "choice": choice or "unknown",
                    "summary": str(prop.get("summary") or ""),
                    "status": "blocked",
                    "detail": f"Unknown proposal choice: {choice!r}",
                })
        flush_batch()

        # Apply explicit note updates from the turn
        note_feedback: list[str] = []
        valid_open_ids = {str(n.get("Id")) for n in self.open_notes() if isinstance(n, dict) and n.get("Id")}
        for upd in note_updates:
            if not isinstance(upd, dict):
                continue
            nid = str(upd.get("note_id") or upd.get("Id") or "").strip()
            if nid not in valid_open_ids:
                continue
            try:
                fb = str(upd.get("feedback") or "").strip()
                self._revisit_note(
                    nid,
                    summary=str(upd.get("summary") or "").strip(),
                    resolved=bool(upd.get("resolved", False)),
                    feedback=fb,
                )
                if fb:
                    note_feedback.append(fb)
            except ValueError:
                continue

        # Stage D.1: Post-turn productive-stall sweep on remaining OpenNotes
        sweep_feedback = self.revisit_open_notes_sweep(recent_effects=effects)
        note_feedback.extend(sweep_feedback)

        # Stage D.2: Ground-truth Narration (focused & token-budgeted from committed outcomes)
        post_view = self.view()
        narrate_characters: list[dict[str, Any]] = []
        narrate_place: dict[str, Any] = {}
        if self.has_binding("World"):
            try:
                post_ctx = self._read_call("World.Context()")
                details = post_ctx.get("Details") if isinstance(post_ctx, dict) and isinstance(post_ctx.get("Details"), dict) else {}
                raw_place = details.get("Place")
                if isinstance(raw_place, dict):
                    narrate_place = {
                        "Name": raw_place.get("Name"),
                        "Label": raw_place.get("Label") or raw_place.get("Name"),
                        "Detail": raw_place.get("Detail"),
                        "Exits": raw_place.get("Exits") or [],
                        "Objects": [
                            str(o.get("Name"))
                            for o in (raw_place.get("Objects") or [])
                            if isinstance(o, dict) and o.get("Name")
                        ],
                    }
                here_chars = details.get("CharactersHere") if isinstance(details.get("CharactersHere"), list) else []
                narrate_characters.extend(c for c in here_chars if isinstance(c, dict))
                mentioned_blob = (
                    " ".join(cleaned) + " " + perspective + " " + _compact_json(effects)
                ).lower()
                other_chars = details.get("OtherCharacters") if isinstance(details.get("OtherCharacters"), list) else []
                for ch in other_chars:
                    if isinstance(ch, dict) and str(ch.get("Name") or "").lower() in mentioned_blob:
                        narrate_characters.append(ch)
            except ValueError:
                pass

        post_state = post_view.get("State") if isinstance(post_view.get("State"), dict) else {}
        current_loc = str(post_state.get("Location") or "").strip()
        narrate_payload: dict[str, Any] = {
            "inputs": cleaned,
            "perspective": perspective,
            "effects": effects,
            "nothing_committed": not any(
                isinstance(e, dict) and e.get("status") == "applied" for e in effects
            ),
            "note_feedback": note_feedback,
            "story_title": post_view.get("World"),
            "current_location": current_loc or None,
            "current_place": narrate_place or None,
            "recent_turns": self._recent_history[-3:],
            "current_status": post_view.get("Status"),
            "current_scene": post_view.get("Scene"),
            "available_actions": post_view.get("Actions", []),
            "current_state_after_turn": post_state,
        }
        if narrate_characters:
            narrate_payload["characters"] = narrate_characters
        narrate_json = self._clamp_json_to_budget(
            narrate_payload,
            self._prompt_char_budget(self.home.narrate_prompt),
        )
        try:
            narration_obj = self.provider.complete_json(
                self.home.narrate_prompt,
                narrate_json,
                temperature=self.home.temperature,
            )
        except RuntimeError as exc:
            if not self._is_llm_network_error(exc):
                raise
            summaries = [str(e.get("summary") or "") for e in effects if isinstance(e, dict) and e.get("summary")]
            narration_obj = {
                "narration": " ".join(summaries) if summaries else post_view.get("Scene", ""),
                "perspective": perspective,
                "feedback": f"LLM provider '{self.provider.name}' unreachable during narration; showing committed workspace outcome.",
            }
        narration = str(narration_obj.get("narration") or "").strip()
        final_perspective = str(narration_obj.get("perspective") or perspective or "").strip()
        if current_loc and final_perspective.lower() == current_loc.lower():
            final_perspective = ""
        narrator_feedback = str(narration_obj.get("feedback") or "").strip()
        all_feedback = [f for f in [narrator_feedback, *note_feedback] if f]
        # Deduplicate while preserving order
        seen_fb: set[str] = set()
        merged_feedback = " ".join(f for f in all_feedback if not (f in seen_fb or seen_fb.add(f)))

        # Record compact turn summary for cross-turn coherence
        hist_summary = narration[:180] if narration else "; ".join(
            str(e.get("summary") or "") for e in effects if isinstance(e, dict) and e.get("status") == "applied"
        )[:180]
        if hist_summary:
            self._recent_history.append({
                "input": " ; ".join(cleaned)[:100],
                "location": current_loc or "",
                "outcome": hist_summary,
            })
            if len(self._recent_history) > 4:
                self._recent_history = self._recent_history[-4:]

        return {
            "narration": narration,
            "perspective": final_perspective,
            "effects": effects,
            "notes": self.open_notes(),
            "feedback": merged_feedback,
            "view": post_view,
            "confidence": confidence,
            "goal_status": goal_status,
            "needs_user": False,
            "question": "",
            "options": [],
        }

    def pursue_goal(
        self,
        goal: str,
        *,
        max_turns: int = 6,
        on_step: Callable[[int, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Autonomously spend up to ``max_turns`` working toward ``goal``, pausing if below confidence."""
        clean_goal = str(goal).strip()
        if not clean_goal:
            raise ValueError("Goal cannot be empty.")
        limit = max(1, min(int(max_turns), 12))

        steps: list[dict[str, Any]] = []
        history: list[str] = []
        all_effects: list[dict[str, Any]] = []
        narrations: list[str] = []
        last_out: dict[str, Any] = {}
        final_status = "done"

        for step_idx in range(1, limit + 1):
            before_rev = self.revision
            goal_ctx = {
                "goal": clean_goal,
                "step": step_idx,
                "max_steps": limit,
                "completed_steps": history[-6:],
                "autonomous": True,
            }
            step_input = (
                clean_goal
                if step_idx == 1
                else f"Continue pursuing goal: {clean_goal}"
            )
            out = self.turn([step_input], goal_context=goal_ctx)
            last_out = out
            steps.append(out)
            if out.get("narration"):
                narrations.append(str(out["narration"]))
            step_effects = out.get("effects") if isinstance(out.get("effects"), list) else []
            all_effects.extend(step_effects)

            applied_summaries = [
                str(e.get("summary") or e.get("choice") or "")
                for e in step_effects
                if isinstance(e, dict) and e.get("status") == "applied"
            ]
            if applied_summaries:
                history.append(f"Step {step_idx}: " + "; ".join(applied_summaries[:3]))
            elif out.get("narration"):
                history.append(f"Step {step_idx}: " + str(out["narration"])[:120])

            if on_step is not None:
                on_step(step_idx, out)

            if out.get("needs_user"):
                final_status = "needs_user"
                break
            view_status = str((out.get("view") or {}).get("Status") or "playing").lower()
            if view_status != "playing":
                final_status = "done"
                break
            if out.get("goal_status") != "continue":
                final_status = "done"
                break
            # Stall guard: stop if a step neither committed anything nor advanced revision
            if self.revision == before_rev and not applied_summaries:
                final_status = "needs_user"
                last_out = {
                    **out,
                    "needs_user": True,
                    "goal_status": "needs_user",
                    "question": out.get("question") or f"Could not make further progress toward '{clean_goal}'. What should I do next?",
                }
                break
            if step_idx == limit:
                final_status = "max_turns_reached"

        return {
            "narration": "\n".join(n for n in narrations if n),
            "perspective": str(last_out.get("perspective") or ""),
            "effects": all_effects,
            "notes": self.open_notes(),
            "feedback": str(last_out.get("feedback") or ""),
            "view": self.view(),
            "confidence": float(last_out.get("confidence", 1.0)),
            "goal_status": final_status,
            "needs_user": bool(last_out.get("needs_user", False)),
            "question": str(last_out.get("question") or ""),
            "options": list(last_out.get("options") or []),
            "steps": steps,
            "turns_taken": len(steps),
        }

    def run_turn(
        self,
        inputs: Sequence[str],
        *,
        auto_multi_turn: bool = True,
        max_turns: int = 5,
        on_step: Callable[[int, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """Run one turn and optionally continue automatically when adjudicator signals ``goal_status='continue'``."""
        cleaned = [str(item).strip() for item in inputs if str(item).strip()]
        if not cleaned:
            raise ValueError("Provide at least one input for a turn.")
        before_rev = self.revision
        first = self.turn(cleaned)
        if on_step is not None:
            on_step(1, first)
        first_effects = first.get("effects") if isinstance(first.get("effects"), list) else []
        made_progress = self.revision > before_rev or any(
            isinstance(e, dict) and e.get("status") == "applied" for e in first_effects
        )
        if (
            not auto_multi_turn
            or not self.provider.available
            or not made_progress
            or first.get("needs_user")
            or first.get("goal_status") != "continue"
            or max_turns <= 1
        ):
            return {**first, "steps": [first], "turns_taken": 1}

        goal_text = " ; ".join(cleaned)
        rest = self.pursue_goal(
            goal_text,
            max_turns=max_turns - 1,
            on_step=(lambda idx, out: on_step(idx + 1, out)) if on_step is not None else None,
        )
        merged_narration = "\n".join(
            part for part in (str(first.get("narration") or ""), str(rest.get("narration") or "")) if part
        )
        return {
            **rest,
            "narration": merged_narration,
            "effects": [*(first.get("effects") or []), *(rest.get("effects") or [])],
            "steps": [first, *(rest.get("steps") or [])],
            "turns_taken": 1 + int(rest.get("turns_taken", 0)),
        }


@contextmanager
def open_kernel_session(
    *,
    home_dir: str | Path | None = None,
    kernel_name: str | None = None,
    target: str | Path | None = None,
    workspace: str | Path | None = None,
    provider: LLMProvider | None = None,
    provider_name: str | None = None,
    model: str | None = None,
    threshold: float | None = None,
    api_base: str | None = None,
    api_key: str | None = None,
    extra_dict_paths: Sequence[str | Path] = (),
    max_steps: int | None = None,
    adapter_name: str | None = None,
):
    """Open or automatically resume a kernel-driven Uypocessor session.

    - Fresh workspace: bootstraps kernel + dictionaries + target atomically; discards on partial failure.
    - Existing workspace: reopens without reloading ``.uypo`` files and preserves live state, extensions, and notes.
    """
    home = load_kernel_home(home_dir, kernel_name=kernel_name)
    resolved_provider = provider if provider is not None else create_provider(
        provider=provider_name,
        model=model,
        api_base=api_base,
        api_key=api_key,
        timeout=home.timeout_seconds,
        max_output_tokens=home.max_output_tokens,
        default_provider=home.default_provider,
        default_model=home.default_model,
    )

    with TemporaryDirectory() as tmp:
        ephemeral = workspace is None
        ws_path = Path(tmp) / "session.db" if ephemeral else Path(workspace)
        existing = False if ephemeral else _check_existing_workspace(ws_path)
        created_fresh = not existing
        ready = False
        session: KernelSession | None = None
        try:
            session = KernelSession(
                ws_path,
                home=home,
                provider=resolved_provider,
                threshold=threshold,
                extra_dict_paths=tuple(Path(p) for p in extra_dict_paths),
                max_steps=max_steps,
                adapter_name=adapter_name,
            )
            if existing:
                session.initialize()
            else:
                session.bootstrap_fresh(target)
            ready = True
            yield session
        finally:
            if session is not None:
                session.close()
            if created_fresh and not ready and not ephemeral:
                ws_path.unlink(missing_ok=True)
