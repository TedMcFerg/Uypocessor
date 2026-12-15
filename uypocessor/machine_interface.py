"""Extensive programmatic & JSON stdio Machine Interface for Uypocessor.

Designed for external programs, scripts, agents, and UIs that need full,
structured access to Uypocessor's boot, registry, catalog, scaffolding, and
kernel session capabilities without going through the simplified human boot
menu.

Transport modes:
- Python API: ``with MachineInterface(...) as m: m.status()``
- One-shot JSON stdin/stdout: ``python -m uypocessor --machine``
- Direct CLI action/request: ``python -m uypocessor --machine --action status``
- Persistent NDJSON RPC stream: ``python -m uypocessor --machine --stream``
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any, Sequence, TextIO

from .app_manifest import MANIFEST_FILENAMES, find_manifest_in_dir, load_app_manifest
from .catalog_bridge import CatalogDatabase, execute_catalog_command
from .kernel_engine import (
    DEFAULT_HOME_DIR,
    PROTOCOL_VERSION,
    SUPPORTED_CAPABILITIES,
    KernelHome,
    KernelSession,
    load_kernel_home,
    open_kernel_session,
)
from .llm_provider import LLMProvider
from .processor import Processor
from .registry import (
    KernelProfileInfo,
    UypoEntry,
    WorkspaceEntry,
    discover_kernels,
    discover_uypos,
    discover_workspaces,
    resolve_kernel_manifest,
    scaffold_dictionary,
    scaffold_kernel,
    scaffold_uypo,
)
from .uypo_parser import UypoParser

MACHINE_INTERFACE_VERSION = "1.0.0"

ACTION_SPEC: dict[str, dict[str, Any]] = {
    "ping": {
        "group": "system",
        "description": "Health check and active kernel echo.",
        "params": [],
    },
    "capabilities": {
        "group": "system",
        "description": "Return machine-readable protocol version, supported actions, and kernel capabilities.",
        "params": [],
    },
    "status": {
        "group": "system",
        "description": "Return full boot/runtime status (home, active kernel, LLM config, catalog summary, counts, session state).",
        "params": [],
    },
    "configure": {
        "group": "system",
        "description": "Dynamically update default provider, model, threshold, api_base, workspace, or catalog_dir.",
        "params": ["provider?", "model?", "threshold?", "api_base?", "workspace?", "catalog_dir?"],
    },
    "list_kernels": {
        "group": "kernels",
        "description": "List all discovered kernel profiles with metadata and active flag.",
        "params": [],
    },
    "inspect_kernel": {
        "group": "kernels",
        "description": "Inspect a kernel profile's full manifest, paths, and guardrails.",
        "params": ["kernel?"],
    },
    "switch_kernel": {
        "group": "kernels",
        "description": "Switch the active kernel profile (closes any open session).",
        "params": ["kernel"],
    },
    "list_uypos": {
        "group": "uypos",
        "description": "List discovered runnable Uypos with optional filters.",
        "params": ["kind?", "source_group?", "kernel?", "tag?", "query?"],
    },
    "inspect_uypo": {
        "group": "uypos",
        "description": "Inspect a Uypo by id, title, or file path.",
        "params": ["target|uypo|id|path"],
    },
    "list_workspaces": {
        "group": "workspaces",
        "description": "List saved .db workspaces under the active workspace directory.",
        "params": [],
    },
    "inspect_workspace": {
        "group": "workspaces",
        "description": "Inspect a saved .db workspace read-only (existence, size, tables, revision/history counts).",
        "params": ["workspace|name|path"],
    },
    "list_dicts": {
        "group": "catalog",
        "description": "Discover available .uypo dictionary modules across active dictionary paths.",
        "params": ["dict_paths?", "project?"],
    },
    "catalog": {
        "group": "catalog",
        "description": "Query Dictionary_of_Dictionaries read-only via command string or structured subaction.",
        "params": [
            "command?",
            "subaction?",
            "query?",
            "source?",
            "symbol?",
            "owner?",
            "module?",
            "version?",
            "grants?",
            "active_pins?",
        ],
    },
    "scaffold": {
        "group": "addons",
        "description": "Create and validate a new dictionary, runnable Uypo, or kernel profile.",
        "params": ["kind", "...kind-specific fields"],
    },
    "open_session": {
        "group": "session",
        "description": "Open or initialize a kernel session on an optional target Uypo/world and workspace.",
        "params": ["target|uypo|world|program?", "workspace?", "kernel?", "use_preferred_kernel?", "initialize?"],
    },
    "close_session": {
        "group": "session",
        "description": "Close the currently open kernel session.",
        "params": [],
    },
    "load": {
        "group": "session",
        "description": "Load a .uypo file, World_Manifest.json, world folder, or Uypo id into the session.",
        "params": ["target|uypo|world|program|path", "workspace?", "kernel?"],
    },
    "view": {
        "group": "session",
        "description": "Return the current kernel session view snapshot.",
        "params": ["workspace?", "kernel?"],
    },
    "context": {
        "group": "session",
        "description": "Return the current kernel session context snapshot.",
        "params": ["workspace?", "kernel?"],
    },
    "notes": {
        "group": "session",
        "description": "Return workspace notes (open threads, facts, recent notes).",
        "params": ["limit?", "workspace?", "kernel?"],
    },
    "vocabulary": {
        "group": "session",
        "description": "Return loaded modules, structures, functions, relations, and bindings in the active session.",
        "params": ["workspace?", "kernel?"],
    },
    "preview": {
        "group": "session",
        "description": "Preview an input or expression in the session without committing changes.",
        "params": ["input|inputs", "workspace?", "kernel?"],
    },
    "turn": {
        "group": "session",
        "description": "Execute one or more inputs in the kernel session.",
        "params": ["inputs|input", "auto_multi_turn?", "max_turns?", "workspace?", "kernel?"],
    },
    "goal": {
        "group": "session",
        "description": "Autonomously pursue a multi-turn goal in the kernel session.",
        "params": ["goal", "max_turns?", "workspace?", "kernel?"],
    },
    "eval": {
        "group": "processor",
        "description": "Evaluate Uypocode directly via Processor (Strict, Guided, or Open mode).",
        "params": ["source", "project?", "db?", "mode?", "language?", "guided?", "preview?", "max_steps?", "dict_paths?"],
    },
    "run": {
        "group": "processor",
        "description": "Run a .uypo script file atomically via Processor.",
        "params": ["path", "project?", "db?", "preview?", "max_steps?", "dict_paths?"],
    },
    "schema": {
        "group": "processor",
        "description": "Return the active public schema (from active session vocabulary or Processor).",
        "params": ["project?", "db?", "dict_paths?", "max_chars?"],
    },
    "batch": {
        "group": "system",
        "description": "Execute a sequence of machine requests in order.",
        "params": ["requests", "stop_on_error?"],
    },
    "shutdown": {
        "group": "system",
        "description": "Close any open session and signal termination in persistent NDJSON stream mode.",
        "params": [],
    },
}

_ACTION_ALIASES: dict[str, str] = {
    "help": "capabilities",
    "describe": "capabilities",
    "boot_status": "status",
    "info": "status",
    "kernels": "list_kernels",
    "uypos": "list_uypos",
    "workspaces": "list_workspaces",
    "dicts": "list_dicts",
    "dictionaries": "list_dicts",
    "init": "open_session",
    "launch": "open_session",
    "resume_workspace": "open_session",
    "resume": "open_session",
    "close": "close_session",
    "quit": "shutdown",
    "exit": "shutdown",
}

MACHINE_ONLY_ACTIONS = frozenset({
    "ping",
    "capabilities",
    "help",
    "describe",
    "status",
    "boot_status",
    "info",
    "configure",
    "list_kernels",
    "kernels",
    "inspect_kernel",
    "switch_kernel",
    "list_uypos",
    "uypos",
    "inspect_uypo",
    "list_workspaces",
    "workspaces",
    "inspect_workspace",
    "list_dicts",
    "dicts",
    "dictionaries",
    "catalog",
    "scaffold",
    "open_session",
    "launch",
    "resume_workspace",
    "resume",
    "close_session",
    "close",
    "vocabulary",
    "eval",
    "run",
    "schema",
    "batch",
    "shutdown",
    "quit",
    "exit",
})


class MachineError(Exception):
    """Structured machine-interface error with stable error code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _serialize_kernel(profile: KernelProfileInfo, active_kernel_id: str) -> dict[str, Any]:
    return {
        "id": profile.id,
        "name": profile.name,
        "version": profile.version,
        "description": profile.description,
        "provider": profile.provider,
        "model": profile.model,
        "mode": profile.mode,
        "is_default": profile.is_default,
        "is_active": profile.id.lower() == active_kernel_id.lower(),
        "guardrails": list(profile.guardrails),
        "manifest_path": str(profile.manifest_path),
    }


