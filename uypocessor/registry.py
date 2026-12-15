"""Discovery and scaffolding registry for Uypocessor kernels, runnable Uypos, and workspaces."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any, Sequence

from .app_manifest import find_manifest_in_dir, load_app_manifest
from .paths import resolve_path_config

_META_RE = re.compile(r"^\s*//\s*@uypo-([a-zA-Z0-9_-]+)\s*:\s*(.+?)\s*$")
_IDENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]*$")


@dataclass(frozen=True)
class KernelProfileInfo:
    """Summary of an available kernel profile."""

    id: str
    name: str
    version: str
    description: str
    provider: str
    model: str | None
    mode: str
    manifest_path: Path
    is_default: bool = False
    guardrails: tuple[str, ...] = ()


@dataclass(frozen=True)
class UypoEntry:
    """A discoverable runnable Uypo script, app, project, or manifest world."""

    id: str
    title: str
    kind: str  # "app" | "script" | "project" | "world"
    path: Path
    rel_path: str
    description: str = ""
    preferred_kernel: str | None = None
    tags: tuple[str, ...] = ()
    source_group: str = "uypos"  # "uypos" | "examples"


@dataclass(frozen=True)
class WorkspaceEntry:
    """An existing saved SQLite workspace file."""

    name: str
    path: Path
    size_bytes: int
    modified_iso: str


def _parse_uypo_headers(path: Path) -> dict[str, str]:
    """Read leading ``// @uypo-<key>: <value>`` comment metadata from a ``.uypo`` file."""
    meta: dict[str, str] = {}
    try:
        with path.open("r", encoding="utf-8-sig") as handle:
            for idx, line in enumerate(handle):
                if idx >= 30:
                    break
                stripped = line.strip()
                if not stripped:
                    continue
                m = _META_RE.match(line)
                if m:
                    meta[m.group(1).lower()] = m.group(2).strip()
                    continue
                if stripped.startswith("//"):
                    continue
                break
    except OSError:
        pass
    return meta


def _load_manifest_dict(manifest_path: Path) -> dict[str, Any]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        raise ValueError(f"Kernel manifest must be a JSON object: {manifest_path}")
    return raw


def _profile_from_manifest(
    kernel_id: str,
    manifest_path: Path,
    *,
    is_default: bool = False,
) -> KernelProfileInfo:
    data = _load_manifest_dict(manifest_path)
    llm = data.get("llm") if isinstance(data.get("llm"), dict) else {}
    pipe = data.get("pipeline") if isinstance(data.get("pipeline"), dict) else {}
    guardrails_raw = data.get("guardrails")
    guardrails = tuple(str(g) for g in guardrails_raw) if isinstance(guardrails_raw, list) else ()
    raw_model = llm.get("model")
    model = str(raw_model).strip() if isinstance(raw_model, str) and raw_model.strip() else None
    return KernelProfileInfo(
        id=str(data.get("id") or kernel_id).strip(),
        name=str(data.get("name") or kernel_id).strip(),
        version=str(data.get("kernel_version") or "0.1.0").strip(),
        description=str(data.get("description") or "").strip(),
        provider=str(llm.get("provider") or "ollama").strip(),
        model=model,
        mode=str(pipe.get("mode") or "hybrid_option_c").strip(),
        manifest_path=manifest_path.resolve(),
        is_default=is_default,
        guardrails=guardrails,
    )


def discover_kernels(home_root: str | Path) -> list[KernelProfileInfo]:
    """List the default kernel (``kernel/``) plus all profiles in ``kernels/``."""
    root = Path(home_root).resolve()
    profiles: list[KernelProfileInfo] = []
    seen_ids: set[str] = set()

    default_manifest = root / "kernel" / "kernel_manifest.json"
    if default_manifest.is_file():
        info = _profile_from_manifest("general", default_manifest, is_default=True)
        profiles.append(info)
        seen_ids.add(info.id.lower())

    kernels_dir = root / "kernels"
    if kernels_dir.is_dir():
        for child in sorted(kernels_dir.iterdir(), key=lambda p: p.name.lower()):
            manifest: Path | None = None
            kid = child.stem if child.is_file() else child.name
            if child.is_dir() and (child / "kernel_manifest.json").is_file():
                manifest = child / "kernel_manifest.json"
            elif child.is_file() and child.suffix.lower() == ".json":
                manifest = child
            if manifest is None:
                continue
            try:
                info = _profile_from_manifest(kid, manifest, is_default=False)
            except (OSError, json.JSONDecodeError, ValueError):
                continue
            if info.id.lower() not in seen_ids:
                profiles.append(info)
                seen_ids.add(info.id.lower())

    return profiles


