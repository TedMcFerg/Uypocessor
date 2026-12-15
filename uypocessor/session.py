"""Unified folder-first Uypocessor session API."""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
import uuid

from .evaluator import (
    FunctionDef,
    StructureDef,
    UypoEvaluator,
    UypoInstance,
    UypoModule,
    UypoStall,
    stable_ids,
    to_plain_data,
)
from .loader import UypoLoader
from .parser import DictionaryDecl, FunctionDecl, RelationDecl, StructureDecl, UypoParser
from .resolver import RelationResolver, Resolution
from .store import SQLiteJournalStore, WorkspaceStore
from .writer import project_module_schemas

ENV_FOLDERS = "UYPOCESSOR_FOLDERS"


class ProjectError(ValueError):
    """Raised when a mounted folder or persisted journal cannot be loaded safely."""


@dataclass(frozen=True)
class Result:
    """Uniform structured result returned by all Uypocessor operations."""

    ok: bool
    value: Any = None
    stall: dict[str, Any] | None = None
    missing_relation: dict[str, Any] | None = None
    emitted: tuple[Any, ...] = ()
    surface: str = "Canonical"
    revision: int = 0

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": self.ok,
            "value": self.value,
            "stall": self.stall,
            "emitted": list(self.emitted),
            "surface": self.surface,
            "revision": self.revision,
        }
        if self.missing_relation is not None:
            payload["missing_relation"] = self.missing_relation
        return payload


def _normalize_folders(folders: str | Path | Sequence[str | Path] | None) -> list[Path]:
    raw: list[str | Path] = []
    if folders is None:
        pass
    elif isinstance(folders, (str, Path)):
        raw.append(folders)
    else:
        raw.extend(folders)

    env_val = os.environ.get(ENV_FOLDERS, "").strip()
    if env_val:
        for item in env_val.split(os.pathsep):
            if item.strip():
                raw.append(item.strip())

    out: list[Path] = []
    seen: set[Path] = set()
    for item in raw:
        p = Path(item).expanduser().resolve()
        if not p.exists():
            raise ProjectError(f"Mounted folder does not exist: {p}")
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