def _serialize_uypo(entry: UypoEntry) -> dict[str, Any]:
    return {
        "id": entry.id,
        "title": entry.title,
        "kind": entry.kind,
        "path": str(entry.path),
        "rel_path": entry.rel_path,
        "description": entry.description,
        "preferred_kernel": entry.preferred_kernel,
        "tags": list(entry.tags),
        "source_group": entry.source_group,
    }


def _serialize_workspace(entry: WorkspaceEntry) -> dict[str, Any]:
    return {
        "name": entry.name,
        "path": str(entry.path),
        "size_bytes": entry.size_bytes,
        "modified_iso": entry.modified_iso,
    }


def _inspect_sqlite_workspace(ws_path: Path) -> dict[str, Any]:
    """Read-only inspection of a SQLite workspace database."""
    resolved = ws_path.resolve()
    info: dict[str, Any] = {
        "name": resolved.stem,
        "path": str(resolved),
        "exists": resolved.is_file(),
        "size_bytes": 0,
        "tables": [],
        "row_counts": {},
    }
    if not resolved.is_file():
        return info
    stat = resolved.stat()
    info["size_bytes"] = stat.st_size
    try:
        conn = sqlite3.connect(f"file:{resolved.as_posix()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        info["sqlite_error"] = str(exc)
        return info
    try:
        cur = conn.cursor()
        tables = [
            str(row[0])
            for row in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        info["tables"] = tables
        counts: dict[str, int] = {}
        for table in tables:
            safe_table = table.replace('"', '""')
            row = cur.execute(f'SELECT COUNT(*) FROM "{safe_table}"').fetchone()
            counts[table] = int(row[0]) if row else 0
        info["row_counts"] = counts
    except sqlite3.Error as exc:
        info["sqlite_error"] = str(exc)
    finally:
        conn.close()
    return info


def _result_to_dict(result: Any) -> dict[str, Any]:
    payload = asdict(result)
    if getattr(result, "resolution", None) is None:
        payload.pop("resolution", None)
    if getattr(result, "discovery", None) is None:
        payload.pop("discovery", None)
    return payload


class MachineInterface:
    """Stateful programmatic & RPC facade over Uypocessor's boot and kernel layers."""

    def __init__(
        self,
        *,
        home_dir: str | Path | None = None,
        kernel_name: str | None = None,
        catalog_dir: str | Path | None = None,
        workspace: str | Path | None = None,
        provider_name: str | None = None,
        model: str | None = None,
        threshold: float | None = None,
        api_base: str | None = None,
        api_key: str | None = None,
        provider_override: LLMProvider | None = None,
    ) -> None:
        self.home_dir = Path(home_dir).resolve() if home_dir is not None else DEFAULT_HOME_DIR
        self.catalog_dir = Path(catalog_dir).resolve() if catalog_dir is not None else None
        self.home: KernelHome = load_kernel_home(self.home_dir, kernel_name=kernel_name)
        self.kernel_id: str = self.home.kernel_id
        self.catalog: CatalogDatabase = CatalogDatabase.open(
            home_root=self.home.root,
            catalog_dir=self.catalog_dir,
            manifest_paths=self.home.catalog_paths,
        )
        self.default_workspace: Path | None = Path(workspace).resolve() if workspace is not None else None
        self.provider_name: str | None = provider_name
        self.model: str | None = model
        self.threshold: float | None = threshold
        self.api_base: str | None = api_base
        self.api_key: str | None = api_key
        self.provider_override: LLMProvider | None = provider_override

        self._session: KernelSession | None = None
        self._session_cm: Any = None
        self._active_target: Path | None = None
        self._active_workspace: Path | None = None
        self._shutdown_requested: bool = False

    def __enter__(self) -> "MachineInterface":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close_session()

    @property
    def session_open(self) -> bool:
        return self._session is not None

    @property
    def shutdown_requested(self) -> bool:
        return self._shutdown_requested

    def _effective_provider(self) -> str:
        return str(self.provider_name or self.home.default_provider)

    def _effective_model(self) -> str | None:
        if self._effective_provider().lower() == "none":
            return None
        return self.model if self.model is not None else self.home.default_model

    def _effective_threshold(self) -> float:
        return float(self.threshold if self.threshold is not None else self.home.confidence_threshold)

    def _reload_home(self, kernel_name: str | None = None) -> None:
        target = kernel_name if kernel_name is not None else self.kernel_id
        try:
            self.home = load_kernel_home(self.home_dir, kernel_name=target)
        except ValueError as exc:
            raise MachineError("Not_Found", str(exc)) from exc
        self.kernel_id = self.home.kernel_id
        self.catalog = CatalogDatabase.open(
            home_root=self.home.root,
            catalog_dir=self.catalog_dir,
            manifest_paths=self.home.catalog_paths,
        )

    def _resolve_uypo_target(self, target_ref: str | Path) -> tuple[Path, UypoEntry | None]:
        raw = str(target_ref).strip().strip('"').strip("'")
        if not raw:
            raise MachineError("Validation_Error", "Target Uypo identifier or path cannot be empty.")
        uypos = discover_uypos(self.home.root, uypos_dir=self.home.uypos_dir)
        low = raw.lower()
        for entry in uypos:
            if (
                entry.id.lower() == low
                or entry.title.lower() == low
                or entry.rel_path.lower() == low.replace("\\", "/")
            ):
                return entry.path, entry
        cand = Path(raw)
        if not cand.is_absolute():
            cand = (self.home.root / cand).resolve()
        else:
            cand = cand.resolve()
        if not cand.exists():
            raise MachineError("Not_Found", f"Uypo target not found: {target_ref}")
        for entry in uypos:
            if entry.path.resolve() == cand:
                return cand, entry
        return cand, None

    def _resolve_workspace_path(self, workspace_ref: str | Path | None) -> Path | None:
        if workspace_ref is None:
            return self.default_workspace
        raw = str(workspace_ref).strip().strip('"').strip("'")
        if not raw:
            return self.default_workspace
        if raw == ":memory:":
            return None
        cand = Path(raw)
        if cand.is_absolute():
            return cand.resolve()
        # Check relative to home root first if it contains a path separator, else workspace_dir
        if "/" in raw or "\\" in raw:
            ws_path = (self.home.root / cand).resolve()
        else:
            ws_path = (self.home.workspace_dir / cand).resolve()
        if ws_path.suffix.lower() != ".db":
            ws_path = ws_path.with_suffix(".db")
        return ws_path

    def _ensure_session(
        self,
        *,
        workspace: str | Path | None = None,
        kernel: str | None = None,
    ) -> KernelSession:
        if self._session is not None:
            if kernel and kernel.lower() != self._session.home.kernel_id.lower():
                self.close_session()
            elif workspace is not None:
                req_ws = self._resolve_workspace_path(workspace)
                if req_ws != self._active_workspace:
                    self.close_session()
        if self._session is None:
            self.open_session(target=None, workspace=workspace, kernel=kernel, initialize=False)
        assert self._session is not None
        return self._session

    # ------------------------------------------------------------------
    # System / Discovery / Configuration
    # ------------------------------------------------------------------

    def ping(self) -> dict[str, Any]:
        return {
            "pong": True,
            "protocol_version": PROTOCOL_VERSION,
            "interface_version": MACHINE_INTERFACE_VERSION,
            "kernel": self.kernel_id,
            "session_open": self.session_open,
        }

    def capabilities(self) -> dict[str, Any]:
        return {
            "protocol_version": PROTOCOL_VERSION,
            "interface": "machine",
            "interface_version": MACHINE_INTERFACE_VERSION,
            "transports": ["python_api", "stdio_json", "stdio_ndjson", "external_cli"],
            "kernel_capabilities": sorted(SUPPORTED_CAPABILITIES),
            "actions": ACTION_SPEC,
            "aliases": _ACTION_ALIASES,
        }

    def status(self) -> dict[str, Any]:
        kernels = discover_kernels(self.home.root)
        uypos = discover_uypos(self.home.root, uypos_dir=self.home.uypos_dir)
        workspaces = discover_workspaces(self.home.workspace_dir)
        mode = str((self.home.manifest.get("pipeline") or {}).get("mode") or "hybrid_option_c")
        session_info: dict[str, Any] = {
            "open": self.session_open,
            "workspace": str(self._active_workspace) if self._active_workspace else None,
            "target": str(self._active_target) if self._active_target else None,
            "revision": self._session.revision if self._session is not None else None,
        }
        if self._session is not None:
            try:
                view = self._session.view()
                session_info["world"] = view.get("World")
                session_info["status"] = view.get("Status")
            except Exception:
                pass
        manifest_candidate = self.home.kernel_dir / "kernel_manifest.json"
        if manifest_candidate.is_file():
            manifest_path_str = str(manifest_candidate.resolve())
        else:
            try:
                manifest_path_str = str(resolve_kernel_manifest(self.home.root, self.home.kernel_id))
            except ValueError:
                manifest_path_str = str(self.home.kernel_dir)
        return {
            "protocol_version": PROTOCOL_VERSION,
            "interface_version": MACHINE_INTERFACE_VERSION,
            "home_dir": str(self.home.root),
            "kernel": {
                "id": self.home.kernel_id,
                "name": self.home.kernel_name,
                "version": str(self.home.manifest.get("kernel_version") or "0.1.0"),
                "mode": mode,
                "kernel_dir": str(self.home.kernel_dir),
                "manifest_path": manifest_path_str,
                "guardrails": list(self.home.guardrails),
            },
            "llm": {
                "provider": self._effective_provider(),
                "model": self._effective_model(),
                "threshold": self._effective_threshold(),
                "api_base": self.api_base,
            },
            "catalog": self.catalog.summary(),
            "counts": {
                "kernels": len(kernels),
                "uypos": len(uypos),
                "workspaces": len(workspaces),
            },
            "default_workspace": str(self.default_workspace) if self.default_workspace else str(self.home.default_workspace),
            "session": session_info,
        }

    def configure(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        threshold: float | None = None,
        api_base: str | None = None,
        workspace: str | Path | None = None,
        catalog_dir: str | Path | None = None,
        clear_model: bool = False,
        clear_workspace: bool = False,
    ) -> dict[str, Any]:
        if threshold is not None:
            val = float(threshold)
            if not (0.0 <= val <= 1.0):
                raise MachineError("Validation_Error", "threshold must be between 0.0 and 1.0.")
            self.threshold = val
        if provider is not None:
            self.provider_name = str(provider).strip() or None
        if clear_model:
            self.model = None
        elif model is not None:
            self.model = str(model).strip() or None
        if api_base is not None:
            self.api_base = str(api_base).strip() or None
        if clear_workspace:
            self.default_workspace = None
        elif workspace is not None:
            self.default_workspace = self._resolve_workspace_path(workspace)
        if catalog_dir is not None:
            self.catalog_dir = Path(catalog_dir).resolve()
            self.catalog = CatalogDatabase.open(
                home_root=self.home.root,
                catalog_dir=self.catalog_dir,
                manifest_paths=self.home.catalog_paths,
            )
        return {
            "llm": {
                "provider": self._effective_provider(),
                "model": self._effective_model(),
                "threshold": self._effective_threshold(),
                "api_base": self.api_base,
            },
            "default_workspace": str(self.default_workspace) if self.default_workspace else None,
            "catalog": self.catalog.summary(),
        }

    # ------------------------------------------------------------------
    # Kernels
    # ------------------------------------------------------------------

    def list_kernels(self) -> list[dict[str, Any]]:
        return [_serialize_kernel(k, self.kernel_id) for k in discover_kernels(self.home.root)]

    def inspect_kernel(self, kernel_name: str | None = None) -> dict[str, Any]:
        target = kernel_name or self.kernel_id
        try:
            manifest_path = resolve_kernel_manifest(self.home.root, target)
            kh = load_kernel_home(self.home.root, kernel_name=target)
        except ValueError as exc:
            raise MachineError("Not_Found", str(exc)) from exc
        return {
            "id": kh.kernel_id,
            "name": kh.kernel_name,
            "version": str(kh.manifest.get("kernel_version") or "0.1.0"),
            "is_active": kh.kernel_id.lower() == self.kernel_id.lower(),
            "kernel_dir": str(kh.kernel_dir),
            "manifest_path": str(manifest_path),
            "kernel_module_path": str(kh.kernel_module_path) if kh.kernel_module_path else None,
            "dictionary_paths": [str(p) for p in kh.dictionary_paths],
            "catalog_paths": list(kh.catalog_paths),
            "uypos_dir": str(kh.uypos_dir) if kh.uypos_dir else None,
            "workspace_dir": str(kh.workspace_dir),
            "default_workspace": str(kh.default_workspace),
            "guardrails": list(kh.guardrails),
            "manifest": kh.manifest,
        }

    def switch_kernel(self, kernel_name: str) -> dict[str, Any]:
        if not kernel_name or not str(kernel_name).strip():
            raise MachineError("Validation_Error", "Action 'switch_kernel' requires a non-empty 'kernel' field.")
        previous = self.kernel_id
        was_open = self.session_open
        if was_open:
            self.close_session()
        self._reload_home(str(kernel_name).strip())
        return {
            "previous_kernel": previous,
            "active_kernel": self.kernel_id,
            "session_closed": was_open,
            "kernel": self.inspect_kernel(self.kernel_id),
        }

    # ------------------------------------------------------------------
    # Uypos
    # ------------------------------------------------------------------

    def list_uypos(
        self,
        *,
        kind: str | None = None,
        source_group: str | None = None,
        kernel: str | None = None,
        tag: str | None = None,
        query: str | None = None,
    ) -> list[dict[str, Any]]:
        entries = discover_uypos(self.home.root, uypos_dir=self.home.uypos_dir)
        out: list[dict[str, Any]] = []
        q_low = query.strip().lower() if query else None
        kind_low = kind.strip().lower() if kind else None
        group_low = source_group.strip().lower() if source_group else None
        kern_low = kernel.strip().lower() if kernel else None
        tag_low = tag.strip().lower() if tag else None
        for entry in entries:
            if kind_low and entry.kind.lower() != kind_low:
                continue
            if group_low and entry.source_group.lower() != group_low:
                continue
            if kern_low and (entry.preferred_kernel or "").lower() != kern_low:
                continue
            if tag_low and tag_low not in {t.lower() for t in entry.tags}:
                continue
            if q_low:
                hay = " ".join([
                    entry.id,
                    entry.title,
                    entry.description,
                    entry.rel_path,
                    " ".join(entry.tags),
                ]).lower()
                if q_low not in hay:
                    continue
            out.append(_serialize_uypo(entry))
        return out

    def inspect_uypo(self, target: str | Path) -> dict[str, Any]:
        path, entry = self._resolve_uypo_target(target)
        manifest_file = (
            path
            if path.is_file() and path.name in MANIFEST_FILENAMES
            else (find_manifest_in_dir(path) if path.is_dir() else None)
        )
        parsed_manifest = None
        if manifest_file is not None:
            try:
                parsed_manifest = load_app_manifest(manifest_file)
            except ValueError:
                parsed_manifest = None
        details: dict[str, Any] = _serialize_uypo(entry) if entry is not None else {
            "id": parsed_manifest.id if parsed_manifest else None,
            "title": parsed_manifest.name if parsed_manifest else path.stem,
            "kind": parsed_manifest.kind if parsed_manifest else (
                "world" if path.name == "World_Manifest.json" else ("project" if path.is_dir() else "script")
            ),
            "path": str(path),
            "rel_path": str(path),
            "description": parsed_manifest.description if parsed_manifest else "",
            "preferred_kernel": parsed_manifest.kernel.profile if parsed_manifest else None,
            "tags": list(parsed_manifest.tags) if parsed_manifest else [],
            "source_group": "external",
        }
        if parsed_manifest is not None:
            details["manifest"] = parsed_manifest.to_dict()
        details["is_dir"] = path.is_dir()
        details["is_file"] = path.is_file()
        if path.is_file():
            details["size_bytes"] = path.stat().st_size
        return details

    # ------------------------------------------------------------------
    # Workspaces
    # ------------------------------------------------------------------

    def list_workspaces(self) -> list[dict[str, Any]]:
        return [_serialize_workspace(w) for w in discover_workspaces(self.home.workspace_dir)]

    def inspect_workspace(self, workspace: str | Path) -> dict[str, Any]:
        ws_path = self._resolve_workspace_path(workspace)
        if ws_path is None:
            raise MachineError("Validation_Error", "Cannot inspect ':memory:' workspace.")
        return _inspect_sqlite_workspace(ws_path)

    # ------------------------------------------------------------------
    # Dictionaries & Catalog DB
    # ------------------------------------------------------------------

    def list_dicts(
        self,
        *,
        dict_paths: Sequence[str | Path] | None = None,
        project: str | Path | None = None,
    ) -> list[dict[str, Any]]:
        roots: list[Path] = list(self.home.dictionary_paths)
        if dict_paths:
            for item in dict_paths:
                p = Path(item)
                roots.append(p.resolve() if p.is_absolute() else (self.home.root / p).resolve())
        if project is not None:
            proj = Path(project)
            proj = proj.resolve() if proj.is_absolute() else (self.home.root / proj).resolve()
            if not proj.is_dir():
                raise MachineError("Not_Found", f"Missing project directory: {proj}")
            local = proj / "dictionaries"
            if local.is_dir():
                roots.append(local)
        with Processor(dictionary_paths=roots) as proc:
            return proc.catalog()

    def catalog_query(
        self,
        command: str | None = None,
        *,
        subaction: str | None = None,
        query: str | None = None,
        source: str | None = None,
        symbol: str | None = None,
        owner: str | None = None,
        module: str | None = None,
        version: str | None = None,
        grants: Sequence[str] = (),
        active_pins: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        pins: list[str]
        if active_pins is not None:
            pins = [str(p) for p in active_pins]
        elif self._session is not None:
            pins = [
                f"{mod.name}@{mod.version}"
                for mod in self._session.evaluator.workspace.modules.values()
            ]
        else:
            pins = []

        try:
            if command is not None and str(command).strip():
                cat_action, data = execute_catalog_command(self.catalog, str(command), active_pins=pins)
                return {"subaction": cat_action, "result": data}

            sub = (subaction or "status").strip().lower()
            if sub == "status":
                return {"subaction": "status", "result": self.catalog.summary()}
            if sub == "help":
                _, text = execute_catalog_command(self.catalog, "help")
                return {"subaction": "help", "result": text}
            if not self.catalog.available:
                raise MachineError(
                    "Catalog_Error",
                    "Dictionary of Dictionaries is not available. Place it in ./catalog/ or set UYPOCESSOR_CATALOG_DIR.",
                )
            if sub == "folder":
                return {"subaction": "folder", "result": self.catalog.folder()}
            if sub == "modules":
                return {"subaction": "modules", "result": self.catalog.modules()}
            if sub in ("refs", "references"):
                return {"subaction": "references", "result": self.catalog.references()}
            if sub == "search":
                if not query:
                    raise MachineError("Validation_Error", "Catalog 'search' requires 'query'.")
                return {"subaction": "search", "result": self.catalog.search(str(query))}
            if sub == "locate":
                if not query:
                    raise MachineError("Validation_Error", "Catalog 'locate' requires 'query'.")
                return {"subaction": "locate", "result": self.catalog.locate(str(query), source=source)}
            if sub == "providers":
                if not symbol:
                    raise MachineError("Validation_Error", "Catalog 'providers' requires 'symbol'.")
                return {"subaction": "providers", "result": self.catalog.providers(str(symbol))}
            if sub in ("ops", "operations"):
                if not symbol:
                    raise MachineError("Validation_Error", "Catalog 'operations' requires 'symbol'.")
                return {"subaction": "operations", "result": self.catalog.operations(str(symbol), owner=owner)}
            if sub == "versions":
                mod_name = module or query
                if not mod_name:
                    raise MachineError("Validation_Error", "Catalog 'versions' requires 'module'.")
                return {"subaction": "versions", "result": self.catalog.versions(str(mod_name))}
            if sub == "preview":
                mod_name = module or query
                if not mod_name:
                    raise MachineError("Validation_Error", "Catalog 'preview' requires 'module'.")
                return {
                    "subaction": "preview",
                    "result": self.catalog.preview(str(mod_name), pin=version, grants=grants, active=pins),
                }
            raise MachineError("Validation_Error", f"Unknown catalog subaction: {sub!r}")
        except MachineError:
            raise
        except Exception as exc:
            raise MachineError("Catalog_Error", str(exc)) from exc

    # ------------------------------------------------------------------
    # Scaffolding / Add-ons
    # ------------------------------------------------------------------

    def scaffold(self, kind: str, **kwargs: Any) -> dict[str, Any]:
        clean_kind = str(kind or "").strip().lower()
        try:
            if clean_kind in ("dictionary", "dict"):
                name = str(kwargs.get("name") or "").strip()
                if not name:
                    raise MachineError("Validation_Error", "Scaffold 'dictionary' requires 'name'.")
                created = scaffold_dictionary(
                    self.home.root,
                    name,
                    category=str(kwargs.get("category") or "modeling"),
                    summary=str(kwargs.get("summary") or ""),
                    version=str(kwargs.get("version") or "0.1.0"),
                )
                UypoParser().parse(created.read_text(encoding="utf-8"))
                return {"kind": "dictionary", "path": str(created), "parsed": True}
            if clean_kind in ("uypo", "script", "app"):
                slug = str(kwargs.get("slug") or kwargs.get("name") or "").strip()
                if not slug:
                    raise MachineError("Validation_Error", "Scaffold 'uypo' requires 'slug'.")
                created = scaffold_uypo(
                    self.home.root,
                    slug,
                    title=str(kwargs.get("title") or ""),
                    description=str(kwargs.get("description") or ""),
                    preferred_kernel=str(kwargs.get("preferred_kernel") or self.kernel_id),
                )
                UypoParser().parse(created.read_text(encoding="utf-8"))
                return {"kind": "uypo", "path": str(created), "parsed": True}
            if clean_kind == "kernel":
                kid = str(kwargs.get("kernel_id") or kwargs.get("id") or "").strip()
                if not kid:
                    raise MachineError("Validation_Error", "Scaffold 'kernel' requires 'kernel_id'.")
                prov = str(kwargs.get("provider") or "none").strip()
                mod = kwargs.get("model")
                if prov.lower() == "none":
                    mod = None
                elif mod is None:
                    mod = "ornith-1.5:9b"
                created = scaffold_kernel(
                    self.home.root,
                    kid,
                    name=str(kwargs.get("name") or ""),
                    description=str(kwargs.get("description") or ""),
                    provider=prov,
                    model=mod,
                    mode=str(kwargs.get("mode") or "hybrid_option_c"),
                )
                return {"kind": "kernel", "path": str(created), "kernel_id": kid}
        except MachineError:
            raise
        except (OSError, ValueError) as exc:
            raise MachineError("Validation_Error", str(exc)) from exc
        raise MachineError(
            "Validation_Error",
            f"Unknown scaffold kind {kind!r}. Expected one of: dictionary, uypo, kernel.",
        )

    # ------------------------------------------------------------------
    # Kernel Sessions
    # ------------------------------------------------------------------

    def open_session(
        self,
        *,
        target: str | Path | None = None,
        workspace: str | Path | None = None,
        kernel: str | None = None,
        use_preferred_kernel: bool = False,
        initialize: bool = True,
    ) -> dict[str, Any]:
        self.close_session()
        target_path: Path | None = None
        entry: UypoEntry | None = None
        if target is not None and str(target).strip():
            target_path, entry = self._resolve_uypo_target(target)

        chosen_kernel = kernel
        if not chosen_kernel and use_preferred_kernel and entry and entry.preferred_kernel:
            chosen_kernel = entry.preferred_kernel
        chosen_kernel = chosen_kernel or self.kernel_id

        ws_path = self._resolve_workspace_path(workspace)
        try:
            cm = open_kernel_session(
                home_dir=self.home_dir,
                kernel_name=chosen_kernel,
                target=target_path,
                workspace=ws_path,
                provider=self.provider_override,
                provider_name=self.provider_name,
                model=self.model,
                threshold=self.threshold,
                api_base=self.api_base,
                api_key=self.api_key,
            )
            session = cm.__enter__()
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            raise MachineError("Session_Error", str(exc)) from exc

        self._session_cm = cm
        self._session = session
        self._active_target = target_path
        self._active_workspace = ws_path
        if chosen_kernel.lower() != self.kernel_id.lower():
            self._reload_home(chosen_kernel)

        view = session.initialize() if initialize else session.view()
        return {
            "protocol_version": PROTOCOL_VERSION,
            "kernel": session.home.kernel_id,
            "workspace": str(ws_path) if ws_path else ":memory:",
            "target": str(target_path) if target_path else None,
            "revision": session.revision,
            "notes": session.open_notes(),
            "view": view,
        }

    def close_session(self) -> dict[str, Any]:
        was_open = self._session is not None
        if self._session_cm is not None:
            try:
                self._session_cm.__exit__(None, None, None)
            finally:
                self._session_cm = None
                self._session = None
                self._active_target = None
                self._active_workspace = None
        elif self._session is not None:
            try:
                self._session.close()
            finally:
                self._session = None
                self._active_target = None
                self._active_workspace = None
        return {"closed": was_open}

    def load_program(
        self,
        target: str | Path,
        *,
        workspace: str | Path | None = None,
        kernel: str | None = None,
    ) -> dict[str, Any]:
        target_path, _ = self._resolve_uypo_target(target)
        session = self._ensure_session(workspace=workspace, kernel=kernel)
        try:
            view = session.load_program(target_path)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            raise MachineError("Session_Error", str(exc)) from exc
        self._active_target = target_path
        return {
            "protocol_version": PROTOCOL_VERSION,
            "target": str(target_path),
            "revision": session.revision,
            "notes": session.open_notes(),
            "view": view,
        }

    def view(self, *, workspace: str | Path | None = None, kernel: str | None = None) -> dict[str, Any]:
        session = self._ensure_session(workspace=workspace, kernel=kernel)
        return {"revision": session.revision, "view": session.view()}

    def context(self, *, workspace: str | Path | None = None, kernel: str | None = None) -> dict[str, Any]:
        session = self._ensure_session(workspace=workspace, kernel=kernel)
        return session.context()

    def notes(
        self,
        *,
        limit: int = 12,
        workspace: str | Path | None = None,
        kernel: str | None = None,
    ) -> dict[str, Any]:
        session = self._ensure_session(workspace=workspace, kernel=kernel)
        return {"notes": session.notes(int(limit))}

    def vocabulary(self, *, workspace: str | Path | None = None, kernel: str | None = None) -> dict[str, Any]:
        session = self._ensure_session(workspace=workspace, kernel=kernel)
        return session.vocabulary_snapshot()

    def preview(
        self,
        text: str,
        *,
        workspace: str | Path | None = None,
        kernel: str | None = None,
    ) -> dict[str, Any]:
        if not str(text).strip():
            raise MachineError("Validation_Error", "Action 'preview' requires non-empty input.")
        session = self._ensure_session(workspace=workspace, kernel=kernel)
        return session.preview(str(text))

    def turn(
        self,
        inputs: Sequence[str],
        *,
        auto_multi_turn: bool = False,
        max_turns: int = 5,
        workspace: str | Path | None = None,
        kernel: str | None = None,
    ) -> dict[str, Any]:
        cleaned = [str(item) for item in inputs if str(item).strip()]
        if not cleaned:
            raise MachineError("Validation_Error", "Action 'turn' requires a non-empty 'inputs' list or 'input' string.")
        session = self._ensure_session(workspace=workspace, kernel=kernel)
        if auto_multi_turn:
            out = session.run_turn(cleaned, auto_multi_turn=True, max_turns=int(max_turns))
        else:
            out = session.turn(cleaned)
        out.setdefault("protocol_version", PROTOCOL_VERSION)
        return out

    def pursue_goal(
        self,
        goal: str,
        *,
        max_turns: int = 6,
        workspace: str | Path | None = None,
        kernel: str | None = None,
    ) -> dict[str, Any]:
        goal_text = str(goal or "").strip()
        if not goal_text:
            raise MachineError("Validation_Error", "Action 'goal' requires a non-empty 'goal' string.")
        session = self._ensure_session(workspace=workspace, kernel=kernel)
        out = session.pursue_goal(goal_text, max_turns=int(max_turns))
        out.setdefault("protocol_version", PROTOCOL_VERSION)
        return out

    # ------------------------------------------------------------------
    # Direct Processor Evaluation (Strict / Guided / Open)
    # ------------------------------------------------------------------

    def _resolve_processor_dict_paths(self, dict_paths: Sequence[str | Path] | None = None) -> list[Path]:
        roots = list(self.home.dictionary_paths)
        if dict_paths:
            for item in dict_paths:
                p = Path(item)
                roots.append(p.resolve() if p.is_absolute() else (self.home.root / p).resolve())
        return roots

    def eval_source(
        self,
        source: str,
        *,
        project: str | Path | None = None,
        db: str | None = ":memory:",
        mode: str = "Strict",
        language: str = "7.0",
        guided: bool = False,
        preview: bool = False,
        max_steps: int = 50000,
        dict_paths: Sequence[str | Path] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(source, str) or not source.strip():
            raise MachineError("Validation_Error", "Action 'eval' requires a non-empty 'source' string.")
        proj_path = None
        if project is not None:
            p = Path(project)
            proj_path = p.resolve() if p.is_absolute() else (self.home.root / p).resolve()
        roots = self._resolve_processor_dict_paths(dict_paths)
        try:
            with Processor(
                proj_path,
                db=db,
                dictionary_paths=roots,
                max_steps=int(max_steps),
                language=str(language),
                mode=str(mode),
            ) as proc:
                res = proc.execute(source, guided=bool(guided or mode == "Guided"), preview=bool(preview))
                return _result_to_dict(res)
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise MachineError("Runtime_Error", str(exc)) from exc

    def run_file(
        self,
        path: str | Path,
        *,
        project: str | Path | None = None,
        db: str | None = ":memory:",
        preview: bool = False,
        max_steps: int = 50000,
        dict_paths: Sequence[str | Path] | None = None,
    ) -> dict[str, Any]:
        if not str(path or "").strip():
            raise MachineError("Validation_Error", "Action 'run' requires a non-empty 'path'.")
        proj_path = None
        if project is not None:
            p = Path(project)
            proj_path = p.resolve() if p.is_absolute() else (self.home.root / p).resolve()
        target = Path(path)
        if proj_path is None and not target.is_absolute():
            target = (self.home.root / target).resolve()
        roots = self._resolve_processor_dict_paths(dict_paths)
        try:
            with Processor(
                proj_path,
                db=db,
                dictionary_paths=roots,
                max_steps=int(max_steps),
            ) as proc:
                res = proc.run(target, preview=bool(preview))
                return _result_to_dict(res)
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise MachineError("Runtime_Error", str(exc)) from exc

    def schema(
        self,
        *,
        project: str | Path | None = None,
        db: str | None = ":memory:",
        dict_paths: Sequence[str | Path] | None = None,
        max_chars: int = 12000,
    ) -> dict[str, Any]:
        if project is None and not dict_paths and self._session is not None:
            return {
                "source": "active_session",
                "revision": self._session.revision,
                "vocabulary": self._session.vocabulary_snapshot(),
            }
        proj_path = None
        if project is not None:
            p = Path(project)
            proj_path = p.resolve() if p.is_absolute() else (self.home.root / p).resolve()
        roots = self._resolve_processor_dict_paths(dict_paths)
        try:
            with Processor(proj_path, db=db, dictionary_paths=roots) as proc:
                return {
                    "source": "processor",
                    "revision": proc.revision,
                    "schema": proc.schema(max_chars=int(max_chars)),
                }
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise MachineError("Runtime_Error", str(exc)) from exc

    # ------------------------------------------------------------------
    # Envelope Dispatch
    # ------------------------------------------------------------------

    def dispatch_batch(
        self,
        requests: Sequence[dict[str, Any]],
        *,
        stop_on_error: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(requests, (list, tuple)):
            raise MachineError("Validation_Error", "Action 'batch' requires a 'requests' list.")
        results: list[dict[str, Any]] = []
        all_ok = True
        for item in requests:
            resp = self.dispatch(item)
            results.append(resp)
            if not resp.get("ok"):
                all_ok = False
                if stop_on_error:
                    break
            if self._shutdown_requested:
                break
        return {
            "all_ok": all_ok,
            "count": len(results),
            "results": results,
        }

    def _envelope_ok(self, action: str, data: Any, req_id: Any = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "protocol_version": PROTOCOL_VERSION,
            "interface": "machine",
            "interface_version": MACHINE_INTERFACE_VERSION,
            "ok": True,
            "action": action,
            "data": data,
        }
        if req_id is not None:
            out["id"] = req_id
        return out

    def _envelope_err(self, action: str, code: str, message: str, req_id: Any = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "protocol_version": PROTOCOL_VERSION,
            "interface": "machine",
            "interface_version": MACHINE_INTERFACE_VERSION,
            "ok": False,
            "action": action,
            "error": {"code": code, "message": message},
        }
        if req_id is not None:
            out["id"] = req_id
        return out

    def dispatch(self, request: Any) -> dict[str, Any]:
        """Execute one machine request dict and return a structured JSON response envelope."""
        if not isinstance(request, dict):
            return self._envelope_err("", "Invalid_Request", "Machine request must be a JSON object.")

        req_id = request.get("id")
        raw_action = str(request.get("action") or "").strip().lower()
        if not raw_action:
            return self._envelope_err("", "Invalid_Request", "Missing required 'action' field.", req_id=req_id)

        action = _ACTION_ALIASES.get(raw_action, raw_action)

        # Allow per-request params either at top-level or nested under "params"
        params = request.get("params") if isinstance(request.get("params"), dict) else {}

        def _get(*keys: str, default: Any = None) -> Any:
            for k in keys:
                if k in request and request[k] is not None:
                    return request[k]
                if k in params and params[k] is not None:
                    return params[k]
            return default

        try:
            if action == "ping":
                return self._envelope_ok(action, self.ping(), req_id=req_id)
            if action == "capabilities":
                return self._envelope_ok(action, self.capabilities(), req_id=req_id)
            if action == "status":
                return self._envelope_ok(action, self.status(), req_id=req_id)
            if action == "configure":
                data = self.configure(
                    provider=_get("provider"),
                    model=_get("model"),
                    threshold=_get("threshold"),
                    api_base=_get("api_base"),
                    workspace=_get("workspace"),
                    catalog_dir=_get("catalog_dir"),
                    clear_model=bool(_get("clear_model", default=False)),
                    clear_workspace=bool(_get("clear_workspace", default=False)),
                )
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "list_kernels":
                return self._envelope_ok(action, self.list_kernels(), req_id=req_id)
            if action == "inspect_kernel":
                return self._envelope_ok(action, self.inspect_kernel(_get("kernel", "kernel_id")), req_id=req_id)
            if action == "switch_kernel":
                return self._envelope_ok(action, self.switch_kernel(_get("kernel", "kernel_id", default="")), req_id=req_id)
            if action == "list_uypos":
                data = self.list_uypos(
                    kind=_get("kind"),
                    source_group=_get("source_group"),
                    kernel=_get("kernel"),
                    tag=_get("tag"),
                    query=_get("query"),
                )
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "inspect_uypo":
                target = _get("target", "uypo", "id", "path", "world", "program")
                if not target:
                    raise MachineError("Validation_Error", "Action 'inspect_uypo' requires 'target', 'uypo', 'id', or 'path'.")
                return self._envelope_ok(action, self.inspect_uypo(target), req_id=req_id)
            if action == "list_workspaces":
                return self._envelope_ok(action, self.list_workspaces(), req_id=req_id)
            if action == "inspect_workspace":
                ws = _get("workspace", "name", "path")
                if not ws:
                    raise MachineError("Validation_Error", "Action 'inspect_workspace' requires 'workspace', 'name', or 'path'.")
                return self._envelope_ok(action, self.inspect_workspace(ws), req_id=req_id)
            if action == "list_dicts":
                data = self.list_dicts(dict_paths=_get("dict_paths"), project=_get("project"))
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "catalog":
                data = self.catalog_query(
                    command=_get("command"),
                    subaction=_get("subaction", "op"),
                    query=_get("query"),
                    source=_get("source"),
                    symbol=_get("symbol"),
                    owner=_get("owner"),
                    module=_get("module"),
                    version=_get("version", "pin"),
                    grants=_get("grants", default=()),
                    active_pins=_get("active_pins"),
                )
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "scaffold":
                kind = _get("kind", "type")
                if not kind:
                    raise MachineError("Validation_Error", "Action 'scaffold' requires 'kind' (dictionary, uypo, or kernel).")
                merged = dict(params)
                for k, v in request.items():
                    if k not in ("action", "id", "params", "kind", "type"):
                        merged[k] = v
                return self._envelope_ok(action, self.scaffold(kind, **merged), req_id=req_id)
            if action == "open_session":
                data = self.open_session(
                    target=_get("target", "uypo", "world", "program", "path"),
                    workspace=_get("workspace", "save"),
                    kernel=_get("kernel"),
                    use_preferred_kernel=bool(_get("use_preferred_kernel", default=False)),
                    initialize=bool(_get("initialize", default=True)),
                )
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "close_session":
                return self._envelope_ok(action, self.close_session(), req_id=req_id)
            if action == "load":
                target = _get("target", "uypo", "world", "program", "path")
                if not target:
                    raise MachineError("Validation_Error", "Action 'load' requires 'target', 'uypo', 'world', 'program', or 'path'.")
                data = self.load_program(target, workspace=_get("workspace"), kernel=_get("kernel"))
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "view":
                return self._envelope_ok(action, self.view(workspace=_get("workspace"), kernel=_get("kernel")), req_id=req_id)
            if action == "context":
                return self._envelope_ok(action, self.context(workspace=_get("workspace"), kernel=_get("kernel")), req_id=req_id)
            if action == "notes":
                data = self.notes(
                    limit=int(_get("limit", default=12)),
                    workspace=_get("workspace"),
                    kernel=_get("kernel"),
                )
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "vocabulary":
                return self._envelope_ok(action, self.vocabulary(workspace=_get("workspace"), kernel=_get("kernel")), req_id=req_id)
            if action == "preview":
                inp = _get("input")
                if inp is None:
                    inputs = _get("inputs")
                    if isinstance(inputs, list) and inputs:
                        inp = inputs[0]
                if inp is None:
                    raise MachineError("Validation_Error", "Action 'preview' requires 'input' or non-empty 'inputs'.")
                return self._envelope_ok(
                    action,
                    self.preview(str(inp), workspace=_get("workspace"), kernel=_get("kernel")),
                    req_id=req_id,
                )
            if action == "turn":
                inputs = _get("inputs")
                if inputs is None:
                    single = _get("input")
                    inputs = [single] if single is not None else []
                if not isinstance(inputs, list):
                    raise MachineError("Validation_Error", "'inputs' must be a list of strings.")
                data = self.turn(
                    inputs,
                    auto_multi_turn=bool(_get("auto_multi_turn", default=False)),
                    max_turns=int(_get("max_turns", default=5)),
                    workspace=_get("workspace"),
                    kernel=_get("kernel"),
                )
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "goal":
                data = self.pursue_goal(
                    _get("goal", default=""),
                    max_turns=int(_get("max_turns", default=6)),
                    workspace=_get("workspace"),
                    kernel=_get("kernel"),
                )
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "eval":
                data = self.eval_source(
                    _get("source", default=""),
                    project=_get("project"),
                    db=_get("db", default=":memory:"),
                    mode=_get("mode", default="Strict"),
                    language=_get("language", default="7.0"),
                    guided=bool(_get("guided", default=False)),
                    preview=bool(_get("preview", default=False)),
                    max_steps=int(_get("max_steps", default=50000)),
                    dict_paths=_get("dict_paths"),
                )
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "run":
                data = self.run_file(
                    _get("path", "target", default=""),
                    project=_get("project"),
                    db=_get("db", default=":memory:"),
                    preview=bool(_get("preview", default=False)),
                    max_steps=int(_get("max_steps", default=50000)),
                    dict_paths=_get("dict_paths"),
                )
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "schema":
                data = self.schema(
                    project=_get("project"),
                    db=_get("db", default=":memory:"),
                    dict_paths=_get("dict_paths"),
                    max_chars=int(_get("max_chars", default=12000)),
                )
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "batch":
                data = self.dispatch_batch(
                    _get("requests", default=None),
                    stop_on_error=bool(_get("stop_on_error", default=False)),
                )
                return self._envelope_ok(action, data, req_id=req_id)
            if action == "shutdown":
                closed = self.close_session()
                self._shutdown_requested = True
                return self._envelope_ok(action, {"shutdown": True, **closed}, req_id=req_id)

            supported = ", ".join(sorted(ACTION_SPEC.keys()))
            raise MachineError(
                "Unsupported_Action",
                f"Unsupported action {raw_action!r}. Supported actions: {supported}",
            )
        except MachineError as exc:
            return self._envelope_err(action, exc.code, exc.message, req_id=req_id)
        except (ValueError, TypeError, KeyError) as exc:
            return self._envelope_err(action, "Validation_Error", str(exc), req_id=req_id)
        except (OSError, RuntimeError, sqlite3.Error) as exc:
            return self._envelope_err(action, "Runtime_Error", str(exc), req_id=req_id)

    def dispatch_json(self, raw: str) -> dict[str, Any]:
        """Parse one JSON string and dispatch it safely."""
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            return self._envelope_err("", "Invalid_JSON", f"Invalid JSON input: {exc}")
        if isinstance(parsed, list):
            return self.dispatch({"action": "batch", "requests": parsed})
        return self.dispatch(parsed)


def dispatch_machine_request(
    request: dict[str, Any],
    *,
    home_dir: str | Path | None = None,
    kernel_name: str | None = None,
    catalog_dir: str | Path | None = None,
    workspace: str | Path | None = None,
    provider_name: str | None = None,
    model: str | None = None,
    threshold: float | None = None,
    api_base: str | None = None,
    api_key: str | None = None,
    provider_override: LLMProvider | None = None,
) -> dict[str, Any]:
    """Stateless one-shot convenience wrapper around ``MachineInterface``."""
    with MachineInterface(
        home_dir=home_dir,
        kernel_name=kernel_name,
        catalog_dir=catalog_dir,
        workspace=workspace,
        provider_name=provider_name,
        model=model,
        threshold=threshold,
        api_base=api_base,
        api_key=api_key,
        provider_override=provider_override,
    ) as machine:
        return machine.dispatch(request)


def run_machine_stdio(
    machine: MachineInterface,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stream: bool = False,
) -> int:
    """Run the JSON stdio protocol in either single-request or persistent NDJSON stream mode."""
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout

    if stream:
        for line in in_stream:
            text = line.strip()
            if not text:
                continue
            resp = machine.dispatch_json(text)
            out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out_stream.flush()
            if machine.shutdown_requested:
                break
        return 0

    raw = in_stream.read()
    stripped = raw.strip()
    if not stripped:
        resp = machine._envelope_err("", "Invalid_Request", "Expected one JSON request on stdin.")
        out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
        out_stream.flush()
        return 1

    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        # Fallback: check if caller sent newline-delimited JSON without --stream
        lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
        if len(lines) > 1:
            all_ok = True
            for ln in lines:
                resp = machine.dispatch_json(ln)
                if not resp.get("ok"):
                    all_ok = False
                out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out_stream.flush()
                if machine.shutdown_requested:
                    break
            return 0 if all_ok else 1
        resp = machine.dispatch_json(stripped)
        out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
        out_stream.flush()
        return 1

    resp = machine.dispatch({"action": "batch", "requests": parsed} if isinstance(parsed, list) else parsed)
    out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
    out_stream.flush()
    return 0 if resp.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Uypocessor Machine Interface — extensive JSON stdio & NDJSON RPC protocol."
    )
    parser.add_argument(
        "--home",
        "--dir",
        dest="home_dir",
        type=Path,
        default=DEFAULT_HOME_DIR,
        help="Path to the Uypocessor home folder",
    )
    parser.add_argument("--kernel", dest="kernel_name", help="Initial kernel profile id or manifest path")
    parser.add_argument("--catalog-dir", type=Path, help="Explicit Dictionary_of_Dictionaries directory")
    parser.add_argument("--workspace", "--save", dest="workspace", type=Path, help="Default SQLite workspace path")
    parser.add_argument("--provider", help="LLM provider: ollama, openai, gemini, anthropic, or none")
    parser.add_argument("--model", help="LLM model name (or provider:model)")
    parser.add_argument("--no-ollama", action="store_true", help="Disable LLM calls (deterministic offline mode)")
    parser.add_argument("--api-base", help="Custom LLM API base URL")
    parser.add_argument("--api-key", help="Explicit LLM API key")
    parser.add_argument("--threshold", type=float, help="Confidence threshold in [0.0, 1.0]")
    parser.add_argument(
        "--stream",
        "--ndjson",
        dest="stream",
        action="store_true",
        help="Run a persistent line-delimited JSON (NDJSON) RPC loop over stdin/stdout",
    )
    parser.add_argument(
        "--request",
        help="Execute one inline JSON request string instead of reading stdin",
    )
    parser.add_argument(
        "--action",
        help="Execute one parameterless or simple action directly (e.g. status, capabilities, list_kernels)",
    )
    args = parser.parse_args(argv)

    if args.threshold is not None and not (0.0 <= args.threshold <= 1.0):
        parser.error("--threshold must be between 0.0 and 1.0.")

    provider_name = "none" if (args.no_ollama and not args.provider and not args.model) else args.provider
    try:
        with MachineInterface(
            home_dir=args.home_dir,
            kernel_name=args.kernel_name,
            catalog_dir=args.catalog_dir,
            workspace=args.workspace,
            provider_name=provider_name,
            model=args.model,
            threshold=args.threshold,
            api_base=args.api_base,
            api_key=args.api_key,
        ) as machine:
            if args.request is not None:
                resp = machine.dispatch_json(args.request)
                print(json.dumps(resp, ensure_ascii=False))
                return 0 if resp.get("ok") else 1
            if args.action is not None:
                resp = machine.dispatch({"action": args.action})
                print(json.dumps(resp, ensure_ascii=False))
                return 0 if resp.get("ok") else 1
            return run_machine_stdio(machine, stream=args.stream)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        err = {
            "protocol_version": PROTOCOL_VERSION,
            "interface": "machine",
            "interface_version": MACHINE_INTERFACE_VERSION,
            "ok": False,
            "action": "",
            "error": {"code": "Startup_Error", "message": str(exc)},
        }
        print(json.dumps(err, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
