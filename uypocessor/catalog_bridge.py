"""Read-first bridge to the Uypocode Dictionary of Dictionaries catalog database.

Follows the Dictionary of Dictionaries query-before-loading discipline:
- Resolves a local ``<home>/catalog`` folder first, then configured
  ``catalog_paths`` (such as ``../Dictionaries``), so moving the
  catalog into ``catalog/`` later requires zero configuration changes.
- Evaluates ``Dictionary_of_Dictionaries.uypo`` inside its own isolated
  ``UypoLoader`` instance so queries never mutate or eagerly import into an
  active workspace.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from typing import Any, Sequence

from .evaluator import to_plain_data
from .uypo_loader import UypoLoader

CATALOG_UYPO_NAME = "Dictionary_of_Dictionaries.uypo"
CATALOG_JSON_NAME = "Dictionary_of_Dictionaries.json"
DEFAULT_EXTERNAL_CATALOG = Path(__file__).resolve().parents[2] / "Dictionaries"
CATALOG_ENV_VAR = "UYPOCESSOR_CATALOG_DIR"


def _uypo_str(value: str) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _uypo_list(items: Sequence[str] | None) -> str:
    if not items:
        return "[]"
    return "[" + ", ".join(_uypo_str(str(item)) for item in items) + "]"


def _uypo_opt_str(value: str | None) -> str:
    return "Null" if value is None else _uypo_str(value)


def _has_catalog_files(path: Path) -> bool:
    if path.is_file() and path.name in (CATALOG_UYPO_NAME, CATALOG_JSON_NAME):
        return True
    if path.is_dir():
        return (path / CATALOG_UYPO_NAME).is_file() or (path / CATALOG_JSON_NAME).is_file()
    return False


@dataclass(frozen=True)
class CatalogLocation:
    """Resolved on-disk files for the Dictionary of Dictionaries."""

    root: Path | None
    uypo_path: Path | None
    json_path: Path | None
    builder_path: Path | None
    guide_path: Path | None
    source_kind: str  # "explicit" | "env" | "local_catalog" | "manifest" | "default_external" | "missing"

    @property
    def available(self) -> bool:
        return self.uypo_path is not None or self.json_path is not None


def _build_location(candidate: Path, source_kind: str) -> CatalogLocation:
    resolved = candidate.resolve()
    root = resolved.parent if resolved.is_file() else resolved
    uypo_path = resolved if (resolved.is_file() and resolved.name == CATALOG_UYPO_NAME) else (
        root / CATALOG_UYPO_NAME if (root / CATALOG_UYPO_NAME).is_file() else None
    )
    json_path = resolved if (resolved.is_file() and resolved.name == CATALOG_JSON_NAME) else (
        root / CATALOG_JSON_NAME if (root / CATALOG_JSON_NAME).is_file() else None
    )
    builder = root / "build_index.py"
    guide = root / "Dictionary_of_Dictionaries.md"
    return CatalogLocation(
        root=root,
        uypo_path=uypo_path,
        json_path=json_path,
        builder_path=builder if builder.is_file() else None,
        guide_path=guide if guide.is_file() else None,
        source_kind=source_kind,
    )


def resolve_catalog_location(
    *,
    home_root: str | Path | None = None,
    catalog_dir: str | Path | None = None,
    manifest_paths: Sequence[str] = (),
) -> CatalogLocation:
    """Locate the Dictionary of Dictionaries in priority order.

    Priority:
    1. Explicit ``catalog_dir`` argument.
    2. ``UYPOCESSOR_CATALOG_DIR`` environment variable.
    3. ``<home_root>/catalog`` (future in-repo home; zero-change migration).
    4. Configured ``catalog_paths`` from the kernel manifest.
    5. Default sibling catalog path ``../Dictionaries``.
    """
    candidates: list[tuple[Path, str]] = []
    if catalog_dir is not None:
        candidates.append((Path(catalog_dir), "explicit"))
    env_val = os.environ.get(CATALOG_ENV_VAR, "").strip()
    if env_val:
        candidates.append((Path(env_val), "env"))

    base = Path(home_root).resolve() if home_root is not None else Path(__file__).resolve().parents[1]
    candidates.append((base / "catalog", "local_catalog"))

    for raw in manifest_paths:
        text = str(raw or "").strip()
        if not text:
            continue
        p = Path(text)
        if not p.is_absolute():
            p = base / p
        candidates.append((p, "manifest"))

    candidates.append((DEFAULT_EXTERNAL_CATALOG, "default_external"))

    seen: set[Path] = set()
    for path, kind in candidates:
        try:
            norm = path.resolve()
        except OSError:
            continue
        if norm in seen:
            continue
        seen.add(norm)
        if _has_catalog_files(norm):
            return _build_location(norm, kind)

    return CatalogLocation(
        root=None,
        uypo_path=None,
        json_path=None,
        builder_path=None,
        guide_path=None,
        source_kind="missing",
    )


class CatalogDatabase:
    """Isolated query interface for ``Dictionary_of_Dictionaries``."""

    def __init__(self, location: CatalogLocation):
        self.location = location
        self._loader: UypoLoader | None = None
        self._version: str | None = None
        self._json_cache: dict[str, Any] | None = None

    @classmethod
    def open(
        cls,
        *,
        home_root: str | Path | None = None,
        catalog_dir: str | Path | None = None,
        manifest_paths: Sequence[str] = (),
    ) -> "CatalogDatabase":
        loc = resolve_catalog_location(
            home_root=home_root,
            catalog_dir=catalog_dir,
            manifest_paths=manifest_paths,
        )
        return cls(loc)

    @property
    def available(self) -> bool:
        return self.location.available

    @property
    def root(self) -> Path | None:
        return self.location.root

    def _load_json(self) -> dict[str, Any]:
        if self._json_cache is not None:
            return self._json_cache
        if self.location.json_path is None:
            self._json_cache = {}
            return self._json_cache
        raw = json.loads(self.location.json_path.read_text(encoding="utf-8-sig"))
        self._json_cache = raw if isinstance(raw, dict) else {}
        return self._json_cache

    def _ensure_uypo_loader(self) -> UypoLoader:
        if self._loader is not None:
            return self._loader
        if self.location.uypo_path is None:
            raise ValueError("Dictionary_of_Dictionaries.uypo is not available in the resolved catalog.")
        loader = UypoLoader([self.location.uypo_path])
        loader.scan()
        descriptors = loader.by_name.get("Dictionary_of_Dictionaries") or []
        if not descriptors:
            raise ValueError(f"No Dictionary_of_Dictionaries module found in {self.location.uypo_path}")
        version = descriptors[-1].version
        loader.evaluator.eval_source(f'Import Dictionary_of_Dictionaries@{_uypo_str(version)} as D', mode="Strict")
        self._loader = loader
        self._version = version
        return loader

    def _eval(self, expr: str) -> Any:
        loader = self._ensure_uypo_loader()
        return to_plain_data(loader.evaluator.eval_source(expr, mode="Strict"))

    def _peek_uypo_version(self) -> str | None:
        if self.location.uypo_path is None:
            return None
        try:
            with self.location.uypo_path.open("r", encoding="utf-8-sig") as handle:
                for idx, line in enumerate(handle):
                    if idx >= 30:
                        break
                    m = re.match(r'^\s*Version\s*=\s*"([^"]+)"', line)
                    if m:
                        return m.group(1).strip()
        except OSError:
            pass
        return None

    def summary(self) -> dict[str, Any]:
        """Fast metadata summary suitable for boot banners (uses JSON when present)."""
        if not self.available:
            return {
                "available": False,
                "source_kind": self.location.source_kind,
                "root": None,
                "version": None,
                "module_count": 0,
                "reference_count": 0,
                "folder_count": 0,
                "has_uypo": False,
                "has_builder": False,
            }
        data = self._load_json()
        if data:
            modules = data.get("Modules") or []
            refs = data.get("References") or []
            folder_count = sum(1 for r in refs if isinstance(r, dict) and r.get("Root") == "Folder")
            version = data.get("Edition") or data.get("Version") or self._version or self._peek_uypo_version()
        else:
            modules = self.modules()
            refs = self.references()
            folder_count = len(self.folder())
            version = self._version or self._peek_uypo_version()
        return {
            "available": True,
            "source_kind": self.location.source_kind,
            "root": str(self.location.root) if self.location.root else None,
            "version": version,
            "module_count": len(modules),
            "reference_count": len(refs),
            "folder_count": folder_count,
            "has_uypo": self.location.uypo_path is not None,
            "has_builder": self.location.builder_path is not None,
        }

    # --- Direct Dictionary_of_Dictionaries query methods ---

    def folder(self) -> list[dict[str, Any]]:
        if self.location.uypo_path is not None:
            return list(self._eval("D.Folder()"))
        return [r for r in self._load_json().get("References", []) if isinstance(r, dict) and r.get("Root") == "Folder"]

    def modules(self) -> list[dict[str, Any]]:
        if self.location.uypo_path is not None:
            return list(self._eval("D.Modules()"))
        return list(self._load_json().get("Modules", []))

    def references(self) -> list[dict[str, Any]]:
        if self.location.uypo_path is not None:
            return list(self._eval("D.References()"))
        return list(self._load_json().get("References", []))

    def search(self, query: str) -> list[dict[str, Any]]:
        if self.location.uypo_path is not None:
            return list(self._eval(f"D.Search({_uypo_str(query)})"))
        term = " ".join(query.strip().lower().replace("_", " ").split())
        if not term:
            return []
        hits: list[dict[str, Any]] = []
        for group in (self.references(), self.modules()):
            for entry in group:
                name = str(entry.get("Name", "")).lower().replace("_", " ")
                path = str(entry.get("Path", "")).lower().replace("_", " ")
                summary = str(entry.get("Summary", "")).lower()
                topics = [str(t).lower() for t in (entry.get("Topics") or [])]
                if term in name or term in path or term in summary or term in topics:
                    hits.append(entry)
        return hits

    def locate(self, query: str, source: str | None = None) -> list[dict[str, Any]]:
        if self.location.uypo_path is not None:
            return list(self._eval(f"D.Locate({_uypo_str(query)}, {_uypo_opt_str(source)})"))
        term = " ".join(query.strip().lower().replace("_", " ").split())
        if not term:
            return []
        hits: list[dict[str, Any]] = []
        for doc in self._load_json().get("Section_Index", []):
            if source is not None and doc.get("Name") != source:
                continue
            for sec in doc.get("Sections", []):
                title = str(sec.get("Title", ""))
                if term in title.lower().replace("_", " "):
                    hits.append({
                        "Name": doc.get("Name"),
                        "Path": doc.get("Path"),
                        "Line": sec.get("Line"),
                        "Title": title,
                    })
        return hits

    def providers(self, symbol: str) -> list[dict[str, Any]]:
        if self.location.uypo_path is not None:
            return list(self._eval(f"D.Providers({_uypo_str(symbol)})"))
        return [m for m in self.modules() if symbol in (m.get("Exports") or [])]

    def operations(self, symbol: str, owner: str | None = None) -> list[dict[str, Any]]:
        if self.location.uypo_path is not None:
            return list(self._eval(f"D.Operations({_uypo_str(symbol)}, {_uypo_opt_str(owner)})"))
        if not symbol:
            return []
        hits: list[dict[str, Any]] = []
        for group in self._load_json().get("Call_Index", []):
            if owner is not None and group.get("Key") != owner:
                continue
            for sig in group.get("Signatures", []):
                parts = str(sig).split("(", 1)[0].split(" ")
                full = parts[1] if len(parts) > 1 else ""
                if full == symbol or symbol in full.split("."):
                    hits.append({"Owner": group.get("Key"), "Signature": sig})
        return hits

    def versions(self, module_name: str) -> list[dict[str, Any]]:
        if self.location.uypo_path is not None:
            return list(self._eval(f"D.Versions({_uypo_str(module_name)})"))
        return [m for m in self.modules() if m.get("Name") == module_name]

    def preview(
        self,
        module_name: str,
        pin: str | None = None,
        grants: Sequence[str] = (),
        active: Sequence[str] = (),
    ) -> dict[str, Any]:
        if self.location.uypo_path is not None:
            expr = (
                f"D.Preview({_uypo_str(module_name)}, {_uypo_opt_str(pin)}, "
                f"{_uypo_list(grants)}, {_uypo_list(active)})"
            )
            return dict(self._eval(expr))
        raise ValueError("D.Preview requires Dictionary_of_Dictionaries.uypo.")


def format_catalog_response(action: str, data: Any) -> str:
    """Render catalog query results into readable terminal text."""
    if action == "status":
        if not data.get("available"):
            return (
                "Dictionary of Dictionaries: not found.\n"
                f"Place it in ./catalog/ or set {CATALOG_ENV_VAR}=<path>."
            )
        ver = f" {data['version']}" if data.get("version") else ""
        return (
            f"Dictionary of Dictionaries{ver} ({data.get('source_kind')})\n"
            f"  Path:       {data.get('root')}\n"
            f"  Modules:    {data.get('module_count')}\n"
            f"  References: {data.get('reference_count')} ({data.get('folder_count')} in working folder)\n"
            f"  Native:     {'yes' if data.get('has_uypo') else 'json-only'} | "
            f"Builder: {'yes' if data.get('has_builder') else 'no'}"
        )

    if isinstance(data, dict):
        return json.dumps(data, indent=2, ensure_ascii=False)

    if not isinstance(data, list):
        return str(data)

    if not data:
        return "(no matches)"

    lines: list[str] = []
    for item in data:
        if not isinstance(item, dict):
            lines.append(f"  - {item}")
            continue
        if "Signature" in item and "Owner" in item:
            lines.append(f"  - [{item['Owner']}] {item['Signature']}")
        elif "Line" in item and "Title" in item:
            lines.append(f"  - {item.get('Name')} ({item.get('Path')}:{item.get('Line')}): {item.get('Title')}")
        elif "Version" in item and "Exports" in item:
            exports = item.get("Exports") or []
            preview = ", ".join(str(x) for x in exports[:6])
            if len(exports) > 6:
                preview += f", ... (+{len(exports) - 6})"
            lines.append(
                f"  - {item.get('Name')}@{item.get('Version')} [{item.get('Root', '?')}] — {item.get('Summary', '')}"
            )
            if preview:
                lines.append(f"      Exports: {preview}")
        else:
            name = item.get("Name", "?")
            root = item.get("Root", "")
            path = item.get("Path", "")
            summary = item.get("Summary", "")
            tag = f"[{root}] " if root else ""
            lines.append(f"  - {name} {tag}({path})")
            if summary:
                lines.append(f"      {summary}")
    return "\n".join(lines)


CATALOG_HELP = (
    "Catalog commands (read-only; never imports into workspace):\n"
    "  status                          Show catalog path, edition, and counts\n"
    "  folder                          List working reference dictionaries\n"
    "  modules                         List indexed native Uypocode modules\n"
    "  search <term>                   Search topics, names, paths, and summaries\n"
    "  locate <term> [Source]          Find Markdown sections / legacy relations\n"
    "  providers <Symbol>              Exact exported symbol owners\n"
    "  ops <Symbol> [Name@Version]     Public function/relation signatures & effects\n"
    "  versions <Module_Name>          List indexed versions of a module\n"
    "  preview <Module> [Version]      Preview dependency order & missing grants\n"
    "  back                            Return to previous menu"
)


def execute_catalog_command(
    catalog: CatalogDatabase,
    command_line: str,
    *,
    active_pins: Sequence[str] = (),
) -> tuple[str, Any]:
    """Parse and run a single interactive/CLI catalog command."""
    text = command_line.strip()
    if not text or text.lower() in ("help", "?"):
        return ("help", CATALOG_HELP)
    cmd, _, rest = text.partition(" ")
    low = cmd.lower()
    arg = rest.strip()

    if low == "status":
        return ("status", catalog.summary())
    if not catalog.available:
        raise ValueError(
            "Dictionary of Dictionaries is not available. Place it in ./catalog/ or set UYPOCESSOR_CATALOG_DIR."
        )
    if low == "folder":
        return ("folder", catalog.folder())
    if low == "modules":
        return ("modules", catalog.modules())
    if low in ("refs", "references"):
        return ("references", catalog.references())
    if low == "search":
        if not arg:
            raise ValueError("Usage: search <term>")
        return ("search", catalog.search(arg))
    if low == "locate":
        if not arg:
            raise ValueError("Usage: locate <term> [Source]")
        # Allow "locate virtual shadow | Ted" or "locate feedback Systems_Spec"
        if "|" in arg:
            q, _, src = arg.partition("|")
            return ("locate", catalog.locate(q.strip(), src.strip() or None))
        tokens = arg.rsplit(" ", 1)
        if len(tokens) == 2 and any(r.get("Name") == tokens[1] for r in catalog.references()):
            return ("locate", catalog.locate(tokens[0].strip(), tokens[1].strip()))
        return ("locate", catalog.locate(arg))
    if low == "providers":
        if not arg:
            raise ValueError("Usage: providers <ExactSymbol>")
        return ("providers", catalog.providers(arg))
    if low in ("ops", "operations"):
        if not arg:
            raise ValueError("Usage: ops <Symbol> [Name@Version]")
        parts = arg.split()
        sym = parts[0]
        owner = parts[1] if len(parts) > 1 else None
        return ("operations", catalog.operations(sym, owner))
    if low == "versions":
        if not arg:
            raise ValueError("Usage: versions <Module_Name>")
        return ("versions", catalog.versions(arg))
    if low == "preview":
        if not arg:
            raise ValueError("Usage: preview <Module_Name> [Version]")
        parts = arg.split()
        mod = parts[0]
        pin = parts[1] if len(parts) > 1 else None
        return ("preview", catalog.preview(mod, pin=pin, active=active_pins))
    raise ValueError(f"Unknown catalog command {cmd!r}. Type 'help' for catalog commands.")