def resolve_kernel_manifest(home_root: str | Path, kernel_name: str) -> Path:
    """Resolve a kernel ID or explicit manifest path under ``home_root``."""
    raw = kernel_name.strip()
    if not raw:
        raise ValueError("Kernel name cannot be empty.")
    direct = Path(raw)
    if direct.is_file():
        return direct.resolve()
    if direct.is_dir() and (direct / "kernel_manifest.json").is_file():
        return (direct / "kernel_manifest.json").resolve()

    low = raw.lower()
    for profile in discover_kernels(home_root):
        if profile.id.lower() == low or profile.name.lower() == low:
            return profile.manifest_path
    available = ", ".join(p.id for p in discover_kernels(home_root)) or "(none)"
    raise ValueError(f"Unknown kernel {kernel_name!r}. Available kernels: {available}")


def _human_title(stem: str) -> str:
    return " ".join(part.capitalize() for part in re.split(r"[_\-]+", stem) if part)


def _safe_rel_path(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve())).replace("\\", "/")
    except ValueError:
        return str(path.resolve()).replace("\\", "/")


def _scan_uypo_dir(root: Path, base_dir: Path, source_group: str) -> list[UypoEntry]:
    entries: list[UypoEntry] = []
    if not base_dir.is_dir():
        return entries

    for child in sorted(base_dir.iterdir(), key=lambda p: p.name.lower()):
        if child.name.startswith(".") or child.name in ("__pycache__", "dictionaries"):
            continue
        if child.is_dir():
            manifest = find_manifest_in_dir(child)
            start = child / "start.uypo"
            if manifest is not None:
                title = _human_title(child.name)
                desc = "Manifest application bundle"
                kind = "world" if manifest.name == "World_Manifest.json" else "app"
                preferred_kernel: str | None = "world" if kind == "world" else None
                tags: tuple[str, ...] = (kind, "manifest")
                try:
                    parsed = load_app_manifest(manifest)
                    title = parsed.name or title
                    desc = parsed.description or desc
                    kind = parsed.kind or kind
                    preferred_kernel = parsed.kernel.profile or ("world" if parsed.manifest_version == 1 else None)
                    tags = parsed.tags or (kind, "manifest")
                except (OSError, ValueError):
                    try:
                        spec = json.loads(manifest.read_text(encoding="utf-8-sig"))
                        if isinstance(spec, dict):
                            title = str(spec.get("name") or spec.get("title") or title)
                            desc = str(spec.get("description") or desc)
                    except (OSError, json.JSONDecodeError):
                        pass
                entries.append(
                    UypoEntry(
                        id=f"{source_group}/{child.name}",
                        title=title,
                        kind=kind,
                        path=manifest.resolve(),
                        rel_path=_safe_rel_path(manifest, root),
                        description=desc,
                        preferred_kernel=preferred_kernel,
                        tags=tags,
                        source_group=source_group,
                    )
                )
            elif start.is_file():
                meta = _parse_uypo_headers(start)
                tags = tuple(t.strip() for t in meta.get("tags", "").split(",") if t.strip())
                entries.append(
                    UypoEntry(
                        id=f"{source_group}/{child.name}",
                        title=meta.get("title") or _human_title(child.name),
                        kind="project",
                        path=child.resolve(),
                        rel_path=_safe_rel_path(child, root),
                        description=meta.get("description") or "Persistent Uypocode project (start.uypo)",
                        preferred_kernel=meta.get("kernel") or None,
                        tags=tags or ("project",),
                        source_group=source_group,
                    )
                )
        elif child.is_file() and child.suffix.lower() == ".uypo":
            meta = _parse_uypo_headers(child)
            kind = meta.get("kind", "script").lower()
            if kind == "dictionary":
                continue
            tags = tuple(t.strip() for t in meta.get("tags", "").split(",") if t.strip())
            entries.append(
                UypoEntry(
                    id=f"{source_group}/{child.stem}",
                    title=meta.get("title") or _human_title(child.stem),
                    kind=kind if kind in ("app", "script", "world", "project") else "script",
                    path=child.resolve(),
                    rel_path=_safe_rel_path(child, root),
                    description=meta.get("description") or "Runnable Uypocode program",
                    preferred_kernel=meta.get("kernel") or None,
                    tags=tags,
                    source_group=source_group,
                )
            )
    return entries


