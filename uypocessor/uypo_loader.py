"""Dependency-ordered `.uypo` module loader, version-pin checker, and world
bootstrap runner for Uypocessor (Uypocode v6.1).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

# Support direct execution as `python uypocessor/uypo_loader.py --selftest`
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from uypocessor.evaluator import (
    Env,
    UypoEvaluator,
    UypoModule,
    UypoStall,
    WorkspaceState,
    _StallSignal,
)
from uypocessor.uypo_parser import (
    DictionaryDecl,
    FunctionDecl,
    RelationDecl,
    StructureDecl,
    ImportStmt,
    ListLit,
    Program,
    StringLit,
    UypoParser,
    VarRef,
)


# ----------------------------------------------------------------------
# Module Index & Load Receipts
# ----------------------------------------------------------------------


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


def _extract_module_metadata(
    program: Program,
    path: Path,
    sha256: str,
) -> ModuleDescriptor | None:
    """Inspect a parsed Program AST for a Dictionary declaration and its imports."""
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

    # The v6.0 draft convention allows omitted Exports or Exports = All.
    # Never re-export imports, reveal a private 6.1 symbol or widen an explicit [].
    export_expr = dict(dict_decl.attrs).get("Exports")
    export_all = export_expr is None or (isinstance(export_expr, VarRef) and export_expr.name == "All")
    if language == "6.0" and export_all:
        exports = [node.name for node in (*dict_decl.items, *program.statements)
                   if isinstance(node, (StructureDecl, FunctionDecl))]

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
        program=program,
    )


# ----------------------------------------------------------------------
# Dependency-Ordered `.uypo` Loader
# ----------------------------------------------------------------------


class UypoLoader:
    """Discovers `.uypo` modules, validates version pins, sorts dependencies,
    and loads modules into a UypoEvaluator with non-transitive lexical isolation.
    """

    def __init__(
        self,
        search_paths: Sequence[str | Path] | None = None,
        *,
        evaluator: UypoEvaluator | None = None,
        parser: UypoParser | None = None,
        allow_markdown: bool = False,
    ) -> None:
        self.parser = parser or (evaluator.parser if evaluator else UypoParser())
        self.evaluator = evaluator or UypoEvaluator(parser=self.parser)
        self.evaluator.import_resolver = self._resolve_import_stmt
        self.allow_markdown = allow_markdown

        if search_paths is None:
            default_roots = [
                _REPO_ROOT / "dictionaries",
            ]
            self.search_paths = [p for p in default_roots if p.exists()]
        else:
            self.search_paths = [Path(p) for p in search_paths]

        self.index: dict[tuple[str, str], ModuleDescriptor] = {}
        self.by_name: dict[str, list[ModuleDescriptor]] = {}
        self.parse_errors: dict[str, UypoStall] = {}

    @property
    def workspace(self) -> WorkspaceState:
        return self.evaluator.workspace

    # ------------------------------------------------------------------
    # Discovery & Indexing
    # ------------------------------------------------------------------

    def scan(self) -> dict[str, list[ModuleDescriptor]]:
        """Recursively scan configured search paths for `.uypo` modules."""
        self.index.clear()
        self.by_name.clear()
        self.parse_errors.clear()

        patterns = ["*.uypo", "*.md"] if self.allow_markdown else ["*.uypo"]
        seen_files: set[Path] = set()

        for root in self.search_paths:
            if not root.exists():
                continue
            files = (
                [root]
                if root.is_file()
                else [f for pat in patterns for f in sorted(root.rglob(pat))]
            )
            for file_path in files:
                resolved = file_path.resolve()
                if resolved in seen_files:
                    continue
                seen_files.add(resolved)
                self._index_file(resolved)

        return self.by_name

    def _index_file(self, path: Path) -> ModuleDescriptor | None:
        # Hash exactly the text we parse. A Windows checkout may use CRLF.
        source = path.read_text(encoding="utf-8-sig")
        sha = hashlib.sha256(source.encode()).hexdigest()
        res = (self.parser.parse_file(path, mode="Strict") if path.suffix.lower() == ".md"
               else self.parser.parse(source, mode="Strict", source_name=str(path)))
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
            return None

        declarations = [s for s in desc.program.statements if isinstance(s, DictionaryDecl)]
        if len(declarations) != 1 or any(
            not isinstance(s, (ImportStmt, DictionaryDecl, StructureDecl, RelationDecl, FunctionDecl))
            for s in (*desc.program.statements, *declarations[0].items)
        ):
            self.parse_errors[str(path)] = UypoStall("Invalid_Dictionary", str(path),
                                                   "Expected one dictionary with declarations only.")
            return None
        key = (desc.name, desc.version)
        existing = self.index.get(key)
        if existing is not None and existing.path.suffix == path.suffix:
            self.parse_errors[str(path)] = UypoStall(
                "Duplicate_Module", str(path), f"{desc.name}@{desc.version} already indexed from {existing.path}."
            )
            return None
        if existing is None or (existing.path.suffix.lower() == ".md" and desc.path.suffix.lower() == ".uypo"):
            self.index[key] = desc

        entries = [d for d in self.by_name.get(desc.name, []) if d.version != desc.version]
        entries.append(self.index[key])
        self.by_name[desc.name] = sorted(entries, key=lambda d: _version_sort_key(d.version), reverse=True)
        return self.index[key]

    def find_descriptor(self, name: str, version: str | None = None) -> ModuleDescriptor | UypoStall:
        """Look up an indexed module descriptor, failing closed on missing or mismatched version."""
        if not self.index:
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
                detail=f"Module '{name}@\"{version}\"' not found in search paths.",
            )

        candidates = self.by_name.get(name, [])
        if not candidates:
            return UypoStall(
                reason="Missing_Module",
                source="UypoLoader",
                detail=f"Module '{name}' not found in search paths.",
            )
        if len(candidates) > 1:
            return UypoStall("Ambiguous_Version", "UypoLoader", f"Specify a version for {name}.")
        return candidates[0]

    # ------------------------------------------------------------------
    # Topological Resolution & Atomic Module Loading
    # ------------------------------------------------------------------

    def resolve_load_order(
        self,
        roots: Sequence[DependencyRef],
    ) -> tuple[list[ModuleDescriptor] | None, UypoStall | None]:
        """Compute deterministic dependency-first topological order with cycle & version checks."""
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
        """Resolve dependencies and load one named module (and its dependencies) into Registry."""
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

            # Non-transitive isolation: each module evaluates in its own fresh top-level Env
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
                    return LoadReceipt(ok=False, stall=UypoStall(
                        "Unknown_Export", desc.name, f"Undefined exports: {sorted(missing)}"
                    ))
            loaded_names.append(f"{desc.name}@{desc.version}")
            last_mod = mod_obj or res

        return LoadReceipt(
            ok=True,
            loaded_order=tuple(loaded_names),
            result=last_mod,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    def run_file(self, file_path: str | Path, *, mode: str = "Strict") -> LoadReceipt:
        """Load any `Import` dependencies declared by `file_path`, then execute it in Workspace."""
        t0 = time.perf_counter()
        path = Path(file_path).resolve()
        if not path.is_file():
            return LoadReceipt(
                ok=False,
                stall=UypoStall("File_Not_Found", "UypoLoader", f"File not found: {path}"),
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            )

        parsed = self.parser.parse_file(path, mode=mode)
        if not parsed.ok or parsed.program is None:
            ps = parsed.stall
            return LoadReceipt(
                ok=False,
                stall=UypoStall(
                    reason=ps.reason if ps else "Syntax_Error",
                    source=str(path),
                    detail=ps.detail if ps else "Parse failed",
                ),
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            )

        if any(isinstance(s, DictionaryDecl) for s in parsed.program.statements):
            desc = self._index_file(path)
            if desc is not None:
                return self.load_module(desc.name, version=desc.version)

        if not self.index:
            self.scan()

        roots = [
            DependencyRef(".".join(s.module_path), s.version)
            for s in parsed.program.statements
            if isinstance(s, ImportStmt)
        ]
        loaded_all: list[str] = []
        if roots:
            order, err = self.resolve_load_order(roots)
            if err is not None or order is None:
                return LoadReceipt(
                    ok=False,
                    stall=err,
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                )
            for desc in order:
                rec = self.load_module(desc.name, version=desc.version)
                if not rec.ok:
                    return rec
                loaded_all.extend(rec.loaded_order)

        res = self.evaluator.eval_program(parsed.program, env=self.workspace.root_env)
        if isinstance(res, UypoStall):
            return LoadReceipt(
                ok=False,
                loaded_order=tuple(loaded_all),
                stall=res,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            )

        return LoadReceipt(
            ok=True,
            loaded_order=tuple(loaded_all),
            result=res,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    def _resolve_import_stmt(self, stmt: ImportStmt, env: Env) -> UypoModule:
        """Hook invoked by UypoEvaluator whenever an `Import` statement runs."""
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

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        (root / "base.uypo").write_text(
            """// @uypo-kind: dictionary
