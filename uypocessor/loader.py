"""Multi-folder `.uypo` discovery, dependency-ordered module loader, and version-pin verifier."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from .evaluator import (
    Env,
    UypoEvaluator,
    UypoModule,
    UypoStall,
    WorkspaceState,
    _StallSignal,
)
from .parser import (
    DictionaryDecl,
    FunctionDecl,
    ImportStmt,
    ListLit,
    Program,
    RelationDecl,
    StringLit,
    StructureDecl,
    UypoParser,
    VarRef,
)
from .writer import project_module_schemas

_SKIP_DIRS = frozenset({".git", ".uypocessor", "__pycache__", "node_modules", ".venv", "venv"})


@dataclass(frozen=True)
class DependencyRef:
    module_name: str
    version: str | None = None


@dataclass(frozen=True)
class ModuleDescriptor:
    name: str
    version: str
    language: str
    mode: str
    file_kind: str
    path: Path
    sha256: str
    dependencies: tuple[DependencyRef, ...]
    exports: tuple[str, ...]
    docstring: str
    program: Program


@dataclass(frozen=True)
class LoadReceipt:
    ok: bool
    loaded_order: tuple[str, ...] = ()
    result: Any = None
    stall: UypoStall | None = None
    elapsed_ms: float = 0.0


def _version_sort_key(version: str) -> tuple[tuple[int, int | str], ...]:
    parts: list[tuple[int, int | str]] = []
    for part in version.split("."):
        if part.isdigit():
            parts.append((1, int(part)))
        else:
            parts.append((0, part))
    return tuple(parts)


def _parse_dep_string(raw: str) -> DependencyRef:
    cleaned = raw.strip()
    if "@" in cleaned:
        mod, ver = cleaned.split("@", 1)
        return DependencyRef(module_name=mod.strip(), version=ver.strip().strip('"'))
    return DependencyRef(module_name=cleaned, version=None)


def _should_skip(path: Path, root: Path) -> bool:
    try:
        rel_parts = path.relative_to(root).parts[:-1]
    except ValueError:
        rel_parts = path.parts[:-1]
    return any(part in _SKIP_DIRS for part in rel_parts)


def _extract_module_metadata(
    program: Program,
    path: Path,
    sha256: str,
) -> ModuleDescriptor | None:
    dict_decl: DictionaryDecl | None = None
    imports: list[DependencyRef] = []

    for stmt in program.statements:
        if isinstance(stmt, ImportStmt):
            imports.append(
                DependencyRef(
                    module_name=".".join(stmt.module_path),
                    version=stmt.version,
                )
            )
        elif isinstance(stmt, DictionaryDecl) and dict_decl is None:
            dict_decl = stmt

    if dict_decl is None:
        return None

    version = "1.0.0"
    language = "6.1"
    mode = "Guided"
    exports: list[str] = []

    for attr_name, expr in dict_decl.attrs:
        if attr_name == "Version" and isinstance(expr, StringLit):
            version = expr.value
        elif attr_name == "Language" and isinstance(expr, StringLit):
            language = expr.value
        elif attr_name == "Mode":
            mode = expr.name if isinstance(expr, VarRef) else "Guided"
        elif attr_name == "Depends" and isinstance(expr, ListLit):
            for item in expr.items:
                if isinstance(item, StringLit):
                    imports.append(_parse_dep_string(item.value))
                elif isinstance(item, VarRef):
                    imports.append(DependencyRef(module_name=item.name, version=item.version))
        elif attr_name == "Exports" and isinstance(expr, ListLit):
            for item in expr.items:
                if isinstance(item, VarRef):
                    exports.append(item.name)
                elif isinstance(item, StringLit):
                    exports.append(item.value)

    export_expr = dict(dict_decl.attrs).get("Exports")
    export_all = export_expr is None or (isinstance(export_expr, VarRef) and export_expr.name == "All")
    if language == "6.0" and export_all:
        exports = [
            node.name
            for node in (*dict_decl.items, *program.statements)
            if isinstance(node, (StructureDecl, FunctionDecl))
        ]

    for item in dict_decl.items:
        if isinstance(item, ImportStmt):
            imports.append(
                DependencyRef(
                    module_name=".".join(item.module_path),
                    version=item.version,
                )
            )

    dedup: dict[tuple[str, str | None], DependencyRef] = {}
    for dep in imports:
        dedup[dep.module_name, dep.version] = dep

    return ModuleDescriptor(
        name=dict_decl.name,
        version=version,
        language=language,
        mode=mode,
        file_kind=program.file_kind,
        path=path,
        sha256=sha256,
        dependencies=tuple(dedup.values()),
        exports=tuple(exports),
        docstring=dict_decl.docstring or "",
        program=program,
    )


class UypoLoader:
    """Discovers `.uypo` modules across mounted folders, validates version pins,
    sorts dependencies, and loads modules with non-transitive lexical isolation.
    """

    def __init__(
        self,
        search_paths: Sequence[str | Path] | None = None,
        *,
        evaluator: UypoEvaluator | None = None,
        parser: UypoParser | None = None,
    ) -> None:
        self.parser = parser or (evaluator.parser if evaluator else UypoParser())
        self.evaluator = evaluator or UypoEvaluator(parser=self.parser)
        self.evaluator.import_resolver = self._resolve_import_stmt
        self.search_paths = [Path(p) for p in (search_paths or ())]

        self.index: dict[tuple[str, str], ModuleDescriptor] = {}
        self.by_name: dict[str, list[ModuleDescriptor]] = {}
        self.scripts: list[Path] = []
        self.parse_errors: dict[str, UypoStall] = {}

    @property
    def workspace(self) -> WorkspaceState:
        return self.evaluator.workspace

    def scan(self) -> dict[str, list[ModuleDescriptor]]:
        """Recursively scan all mounted folders for `.uypo` dictionaries and scripts."""
        self.index.clear()
        self.by_name.clear()
        self.scripts.clear()
        self.parse_errors.clear()

        seen_files: set[Path] = set()
        for root in self.search_paths:
            if not root.exists():
                continue
            files = [root] if root.is_file() else sorted(root.rglob("*.uypo"))
            for file_path in files:
                if not root.is_file() and _should_skip(file_path, root):
                    continue
                resolved = file_path.resolve()
                if resolved in seen_files:
                    continue
                seen_files.add(resolved)
                self._index_file(resolved)

        return self.by_name

    def _index_file(self, path: Path) -> ModuleDescriptor | None:
        source = path.read_text(encoding="utf-8-sig")
        sha = hashlib.sha256(source.encode()).hexdigest()
        res = self.parser.parse(source, mode="Strict", source_name=str(path))
        if not res.ok or res.program is None:
            ps = res.stall
            self.parse_errors[str(path)] = UypoStall(
                reason=ps.reason if ps else "Syntax_Error",
                source=str(path),
                detail=ps.detail if ps else "Strict parse failed",
                resume_hint=ps.resume_hint if ps else "",
            )
            return None

        desc = _extract_module_metadata(res.program, path, sha)
        if desc is None:
            self.scripts.append(path)
            return None

        declarations = [s for s in desc.program.statements if isinstance(s, DictionaryDecl)]
        if len(declarations) != 1 or any(
            not isinstance(s, (ImportStmt, DictionaryDecl, StructureDecl, RelationDecl, FunctionDecl))
            for s in (*desc.program.statements, *declarations[0].items)
        ):
            self.parse_errors[str(path)] = UypoStall(
                "Invalid_Dictionary",
                str(path),
                "Expected one dictionary with declarations only.",
            )
            return None

        key = (desc.name, desc.version)
        existing = self.index.get(key)
        if existing is not None:
            self.parse_errors[str(path)] = UypoStall(
                "Duplicate_Module",
                str(path),
                f"{desc.name}@{desc.version} already indexed from {existing.path}.",
            )
            return None

        self.index[key] = desc
        entries = [d for d in self.by_name.get(desc.name, []) if d.version != desc.version]
        entries.append(desc)
        self.by_name[desc.name] = sorted(entries, key=lambda d: _version_sort_key(d.version), reverse=True)
        return desc

    def describe(self, name: str, *, version: str | None = None, max_chars: int = 2400) -> str | None:
        """Return compact signature projection for one indexed dictionary."""
        desc = self.find_descriptor(name, version)
        if isinstance(desc, UypoStall):
            # Case-insensitive fallback when browsing
            for key_name, descs in self.by_name.items():
                if key_name.casefold() == name.casefold() and descs:
                    desc = descs[0] if version is None else next((d for d in descs if d.version == version), None)
                    break
            else:
                return None
        if desc is None or isinstance(desc, UypoStall):
            return None
        return project_module_schemas(desc.program, max_chars=max_chars)

    def find_descriptor(self, name: str, version: str | None = None) -> ModuleDescriptor | UypoStall:
        if not self.index and self.search_paths:
            self.scan()

        if version is not None:
            exact = self.index.get((name, version))
            if exact is not None:
                return exact
            available = self.by_name.get(name, [])
            if available:
                avail_vers = ", ".join(d.version for d in available)
                return UypoStall(
                    reason="Version_Mismatch",
                    source="UypoLoader",
                    detail=f"Requested {name}@\"{version}\", but found version(s): [{avail_vers}].",
                )
            return UypoStall(
                reason="Missing_Module",
                source="UypoLoader",
                detail=f"Module '{name}@\"{version}\"' not found in mounted folders.",
            )

        candidates = self.by_name.get(name, [])
        if not candidates:
            return UypoStall(
                reason="Missing_Module",
                source="UypoLoader",
                detail=f"Module '{name}' not found in mounted folders.",
            )
        if len(candidates) > 1:
            return UypoStall("Ambiguous_Version", "UypoLoader", f"Specify a version for {name}.")
        return candidates[0]

    def resolve_load_order(
        self,
        roots: Sequence[DependencyRef],
    ) -> tuple[list[ModuleDescriptor] | None, UypoStall | None]:
        order: list[ModuleDescriptor] = []
        visiting: list[str] = []
        visited: set[tuple[str, str]] = set()
        pinned_versions: dict[str, str] = {}

        def _visit(dep: DependencyRef) -> UypoStall | None:
            desc_or_stall = self.find_descriptor(dep.module_name, dep.version)
            if isinstance(desc_or_stall, UypoStall):
                return desc_or_stall
            desc = desc_or_stall

            prev_ver = pinned_versions.get(desc.name)
            if prev_ver is not None and prev_ver != desc.version:
                return UypoStall(
                    reason="Version_Conflict",
                    source="UypoLoader",
                    detail=f"Conflicting pins for '{desc.name}': \"{prev_ver}\" vs \"{desc.version}\".",
                )
            pinned_versions[desc.name] = desc.version

            key = (desc.name, desc.version)
            if key in visited:
                return None
            if desc.name in visiting:
                cycle = " -> ".join([*visiting, desc.name])
                return UypoStall(
                    reason="Circular_Dependency",
                    source="UypoLoader",
                    detail=f"Circular module dependency detected: {cycle}",
                )

            visiting.append(desc.name)
            for child in desc.dependencies:
                err = _visit(child)
                if err is not None:
                    return err
            visiting.pop()

            visited.add(key)
            order.append(desc)
            return None

        for root in roots:
            err = _visit(root)
            if err is not None:
                return None, err
        return order, None

    def load_module(self, name: str, *, version: str | None = None) -> LoadReceipt:
        t0 = time.perf_counter()
        order, err = self.resolve_load_order([DependencyRef(name, version)])
        if err is not None or order is None:
            return LoadReceipt(
                ok=False,
                stall=err,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            )

        loaded_names: list[str] = []
        last_mod: Any = None
        for desc in order:
            existing = self.workspace.modules.get(desc.name)
            if existing is not None:
                if existing.version != desc.version:
                    return LoadReceipt(
                        ok=False,
                        loaded_order=tuple(loaded_names),
                        stall=UypoStall(
                            reason="Version_Mismatch",
                            source="UypoLoader",
                            detail=f"Module '{desc.name}' already loaded at v{existing.version}; cannot load v{desc.version}.",
                        ),
                        elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    )
                last_mod = existing
                continue

            file_env = Env(parent=None, label=f"file:{desc.name}")
            res = self.evaluator.eval_program(desc.program, env=file_env, module_name=desc.name, reset_steps=False)
            if isinstance(res, UypoStall):
                return LoadReceipt(
                    ok=False,
                    loaded_order=tuple(loaded_names),
                    stall=res,
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                )

            mod_obj = self.workspace.modules.get(desc.name)
            if mod_obj:
                if desc.language == "6.0":
                    mod_obj.exports = desc.exports
                missing = set(mod_obj.exports).difference(mod_obj.env.bindings)
                if missing:
                    return LoadReceipt(
                        ok=False,
                        stall=UypoStall("Unknown_Export", desc.name, f"Undefined exports: {sorted(missing)}"),
                    )
            loaded_names.append(f"{desc.name}@{desc.version}")
            last_mod = mod_obj or res

        return LoadReceipt(
            ok=True,
            loaded_order=tuple(loaded_names),
            result=last_mod,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    def _resolve_import_stmt(self, stmt: ImportStmt, env: Env) -> UypoModule:
        mod_name = ".".join(stmt.module_path)
        loaded = self.workspace.modules.get(mod_name)
        if loaded is None:
            rec = self.load_module(mod_name, version=stmt.version)
            if not rec.ok:
                raise _StallSignal(
                    rec.stall
                    or UypoStall("Missing_Module", "Import", f"Could not load module '{mod_name}'.")
                )
            loaded = self.workspace.modules[mod_name]
        elif stmt.version is not None and loaded.version != stmt.version:
            raise _StallSignal(
                UypoStall(
                    reason="Version_Mismatch",
                    source="Import",
                    detail=f"Requested {mod_name}@\"{stmt.version}\", but loaded version is \"{loaded.version}\".",
                )
            )
        self.evaluator._bind_imported_module(stmt, loaded, env)
        return loaded