def discover_uypos(
    home_root: str | Path,
    *,
    uypos_dir: str | Path | None = None,
    extra_app_paths: Sequence[str | Path] = (),
    include_ecosystem: bool = False,
) -> list[UypoEntry]:
    """Discover runnable Uypos from ``uypos/``, ``examples/``, and optional app roots."""
    root = Path(home_root).resolve()
    primary = Path(uypos_dir).resolve() if uypos_dir is not None else (root / "uypos")
    entries = _scan_uypo_dir(root, primary, "uypos")
    seen_dirs = {primary}
    examples_dir = (root / "examples").resolve()
    if examples_dir not in seen_dirs:
        entries.extend(_scan_uypo_dir(root, examples_dir, "examples"))
        seen_dirs.add(examples_dir)

    extra_dirs: list[Path] = [Path(p).resolve() for p in extra_app_paths]
    if include_ecosystem:
        cfg = resolve_path_config(root, extra_app_paths=extra_app_paths, include_ecosystem=True)
        extra_dirs.extend(cfg.app_paths)

    for folder in extra_dirs:
        if folder in seen_dirs or not folder.is_dir():
            continue
        seen_dirs.add(folder)
        group = folder.name.lower()
        entries.extend(_scan_uypo_dir(root, folder, group))
    return entries


def discover_apps(
    home_root: str | Path | None = None,
    *,
    extra_app_paths: Sequence[str | Path] = (),
    include_ecosystem: bool = True,
) -> list[UypoEntry]:
    """Discover all Uypocode applications across home, env ``UYPOCESSOR_APP_PATHS``, and ecosystem roots."""
    cfg = resolve_path_config(
        home_root,
        extra_app_paths=extra_app_paths,
        include_ecosystem=include_ecosystem,
    )
    return discover_uypos(
        cfg.home_dir,
        extra_app_paths=cfg.app_paths,
        include_ecosystem=False,
    )


def discover_workspaces(workspace_dir: str | Path) -> list[WorkspaceEntry]:
    """List saved ``.db`` workspaces inside ``workspace_dir`` sorted newest first."""
    base = Path(workspace_dir).resolve()
    if not base.is_dir():
        return []
    found: list[WorkspaceEntry] = []
    for path in base.glob("*.db"):
        if not path.is_file():
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        modified = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M")
        found.append(
            WorkspaceEntry(
                name=path.stem,
                path=path.resolve(),
                size_bytes=stat.st_size,
                modified_iso=modified,
            )
        )
    found.sort(key=lambda w: w.path.stat().st_mtime, reverse=True)
    return found


# ----------------------------------------------------------------------
# Safe Add-On Scaffolders (Dictionary / Uypo Script / Kernel Profile)
# ----------------------------------------------------------------------


def scaffold_dictionary(
    home_root: str | Path,
    name: str,
    *,
    category: str = "modeling",
    summary: str = "",
    version: str = "0.1.0",
) -> Path:
    """Create a starter Uypocode 6.1 strict dictionary file under ``dictionaries/<category>/``."""
    clean = name.strip()
    if not _IDENT_RE.match(clean):
        raise ValueError("Dictionary name must be a valid Uypocode identifier (e.g. Time_And_Schedules).")
    cat = category.strip().lower()
    if not _SLUG_RE.match(cat):
        raise ValueError("Category must be lowercase letters/digits/underscores (e.g. core, modeling, cognitive).")
    root = Path(home_root).resolve()
    target_dir = root / "dictionaries" / cat
    target_dir.mkdir(parents=True, exist_ok=True)
    file_path = target_dir / f"{clean.lower()}.uypo"
    if file_path.exists():
        raise ValueError(f"Dictionary file already exists: {file_path}")

    doc = summary.strip() or f"{clean.replace('_', ' ')} domain dictionary."
    content = (
        "// @uypo-kind: dictionary\n"
        f"Dictionary {clean} {{\n"
        f"    {json.dumps(doc)}\n"
        f'    Version = "{version}"\n'
        '    Language = "6.1"\n'
        "    Mode = Strict\n"
        "    Depends = []\n"
        "    Requires = []\n"
        "    Exports = [Item, Default_Item]\n"
        "\n"
        "    Boundary {\n"
        f"        Models = {json.dumps(doc)}\n"
        '        Does_Not_Grant = ["File_IO", "Network_IO", "Implicit_Mutation"]\n'
        "    }\n"
        "\n"
        "    Structure Item : Extensible {\n"
        "        Name: Text\n"
        '        Status: Text = "Ready"\n'
        "    }\n"
        "\n"
        "    Function Default_Item(Name: Text) -> Item : Pure {\n"
        '        Must Name.Trim() != "" Else "Missing_Item_Name"\n'
        "        Item.New(Name = Name.Trim())\n"
        "    }\n"
        "}\n"
    )
    file_path.write_text(content, encoding="utf-8")
    return file_path