Dictionary Base_Mod {
    Version = "1.0.0"
    Exports = [Offset, Secret_Check]
    Function Offset(N: Number) -> Number : Pure { N + 10 }
    Function Secret_Check() -> Number : Pure { 1 }
    Function Private_Helper() -> Number : Pure { 99 }
}
""",
            encoding="utf-8",
        )
        (root / "mid.uypo").write_text(
            """// @uypo-kind: dictionary
Import Base_Mod@"1.0.0" as B

Dictionary Mid_Mod {
    Version = "1.0.0"
    Depends = ["Base_Mod@1.0.0"]
    Exports = [Double_Offset]
    Function Double_Offset(N: Number) -> Number : Pure { B.Offset(N) * 2 }
}
""",
            encoding="utf-8",
        )
        (root / "script.uypo").write_text(
            """// @uypo-kind: world
Import Mid_Mod@"1.0.0"
Answer := Mid_Mod.Double_Offset(5)
""",
            encoding="utf-8",
        )

        loader = UypoLoader(search_paths=[root])
        loader.scan()

        # 1. Dependency order + alias + script execution
        rec = loader.run_file(root / "script.uypo")
        check(
            "topo_load_and_run_script",
            rec.ok
            and rec.loaded_order == ("Base_Mod@1.0.0", "Mid_Mod@1.0.0")
            and loader.workspace.root_env.bindings.get("Answer") == 30,
            f"order={rec.loaded_order}, Answer={loader.workspace.root_env.bindings.get('Answer')}",
        )

        # 2. Export encapsulation check (Private_Helper blocked externally)
        priv_res = loader.evaluator.eval_source("Import Base_Mod\nBase_Mod.Private_Helper()", mode="Strict")
        check(
            "export_encapsulation",
            isinstance(priv_res, UypoStall) and priv_res.reason == "Private_Symbol",
            f"reason={priv_res.reason if isinstance(priv_res, UypoStall) else priv_res}",
        )

        # 3. Version pin mismatch fails closed
        bad_ver = loader.load_module("Base_Mod", version="0.1.0")
        check(
            "version_pin_mismatch",
            (not bad_ver.ok) and bad_ver.stall is not None and bad_ver.stall.reason == "Version_Mismatch",
            f"reason={bad_ver.stall.reason if bad_ver.stall else 'none'}",
        )

        # 4. Circular dependency fails closed
        (root / "cyc_a.uypo").write_text(
            'Import Cyc_B@"1.0.0"\nDictionary Cyc_A { Version = "1.0.0" }\n', encoding="utf-8"
        )
        (root / "cyc_b.uypo").write_text(
            'Import Cyc_A@"1.0.0"\nDictionary Cyc_B { Version = "1.0.0" }\n', encoding="utf-8"
        )
        loader.scan()
        cyc_rec = loader.load_module("Cyc_A")
        check(
            "cycle_detection",
            (not cyc_rec.ok) and cyc_rec.stall is not None and cyc_rec.stall.reason == "Circular_Dependency",
            f"reason={cyc_rec.stall.reason if cyc_rec.stall else 'none'}",
        )

    # 5. Live repo scan & Test_Harness load check (when project dictionaries exist)
    repo_dicts = _REPO_ROOT / "dictionaries"
    ran_repo = False
    if repo_dicts.is_dir():
        ran_repo = True
        repo_loader = UypoLoader(
            search_paths=[repo_dicts],
            allow_markdown=False,
        )
        idx = repo_loader.scan()
        test_rec = repo_loader.load_module("Test_Harness", version="1.0.0")
        check(
            "load_test_harness",
            test_rec.ok and "Test_Harness@1.0.0" in test_rec.loaded_order,
            f"indexed={sorted(idx.keys())}, order={test_rec.loaded_order}, err={test_rec.stall.detail if test_rec.stall else ''}",
        )

    total = 5 if ran_repo else 4
    print(f"\nLoader selftest: {total - failures}/{total} passed.")
    return 0 if failures == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Uypocessor dependency-ordered .uypo loader CLI.")
    ap.add_argument("--selftest", action="store_true", help="Run loader self-tests.")
    ap.add_argument("--scan", nargs="*", help="Scan directories and list indexed .uypo modules.")
    ap.add_argument("--run", help="Resolve dependencies and execute a .uypo script (e.g. examples/farm_haven_fence.uypo).")
    ap.add_argument("--allow-md", action="store_true", help="Also index legacy .md dictionary specs.")
    args = ap.parse_args()

    if args.selftest:
        return _run_selftest()

    search = args.scan if args.scan else None
    loader = UypoLoader(search_paths=search, allow_markdown=args.allow_md)
    idx = loader.scan()

    if args.scan is not None and not args.run:
        summary = {
            name: [
                {
                    "version": d.version,
                    "kind": d.file_kind,
                    "path": str(d.path),
                    "deps": [f"{x.module_name}@{x.version}" for x in d.dependencies],
                }
                for d in descs
            ]
            for name, descs in sorted(idx.items())
        }
        print(json.dumps(summary, indent=2))
        if loader.parse_errors:
            print(
                "\nParse errors:",
                json.dumps({k: v.to_plain() for k, v in loader.parse_errors.items()}, indent=2),
            )
        return 0

    if args.run:
        rec = loader.run_file(args.run)
        if not rec.ok:
            print(json.dumps(rec.stall.to_plain() if rec.stall else {"error": "failed"}, indent=2))
            return 1
        print(f"OK ({rec.elapsed_ms}ms) | loaded={list(rec.loaded_order)}")
        print("Workspace bindings:", sorted(loader.workspace.root_env.bindings.keys()))
        print("Live instances:", len(loader.workspace.instances), "| Snapshots:", len(loader.workspace.snapshots))
        return 0

    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())