class Uypocessor:
    """Minimal, deterministic, folder-first Uypocode processor."""

    def __init__(
        self,
        folders: str | Path | Sequence[str | Path] | None = None,
        *,
        db: str | Path | WorkspaceStore | None = None,
        language: str = "7.0",
        mode: str = "Open",
        max_steps: int = 50_000,
        auto_start: bool = True,
        capabilities: Sequence[str] | None = None,
        extensions: Mapping[str, Callable[..., Any]] | None = None,
        cnl_preprocessors: Sequence[Callable[[str], str | None]] = (),
        on_missing_relation: Callable[..., Any] | None = None,
    ) -> None:
        if max_steps < 1:
            raise ProjectError("max_steps must be positive.")

        self.folders: tuple[Path, ...] = tuple(_normalize_folders(folders))
        self.language = language
        self.mode = mode
        self.max_steps = int(max_steps)
        self.resolver = RelationResolver(language=language, mode=mode)
        self._capabilities: set[str] = set(capabilities) if capabilities is not None else {"Emit"}
        self._extensions: dict[str, Callable[..., Any]] = dict(extensions or {})
        self._tool_handlers: dict[str, Callable[[dict[str, Any]], Any]] = {}
        self._on_missing_relation = on_missing_relation
        self._session = uuid.uuid4()
        self.revision: int = 0
        self.startup: str | None = None
        self.last_missing_relation: Resolution | None = None

        self.parser = UypoParser(cnl_preprocessors=cnl_preprocessors)
        self.loader = UypoLoader(search_paths=self.folders, parser=self.parser)
        self.loader.scan()
        if self.loader.parse_errors:
            errors = "\n".join(f"{p}: {s.reason} {s.detail}" for p, s in self.loader.parse_errors.items())
            raise ProjectError(errors)

        for desc in self.loader.index.values():
            if desc.language not in ("6.0", "6.1", "7.0"):
                raise ProjectError(f"Unsupported Language {desc.language!r} in {desc.path}")

        if isinstance(db, WorkspaceStore):
            self.store: WorkspaceStore = db
            self._owns_store = False
        else:
            if db == "auto" and self.folders and self.folders[0].is_dir():
                db_target: str | Path = self.folders[0] / ".uypocessor" / "workspace.db"
            elif db is None:
                db_target = ":memory:"
            else:
                db_target = db
            self.store = SQLiteJournalStore(db_target)
            self._owns_store = True

        try:
            self._reset()
            self._sync()
            if auto_start and self.folders and self.folders[0].is_dir():
                start_file = self.folders[0] / "start.uypo"
                if start_file.is_file():
                    source = start_file.read_text(encoding="utf-8-sig")
                    if self.revision == 0:
                        boot_res = self.execute(source, boot=True, strict=True)
                        if not boot_res.ok:
                            raise ProjectError(f"start.uypo stalled: {boot_res.stall}")
                    elif self.startup != source:
                        raise ProjectError(
                            "start.uypo changed since this database was initialized. Select a fresh --db."
                        )
                elif self.startup is not None:
                    raise ProjectError("The selected workspace requires its original start.uypo.")
        except Exception:
            self.close()
            raise

    def __enter__(self) -> Uypocessor:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_store:
            self.store.close()

    @property
    def workspace(self):
        return self.loader.workspace

    # ------------------------------------------------------------------
    # Optional Extension & Host Tool Hooks
    # ------------------------------------------------------------------

    def register_extension(self, name: str, handler: Callable[..., Any]) -> None:
        """Attach an optional Workspace.<name>(...) builtin handler."""
        self._extensions[name] = handler
        self.workspace.extensions[name] = handler

    def register_tool(
        self,
        name: str,
        handler: Callable[[dict[str, Any]], Any],
        *,
        grant_capability: bool = True,
    ) -> None:
        """Attach an optional Host.Invoke_Tool(name, ...) handler."""
        self._tool_handlers[name] = handler
        self.workspace.host.tool_handlers[name] = handler
        if grant_capability:
            self._capabilities.add("External_Tool")
            self.workspace.host.granted_capabilities.add("External_Tool")

    def grant_capability(self, capability: str) -> None:
        self._capabilities.add(capability)
        self.workspace.host.granted_capabilities.add(capability)

    # ------------------------------------------------------------------
    # Internal Replay & Evaluation
    # ------------------------------------------------------------------

    def _reset(self) -> None:
        evaluator = UypoEvaluator(
            parser=self.parser,
            max_steps=self.max_steps,
            resolver=self.resolver,
            on_missing_relation=self._on_missing_relation,
        )
        evaluator.workspace.host.granted_capabilities = set(self._capabilities)
        evaluator.workspace.host.tool_handlers.update(self._tool_handlers)
        evaluator.workspace.extensions.update(self._extensions)
        self.loader.evaluator = evaluator
        evaluator.import_resolver = self.loader._resolve_import_stmt
        self.revision = 0
        self.startup = None

    def _pins(self) -> dict[str, list[str]]:
        return {
            name: [mod.version, self.loader.index[name, mod.version].sha256]
            for name, mod in sorted(self.workspace.modules.items())
            if (name, mod.version) in self.loader.index
        }

    def _sync(self) -> None:
        if self.store.latest_revision() < self.revision:
            self._reset()
        for entry in self.store.entries_after(self.revision):
            for name, (version, digest) in entry.pins.items():
                desc = self.loader.index.get((name, version))
                if desc is None or desc.sha256 != digest:
                    raise ProjectError(
                        f"Missing or changed dictionary {name}@{version} at revision {entry.seq}. "
                        "Restore its original source or use a fresh --db."
                    )
            parsed = self.parser.parse(entry.source, mode="Strict")
            if not parsed.ok or parsed.program is None:
                raise ProjectError(f"Cannot parse stored revision {entry.seq}.")
            res = self._evaluate(parsed.program, entry.seed, entry.budget)
            if not res.ok or self._pins() != entry.pins:
                raise ProjectError(f"Replay failed at revision {entry.seq}: {res.stall}")
            if entry.boot:
                self.startup = entry.source
            self.revision = entry.seq

    def _evaluate(self, program, seed: str, budget: int) -> Result:
        evaluator = self.loader.evaluator
        evaluator.max_steps = budget
        try:
            with stable_ids(seed):
                value = evaluator.eval_program(program)
            if isinstance(value, UypoStall):
                res_obj = value.resolution
                if res_obj is not None:
                    res_obj = replace(res_obj, base_revision=self.revision)
                    self.last_missing_relation = res_obj
                return Result(
                    ok=False,
                    stall=value.to_plain(),
                    missing_relation=res_obj.to_dict() if res_obj is not None else None,
                    revision=self.revision,
                )
            result = Result(
                ok=True,
                value=to_plain_data(value),
                emitted=tuple(map(to_plain_data, self.workspace.host.emitted)),
                revision=self.revision,
            )
            # Fail closed before commit if a value is not JSON-serializable.
            json.dumps((result.value, result.emitted), allow_nan=False)
            return result
        except RecursionError:
            return Result(ok=False, stall=UypoStall("Budget_Exceeded", "Call_Stack").to_plain(), revision=self.revision)
        except (ArithmeticError, LookupError, TypeError, ValueError) as exc:
            return Result(
                ok=False,
                stall=UypoStall("Evaluation_Error", "Uypocessor", str(exc)).to_plain(),
                revision=self.revision,
            )
        finally:
            self.workspace.host.emitted.clear()

    # ------------------------------------------------------------------
    # Public Execution, Preview, Query & State Controls
    # ------------------------------------------------------------------

    def execute(
        self,
        source: str,
        *,
        preview: bool = False,
        strict: bool | None = None,
        boot: bool = False,
        expected_revision: int | None = None,
    ) -> Result:
        """Atomically parse and execute Uypocode. Rolls back completely on stall or preview."""
        self.last_missing_relation = None
        parse_mode = "Strict" if (strict is True or self.mode == "Strict") else self.mode
        parsed = self.parser.parse(source, mode=parse_mode)
        if not parsed.ok or parsed.program is None:
            return Result(
                ok=False,
                stall=parsed.stall.to_uypo_dict() if parsed.stall else UypoStall("Syntax_Error").to_plain(),
                surface=parsed.surface,
                revision=self.revision,
            )
        if not parsed.program.statements:
            return Result(
                ok=False,
                stall=UypoStall("Empty_Program", "Uypocessor", "No statements to execute.").to_plain(),
                surface=parsed.surface,
                revision=self.revision,
            )
        if any(isinstance(s, DictionaryDecl) for s in parsed.program.statements):
            return Result(
                ok=False,
                stall=UypoStall(
                    "Import_Required",
                    "Uypocessor",
                    "Place dictionaries in a mounted folder and load them with Import.",
                ).to_plain(),
                surface=parsed.surface,
                revision=self.revision,
            )

        dirty = True
        try:
            with self.store.write_transaction():
                self._sync()
                if expected_revision is not None and self.revision != expected_revision:
                    dirty = False
                    return Result(
                        ok=False,
                        stall=UypoStall(
                            "Stale_Revision",
                            "Uypocessor",
                            f"Expected revision {expected_revision}, but workspace is at {self.revision}.",
                        ).to_plain(),
                        revision=self.revision,
                    )
                if boot and self.revision:
                    if self.startup != parsed.compiled_source:
                        raise ProjectError("Workspace already initialized from another program.")
                    dirty = False
                    return Result(ok=True, revision=self.revision)

                seed = uuid.uuid5(self._session, f"{self.revision}:{parsed.compiled_source}").hex
                result = self._evaluate(parsed.program, seed, self.max_steps)
                if result.ok and not preview:
                    new_rev = self.store.append(
                        seed=seed,
                        source=parsed.compiled_source,
                        pins=self._pins(),
                        budget=self.max_steps,
                        boot=boot,
                    )
                    self.revision = new_rev
                    if boot:
                        self.startup = parsed.compiled_source
                    dirty = False

            return replace(
                result,
                surface=parsed.surface,
                revision=self.revision,
            )
        finally:
            if dirty:
                self._reset()
                self._sync()

    def preview(self, source: str) -> Result:
        """Evaluate Uypocode without committing state changes."""
        return self.execute(source, preview=True)

    def query(self, expr: str) -> Result:
        """Fast read-only evaluation against live state without touching the journal."""
        self.last_missing_relation = None
        parse_mode = "Strict" if self.mode == "Strict" else self.mode
        parsed = self.parser.parse(expr, mode=parse_mode)
        if not parsed.ok or parsed.program is None:
            return Result(
                ok=False,
                stall=parsed.stall.to_uypo_dict() if parsed.stall else UypoStall("Syntax_Error").to_plain(),
                surface=parsed.surface,
                revision=self.revision,
            )
        if not parsed.program.statements:
            return Result(
                ok=False,
                stall=UypoStall("Empty_Program", "Uypocessor", "No expression to query.").to_plain(),
                surface=parsed.surface,
                revision=self.revision,
            )

        evaluator = self.loader.evaluator
        rollback = evaluator._begin_atomic_snapshot(self.workspace.root_env)
        seed = uuid.uuid5(self._session, f"query:{self.revision}:{parsed.compiled_source}").hex
        try:
            result = self._evaluate(parsed.program, seed, self.max_steps)
            return replace(result, surface=parsed.surface, revision=self.revision)
        finally:
            rollback()

    def _resolve_script_path(self, path: str | Path) -> Path:
        raw = Path(path)
        if raw.is_file():
            return raw.resolve()
        for folder in self.folders:
            candidate = folder / raw
            if candidate.is_file():
                return candidate.resolve()
        raise FileNotFoundError(f"Script not found: {path}")

    def run(self, path: str | Path, *, preview: bool = False) -> Result:
        """Read and atomically execute a `.uypo` file."""
        try:
            resolved = self._resolve_script_path(path)
        except FileNotFoundError as exc:
            return Result(
                ok=False,
                stall=UypoStall("File_Not_Found", "Uypocessor", str(exc)).to_plain(),
                revision=self.revision,
            )
        source = resolved.read_text(encoding="utf-8-sig")
        return self.execute(source, preview=preview, strict=True)

    def undo(self) -> Result:
        """Roll back the most recent non-boot committed submission."""
        self.last_missing_relation = None
        with self.store.write_transaction():
            popped = self.store.pop_last_non_boot()
        if popped is None:
            return Result(
                ok=False,
                stall=UypoStall("Nothing_To_Undo", "Uypocessor", "No user submission to roll back.").to_plain(),
                revision=self.revision,
            )
        self._reset()
        self._sync()
        return Result(
            ok=True,
            value={"undone_revision": popped.seq, "source": popped.source, "revision": self.revision},
            revision=self.revision,
        )

    def snapshot(self, label: str = "") -> dict[str, Any]:
        """Record a named checkpoint at the current committed revision."""
        snap = self.store.save_snapshot(label, self.revision)
        return {
            "snapshot_id": snap.snapshot_id,
            "label": snap.label,
            "revision": snap.revision,
            "created_at": snap.created_at,
        }

    def snapshots(self) -> list[dict[str, Any]]:
        return [
            {
                "snapshot_id": s.snapshot_id,
                "label": s.label,
                "revision": s.revision,
                "created_at": s.created_at,
            }
            for s in self.store.list_snapshots()
        ]

    def restore(self, snapshot_id_or_label: str) -> Result:
        """Rewind the workspace journal to a previously saved snapshot."""
        snap = self.store.get_snapshot(snapshot_id_or_label)
        if snap is None:
            return Result(
                ok=False,
                stall=UypoStall(
                    "Snapshot_Not_Found",
                    "Uypocessor",
                    f"No snapshot found matching {snapshot_id_or_label!r}.",
                ).to_plain(),
                revision=self.revision,
            )
        with self.store.write_transaction():
            removed = self.store.truncate_after(snap.revision)
        self._reset()
        self._sync()
        return Result(
            ok=True,
            value={
                "restored_snapshot": snap.snapshot_id,
                "label": snap.label,
                "revision": self.revision,
                "rolled_back_steps": removed,
            },
            revision=self.revision,
        )

    # ------------------------------------------------------------------
    # Introspection (For Humans, Tools & LLM Agents)
    # ------------------------------------------------------------------

    def list_dicts(self) -> list[dict[str, Any]]:
        """Return metadata for all dictionaries discovered in mounted folders."""
        return [
            {
                "name": desc.name,
                "version": desc.version,
                "language": desc.language,
                "docstring": desc.docstring,
                "exports": list(desc.exports),
                "depends": [
                    f"{d.module_name}@{d.version}" if d.version else d.module_name
                    for d in desc.dependencies
                ],
                "path": str(desc.path),
                "sha256": desc.sha256,
            }
            for _, desc in sorted(self.loader.index.items())
        ]

    def list_scripts(self) -> list[str]:
        """Return non-dictionary `.uypo` scripts discovered across mounted folders."""
        return [str(p) for p in self.loader.scripts]

    def describe_dict(self, name: str, *, version: str | None = None, max_chars: int = 2400) -> str | None:
        """Return compact Uypocode signature projection for one indexed dictionary."""
        return self.loader.describe(name, version=version, max_chars=max_chars)

    def state_summary(self) -> dict[str, Any]:
        """Return a compact JSON summary of current bindings and loaded modules."""
        bindings: dict[str, Any] = {}
        for name, value in self.workspace.root_env.bindings.items():
            if isinstance(value, UypoModule):
                bindings[name] = f"<Module {value.name}@{value.version}>"
            elif isinstance(value, (FunctionDef, StructureDef)):
                bindings[name] = f"<{type(value).__name__} {value.qualified_name}>"
            else:
                bindings[name] = to_plain_data(value)
        return {
            "revision": self.revision,
            "language": self.language,
            "mode": self.mode,
            "folders": [str(f) for f in self.folders],
            "loaded_modules": sorted(f"{m.name}@{m.version}" for m in self.workspace.modules.values()),
            "bindings": bindings,
        }

    def schema(self, *, max_chars: int = 4800) -> str:
        """Project public signatures of loaded modules and live top-level bindings."""
        modules: dict[str, set[str]] = {}
        names: list[str] = []
        for alias, value in self.workspace.root_env.bindings.items():
            if isinstance(value, UypoModule):
                modules[value.name] = set(value.exports)
                names.append(f"{alias} = {value.name}@{value.version}")
            elif isinstance(value, (FunctionDef, StructureDef)) and value.module_name in self.workspace.modules:
                modules.setdefault(value.module_name, set()).add(value.name)
                names.append(f"{alias} = {value.module_name}.{value.name}")
            elif isinstance(value, UypoInstance):
                names.append(f"{alias}: {value.struct_def.qualified_name}")
            else:
                names.append(f"{alias}: {self.loader.evaluator._value_type_name(value)}")

        parts = [", ".join(names) if names else "(empty workspace)"]
        for name, visible in modules.items():
            module = self.workspace.modules[name]
            desc = self.loader.index.get((name, module.version))
            if desc is None:
                continue
            decl = next((s for s in desc.program.statements if isinstance(s, DictionaryDecl)), None)
            if decl is None:
                continue
            items = tuple(
                s
                for s in decl.items
                if (isinstance(s, RelationDecl) and s.target_path[0] in visible)
                or (isinstance(s, (StructureDecl, FunctionDecl)) and s.name in visible)
            )
            attrs = tuple((k, v) for k, v in decl.attrs if k in ("Version", "Requires"))
            public = replace(decl, attrs=attrs, items=items)
            program = replace(desc.program, statements=(public,))
            parts.append(project_module_schemas(program, max_chars=max_chars))
        return "\n".join(parts)[:max_chars]