def scaffold_uypo(
    home_root: str | Path,
    slug: str,
    *,
    title: str = "",
    description: str = "",
    preferred_kernel: str = "strict",
) -> Path:
    """Create a starter runnable Uypo script under ``uypos/<slug>.uypo``."""
    clean = slug.strip().lower().replace(" ", "_")
    if not _SLUG_RE.match(clean):
        raise ValueError("Uypo script name must start with a lowercase letter and use [a-z0-9_-].")
    root = Path(home_root).resolve()
    uypos_dir = root / "uypos"
    uypos_dir.mkdir(parents=True, exist_ok=True)
    file_path = uypos_dir / f"{clean}.uypo"
    if file_path.exists():
        raise ValueError(f"Uypo file already exists: {file_path}")

    display_title = title.strip() or _human_title(clean)
    desc = description.strip() or f"Runnable Uypocode script for {display_title}."
    content = (
        "// @uypo-kind: app\n"
        f"// @uypo-title: {display_title}\n"
        f"// @uypo-description: {desc}\n"
        f"// @uypo-kernel: {preferred_kernel.strip() or 'general'}\n"
        "// @uypo-tags: custom, starter\n"
        "\n"
        'Import Systems@"0.1.0" as S\n'
        "\n"
        f'Counter := S.Default_Stock({json.dumps(display_title)}, "units", 10, 100)\n'
        f'Banner := "{display_title} ready."\n'
        "(Banner = Banner, App = " + json.dumps(display_title) + ", Level = Counter.Level, Unit = Counter.Unit)\n"
    )
    file_path.write_text(content, encoding="utf-8")
    return file_path


def scaffold_kernel(
    home_root: str | Path,
    kernel_id: str,
    *,
    name: str = "",
    description: str = "",
    provider: str = "ollama",
    model: str | None = "ornith-1.5:9b",
    mode: str = "hybrid_option_c",
) -> Path:
    """Create a new kernel profile manifest under ``kernels/<kernel_id>/kernel_manifest.json``."""
    clean = kernel_id.strip().lower().replace(" ", "_")
    if not _SLUG_RE.match(clean):
        raise ValueError("Kernel ID must start with a lowercase letter and use [a-z0-9_-].")
    if clean == "general":
        raise ValueError("'general' is reserved for the default kernel/ manifest.")
    root = Path(home_root).resolve()
    target_dir = root / "kernels" / clean
    manifest_path = target_dir / "kernel_manifest.json"
    if manifest_path.exists():
        raise ValueError(f"Kernel profile already exists: {manifest_path}")
    target_dir.mkdir(parents=True, exist_ok=True)

    payload = {
        "id": clean,
        "kernel_version": "0.1.0",
        "protocol_version": "0.2.0",
        "language": "Uypocode",
        "supported_languages": ["6.1", "7.0"],
        "name": name.strip() or f"{_human_title(clean)} Kernel",
        "description": description.strip() or f"Custom Uypocessor kernel profile ({clean}).",
        "kernel_module": "kernel/runtime_kernel.uypo",
        "dictionary_paths": ["dictionaries"],
        "catalog_paths": ["catalog", "../Dictionaries"],
        "kernels_dir": "kernels",
        "uypos_dir": "uypos",
        "workspace_dir": "workspace",
        "default_workspace": f"workspace/{clean}.db",
        "llm": {
            "provider": provider.strip().lower() or "none",
            "model": None if (provider.strip().lower() == "none") else model,
            "context_window": 4096,
            "max_output_tokens": 768,
            "timeout_seconds": 300,
            "temperature": 0.2,
            "confidence_threshold": 0.8,
        },
        "pipeline": {
            "mode": mode.strip() or "hybrid_option_c",
            "verify_narration_against_committed_state": True,
            "revisit_open_notes_after_turn": True,
            "defer_on_block_default": False,
            "max_batch_proposals": 12,
            "max_steps": 50000,
            "max_chunk_passes": 6,
        },
        "guardrails": [
            "Uypocode is ground truth: state mutations must pass deterministic invariants.",
            "Consult Dictionary_of_Dictionaries before importing or extending modules.",
        ],
    }
    manifest_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest_path
