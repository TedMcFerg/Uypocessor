"""Standardized Application Manifest loader (v2 + backwards-compatible v1).

Supports:
- **Manifest v2** (``app_manifest.json``, ``"manifest_version": 2``): universal,
  application-independent declaration of language version/mode, dictionary
  dependencies, kernel profile selection, capabilities, entry/initialization,
  declarative interface hooks, persistence settings, and UI metadata.
- **Manifest v1** (``World_Manifest.json``, ``"manifest_version": 1``): legacy
  manifest format used by Animals / Farm Haven and Offline, normalized cleanly
  into the same ``AppManifest`` representation with zero breaking changes.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any

MANIFEST_FILENAMES: tuple[str, ...] = ("app_manifest.json", "World_Manifest.json")
SUPPORTED_LANGUAGES: frozenset[str] = frozenset({"6.0", "6.1", "7.0"})
SUPPORTED_MODES: frozenset[str] = frozenset({"Strict", "Guided", "Open"})
SUPPORTED_PERSISTENCE_BACKENDS: frozenset[str] = frozenset({"sqlite_journal", "memory"})

SUPPORTED_CAPABILITIES: frozenset[str] = frozenset({
    # Core runtime & workspace capabilities (v1 + v2)
    "stateful_workspace",
    "instance_references",
    "relations",
    "records",
    "lists",
    "persistent_workspace",
    "semantic_generation",
    "productive_stalls",
    "workspace_notes",
    "snapshots",
    "transactions",
    # Legacy v1 world capability (retained for backwards compatibility)
    "adventure_context",
    # Standard v6 host broker capabilities
    "Emit",
    "Capture",
    "Clock",
    "Random",
    "Semantic_Provider",
})

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_IMPORT_PIN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:@[0-9A-Za-z._-]+)?$")


@dataclass(frozen=True)
class LanguageSpec:
    name: str = "Uypocode"
    version: str = "6.1"
    mode: str = "Strict"


@dataclass(frozen=True)
class KernelSelection:
    profile: str | None = None
    provider: str | None = None
    model: str | None = None
    confidence_threshold: float | None = None
    max_steps: int | None = None


@dataclass(frozen=True)
class DictionarySpec:
    paths: tuple[Path, ...] = ()
    preload: tuple[Path, ...] = ()
    imports: tuple[str, ...] = ()
    allow_shared_library: bool = True


@dataclass(frozen=True)
class EntrySpec:
    files: tuple[Path, ...] = ()
    init_function: str | None = None
    init_args: tuple[Any, ...] = ()


@dataclass(frozen=True)
class InterfaceHooks:
    """Declarative Uypocode entry-point names for an application.

    Allows a brand-new application built only from ``.uypo`` files and a
    manifest to define its own view, context, preview, and command functions
    without modifying Uypocessor Python code.
    """

    adapter: str = "auto"  # "auto" | "generic" | "world_interface" | custom registered name
    view_function: str | None = None
    context_function: str | None = None
    command_function: str | None = None
    preview_function: str | None = None
    state_function: str | None = None
    actions_function: str | None = None


@dataclass(frozen=True)
class CapabilitiesSpec:
    required: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()


@dataclass(frozen=True)
class PersistenceSpec:
    backend: str = "sqlite_journal"
    default_workspace: str | None = None
    auto_resume: bool = True


@dataclass(frozen=True)
class UISpec:
    render_html: bool = False
    renderer_function: str | None = None
    theme: str = "default"
    palette: dict[str, Any] | None = None


@dataclass(frozen=True)
class AppManifest:
    """Normalized representation of a v1 or v2 Uypocode application manifest."""

    manifest_version: int
    id: str
    name: str
    version: str
    description: str
    kind: str  # "app" | "world" | "simulation" | "tool" | "library"
    root: Path
    manifest_path: Path
    language: LanguageSpec
    kernel: KernelSelection
    dictionaries: DictionarySpec
    entry: EntrySpec
    interface: InterfaceHooks
    capabilities: CapabilitiesSpec
    persistence: PersistenceSpec
    ui: UISpec
    tags: tuple[str, ...]
    raw: dict[str, Any]

    def ordered_files(self) -> tuple[Path, ...]:
        """Return ordered local ``.uypo`` files to load (preloaded dependencies then entry files)."""
        return (*self.dictionaries.preload, *self.entry.files)

    def extra_dict_paths(self) -> tuple[Path, ...]:
        """Return existing dictionary search roots declared by or bundled with this app."""
        seen: set[Path] = set()
        out: list[Path] = []
        for p in self.dictionaries.paths:
            rp = p.resolve()
            if rp.is_dir() and rp not in seen:
                seen.add(rp)
                out.append(rp)
        default_dir = (self.root / "dictionaries").resolve()
        if default_dir.is_dir() and default_dir not in seen:
            out.append(default_dir)
        return tuple(out)

    def resolved_workspace(self) -> Path | None:
        if self.persistence.backend == "memory" or not self.persistence.default_workspace:
            return None
        ws = Path(self.persistence.default_workspace)
        return ws.resolve() if ws.is_absolute() else (self.root / ws).resolve()

    def to_dict(self) -> dict[str, Any]:
        return {
            "manifest_version": self.manifest_version,
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "kind": self.kind,
            "root": str(self.root),
            "manifest_path": str(self.manifest_path),
            "language": {
                "name": self.language.name,
                "version": self.language.version,
                "mode": self.language.mode,
            },
            "kernel": {
                "profile": self.kernel.profile,
                "provider": self.kernel.provider,
                "model": self.kernel.model,
                "confidence_threshold": self.kernel.confidence_threshold,
                "max_steps": self.kernel.max_steps,
            },
            "dictionaries": {
                "paths": [str(p) for p in self.dictionaries.paths],
                "preload": [str(p) for p in self.dictionaries.preload],
                "imports": list(self.dictionaries.imports),
                "allow_shared_library": self.dictionaries.allow_shared_library,
            },
            "entry": {
                "files": [str(p) for p in self.entry.files],
                "init_function": self.entry.init_function,
                "init_args": list(self.entry.init_args),
            },
            "interface": {
                "adapter": self.interface.adapter,
                "view_function": self.interface.view_function,
                "context_function": self.interface.context_function,
                "command_function": self.interface.command_function,
                "preview_function": self.interface.preview_function,
                "state_function": self.interface.state_function,
                "actions_function": self.interface.actions_function,
            },
            "capabilities": {
                "required": list(self.capabilities.required),
                "optional": list(self.capabilities.optional),
            },
            "persistence": {
                "backend": self.persistence.backend,
                "default_workspace": self.persistence.default_workspace,
                "auto_resume": self.persistence.auto_resume,
            },
            "ui": {
                "render_html": self.ui.render_html,
                "renderer_function": self.ui.renderer_function,
                "theme": self.ui.theme,
                "palette": dict(self.ui.palette or {}),
            },
            "tags": list(self.tags),
        }


def find_manifest_in_dir(directory: Path) -> Path | None:
    """Locate ``app_manifest.json`` (preferred) or ``World_Manifest.json`` in ``directory``."""
    base = directory.resolve()
    if not base.is_dir():
        return None
    for name in MANIFEST_FILENAMES:
        candidate = base / name
        if candidate.is_file():
            return candidate
    return None


def find_manifest_for_target(target: Path) -> Path | None:
    """Locate a manifest file for a manifest path, directory, or nested ``.uypo`` file."""
    resolved = target.resolve()
    if resolved.is_dir():
        return find_manifest_in_dir(resolved)
    if resolved.suffix.lower() == ".json" and resolved.is_file():
        return resolved
    for parent in (resolved.parent, resolved.parent.parent):
        found = find_manifest_in_dir(parent)
        if found is not None:
            return found
    return None


def _resolve_contained_uypo(root: Path, rel_name: Any, *, label: str = "Uypocode file") -> Path:
    if not isinstance(rel_name, str) or not rel_name.strip() or Path(rel_name).is_absolute():
        raise ValueError(f"Expected a relative Uypocode path for {label}: {rel_name!r}")
    path = (root / rel_name).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != ".uypo" or not path.is_file():
        raise ValueError(f"Invalid or missing Uypocode file in manifest: {rel_name}")
    return path


def _resolve_contained_dir(root: Path, rel_name: Any) -> Path:
    if not isinstance(rel_name, str) or not rel_name.strip() or Path(rel_name).is_absolute():
        raise ValueError(f"Expected a relative dictionary directory path: {rel_name!r}")
    path = (root / rel_name).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"Dictionary path escapes application root: {rel_name!r}")
    return path


def _validate_opt_ident(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _IDENT_RE.match(value.strip()):
        raise ValueError(f"Invalid manifest {field_name}: {value!r}")
    return value.strip()


def _parse_capabilities(raw_caps: Any, *, require_list: bool = False) -> CapabilitiesSpec:
    if raw_caps is None:
        if require_list:
            raise ValueError("Expected a list of required capabilities.")
        return CapabilitiesSpec()
    if not isinstance(raw_caps, dict):
        raise ValueError("Manifest 'capabilities' must be a JSON object.")
    raw_req = raw_caps.get("required")
    if raw_req is None:
        if require_list:
            raise ValueError("Expected a list of required capabilities.")
        req_list: list[str] = []
    elif isinstance(raw_req, list) and all(isinstance(x, str) for x in raw_req):
        req_list = list(raw_req)
    else:
        raise ValueError("Expected a list of required capabilities.")

    missing = set(req_list) - SUPPORTED_CAPABILITIES
    if missing:
        raise ValueError("Unsupported capabilities: " + ", ".join(sorted(missing)))

    raw_opt = raw_caps.get("optional") or []
    if not isinstance(raw_opt, list) or not all(isinstance(x, str) for x in raw_opt):
        raise ValueError("Expected a list of optional capabilities.")
    return CapabilitiesSpec(required=tuple(req_list), optional=tuple(raw_opt))


def _parse_ui(raw_ui: Any) -> UISpec:
    if not isinstance(raw_ui, dict):
        return UISpec()
    renderer = raw_ui.get("renderer_function") or raw_ui.get("room_renderer")
    if renderer is not None:
        renderer = _validate_opt_ident(renderer, "ui.renderer_function")
    palette = raw_ui.get("palette") if isinstance(raw_ui.get("palette"), dict) else {}
    return UISpec(
        render_html=bool(raw_ui.get("render_html", False)),
        renderer_function=renderer,
        theme=str(raw_ui.get("theme") or "default").strip(),
        palette=dict(palette),
    )


def _load_v1(spec: dict[str, Any], manifest_path: Path, override_entry: Path | None) -> AppManifest:
    root = manifest_path.parent
    if spec.get("language") != "Uypocode" or spec.get("language_version") not in SUPPORTED_LANGUAGES:
        raise ValueError("Unsupported manifest language or version.")
    entry_fn = _validate_opt_ident(spec.get("entry_function"), "entry_function")
    caps = _parse_capabilities(spec.get("capabilities"), require_list=False)

    dependencies = spec.get("dependencies")
    if not isinstance(dependencies, list):
        raise ValueError("Expected an ordered list of dependencies.")
    preload = tuple(_resolve_contained_uypo(root, dep, label="dependency") for dep in dependencies)

    if override_entry is not None:
        entry_resolved = override_entry.resolve()
        if entry_resolved.suffix.lower() != ".uypo" or not entry_resolved.is_file():
            raise ValueError(f"Invalid or missing Uypocode file: {override_entry}")
        entry_files = (entry_resolved,)
    else:
        entry_files = (_resolve_contained_uypo(root, spec.get("entry"), label="entry"),)

    all_files = (*preload, *entry_files)
    if len(set(all_files)) != len(all_files):
        raise ValueError("Each program file must be loaded only once.")

    dict_paths = ((root / "dictionaries").resolve(),) if (root / "dictionaries").is_dir() else ()
    name = str(spec.get("name") or root.name).strip()
    slug = re.sub(r"[^a-z0-9_-]+", "_", name.lower()).strip("_") or "world"

    return AppManifest(
        manifest_version=1,
        id=str(spec.get("id") or slug).strip(),
        name=name,
        version=str(spec.get("version") or "0.1.0").strip(),
        description=str(spec.get("description") or "").strip(),
        kind="world",
        root=root,
        manifest_path=manifest_path,
        language=LanguageSpec(name="Uypocode", version=str(spec["language_version"]), mode="Strict"),
        kernel=KernelSelection(profile=None),
        dictionaries=DictionarySpec(paths=dict_paths, preload=preload, imports=(), allow_shared_library=True),
        entry=EntrySpec(files=entry_files, init_function=entry_fn, init_args=()),
        interface=InterfaceHooks(adapter="auto"),
        capabilities=caps,
        persistence=PersistenceSpec(backend="sqlite_journal", default_workspace=None, auto_resume=True),
        ui=_parse_ui(spec.get("ui")),
        tags=("world", "manifest"),
        raw=spec,
    )


def _load_v2(spec: dict[str, Any], manifest_path: Path, override_entry: Path | None) -> AppManifest:
    root = manifest_path.parent

    # 1. Language spec (supports object or flat fields)
    lang_raw = spec.get("language")
    if isinstance(lang_raw, dict):
        lang_name = str(lang_raw.get("name") or "Uypocode").strip()
        lang_ver = str(lang_raw.get("version") or "6.1").strip()
        lang_mode = str(lang_raw.get("mode") or "Strict").strip()
    elif isinstance(lang_raw, str):
        lang_name = lang_raw.strip()
        lang_ver = str(spec.get("language_version") or "6.1").strip()
        lang_mode = str(spec.get("mode") or "Strict").strip()
    else:
        lang_name, lang_ver, lang_mode = "Uypocode", "6.1", "Strict"

    if lang_name != "Uypocode" or lang_ver not in SUPPORTED_LANGUAGES:
        raise ValueError(f"Unsupported manifest language or version: {lang_name!r} {lang_ver!r}")
    if lang_mode not in SUPPORTED_MODES:
        raise ValueError(f"Unsupported manifest language mode: {lang_mode!r}")

    # 2. Kernel selection
    kernel_raw = spec.get("kernel")
    if isinstance(kernel_raw, str):
        kernel = KernelSelection(profile=kernel_raw.strip() or None)
    elif isinstance(kernel_raw, dict):
        raw_thresh = kernel_raw.get("confidence_threshold")
        thresh = float(raw_thresh) if isinstance(raw_thresh, (int, float)) and not isinstance(raw_thresh, bool) else None
        if thresh is not None and not (0.0 <= thresh <= 1.0):
            raise ValueError("kernel.confidence_threshold must be between 0.0 and 1.0.")
        raw_steps = kernel_raw.get("max_steps")
        max_steps = int(raw_steps) if isinstance(raw_steps, int) and not isinstance(raw_steps, bool) else None
        if max_steps is not None and max_steps < 1:
            raise ValueError("kernel.max_steps must be positive.")
        raw_profile = kernel_raw.get("profile")
        raw_provider = kernel_raw.get("provider")
        raw_model = kernel_raw.get("model")
        kernel = KernelSelection(
            profile=str(raw_profile).strip() if isinstance(raw_profile, str) and raw_profile.strip() else None,
            provider=str(raw_provider).strip() if isinstance(raw_provider, str) and raw_provider.strip() else None,
            model=str(raw_model).strip() if isinstance(raw_model, str) and raw_model.strip() else None,
            confidence_threshold=thresh,
            max_steps=max_steps,
        )
    else:
        kernel = KernelSelection()

    # 3. Dictionaries spec
    dicts_raw = spec.get("dictionaries")
    if dicts_raw is None:
        dicts_raw = {}
    if not isinstance(dicts_raw, dict):
        raise ValueError("Manifest 'dictionaries' must be a JSON object.")

    raw_paths = dicts_raw.get("paths") or []
    if not isinstance(raw_paths, list):
        raise ValueError("Manifest 'dictionaries.paths' must be a list.")
    dict_paths = tuple(_resolve_contained_dir(root, p) for p in raw_paths)

    raw_preload = dicts_raw.get("preload")
    if raw_preload is None:
        raw_preload = spec.get("dependencies") or []
    if not isinstance(raw_preload, list):
        raise ValueError("Manifest 'dictionaries.preload' must be a list.")
    preload = tuple(_resolve_contained_uypo(root, dep, label="dictionary preload") for dep in raw_preload)

    raw_imports = dicts_raw.get("imports") or []
    if not isinstance(raw_imports, list) or not all(isinstance(x, str) and _IMPORT_PIN_RE.match(x.strip()) for x in raw_imports):
        raise ValueError("Manifest 'dictionaries.imports' must be a list of 'Name' or 'Name@Version' pins.")
    imports = tuple(x.strip() for x in raw_imports)
    allow_shared = bool(dicts_raw.get("allow_shared_library", True))

    # 4. Entry & initialization spec
    entry_raw = spec.get("entry")
    if isinstance(entry_raw, str):
        raw_entry_files: list[Any] = [entry_raw]
        init_fn = _validate_opt_ident(spec.get("entry_function"), "entry_function")
        init_args: tuple[Any, ...] = ()
    elif isinstance(entry_raw, dict):
        files_field = entry_raw.get("files")
        if files_field is None and isinstance(entry_raw.get("file"), str):
            files_field = [entry_raw["file"]]
        if files_field is None:
            files_field = []
        if not isinstance(files_field, list):
            raise ValueError("Manifest 'entry.files' must be a list.")
        raw_entry_files = files_field
        init_fn = _validate_opt_ident(
            entry_raw.get("init_function", spec.get("entry_function")),
            "entry.init_function",
        )
        raw_args = entry_raw.get("init_args") or []
        if not isinstance(raw_args, list):
            raise ValueError("Manifest 'entry.init_args' must be a list.")
        init_args = tuple(raw_args)
    else:
        raise ValueError("Manifest 'entry' must be a relative .uypo path or an object with 'files'.")

    if override_entry is not None:
        entry_resolved = override_entry.resolve()
        if entry_resolved.suffix.lower() != ".uypo" or not entry_resolved.is_file():
            raise ValueError(f"Invalid or missing Uypocode file: {override_entry}")
        entry_files = (entry_resolved,)
    else:
        entry_files = tuple(_resolve_contained_uypo(root, f, label="entry") for f in raw_entry_files)

    all_files = (*preload, *entry_files)
    if not all_files:
        raise ValueError("Manifest must declare at least one Uypocode file in 'entry' or 'dictionaries.preload'.")
    if len(set(all_files)) != len(all_files):
        raise ValueError("Each program file must be loaded only once.")

    # 5. Declarative application interface hooks
    iface_raw = spec.get("interface")
    if iface_raw is None:
        iface_raw = {}
    if not isinstance(iface_raw, dict):
        raise ValueError("Manifest 'interface' must be a JSON object.")
    iface = InterfaceHooks(
        adapter=str(iface_raw.get("adapter") or "auto").strip(),
        view_function=_validate_opt_ident(iface_raw.get("view_function"), "interface.view_function"),
        context_function=_validate_opt_ident(iface_raw.get("context_function"), "interface.context_function"),
        command_function=_validate_opt_ident(iface_raw.get("command_function"), "interface.command_function"),
        preview_function=_validate_opt_ident(iface_raw.get("preview_function"), "interface.preview_function"),
        state_function=_validate_opt_ident(iface_raw.get("state_function"), "interface.state_function"),
        actions_function=_validate_opt_ident(iface_raw.get("actions_function"), "interface.actions_function"),
    )

    # 6. Capabilities
    caps = _parse_capabilities(spec.get("capabilities"), require_list=False)

    # 7. Persistence
    pers_raw = spec.get("persistence")
    if pers_raw is None:
        pers_raw = {}
    if not isinstance(pers_raw, dict):
        raise ValueError("Manifest 'persistence' must be a JSON object.")
    backend = str(pers_raw.get("backend") or "sqlite_journal").strip()
    if backend not in SUPPORTED_PERSISTENCE_BACKENDS:
        raise ValueError(f"Unsupported persistence backend: {backend!r}")
    def_ws = pers_raw.get("default_workspace")
    if def_ws is not None and (not isinstance(def_ws, str) or not def_ws.strip()):
        raise ValueError("Manifest 'persistence.default_workspace' must be a non-empty string or null.")
    persistence = PersistenceSpec(
        backend=backend,
        default_workspace=def_ws.strip() if isinstance(def_ws, str) else None,
        auto_resume=bool(pers_raw.get("auto_resume", True)),
    )

    # 8. Metadata
    name = str(spec.get("name") or root.name).strip()
    slug = re.sub(r"[^a-z0-9_-]+", "_", name.lower()).strip("_") or "app"
    kind = str(spec.get("kind") or "app").strip().lower()
    raw_tags = spec.get("tags") or []
    tags = tuple(str(t).strip() for t in raw_tags if isinstance(t, str) and t.strip()) if isinstance(raw_tags, list) else ()

    return AppManifest(
        manifest_version=2,
        id=str(spec.get("id") or slug).strip(),
        name=name,
        version=str(spec.get("version") or "0.1.0").strip(),
        description=str(spec.get("description") or "").strip(),
        kind=kind,
        root=root,
        manifest_path=manifest_path,
        language=LanguageSpec(name=lang_name, version=lang_ver, mode=lang_mode),
        kernel=kernel,
        dictionaries=DictionarySpec(
            paths=dict_paths,
            preload=preload,
            imports=imports,
            allow_shared_library=allow_shared,
        ),
        entry=EntrySpec(files=entry_files, init_function=init_fn, init_args=init_args),
        interface=iface,
        capabilities=caps,
        persistence=persistence,
        ui=_parse_ui(spec.get("ui")),
        tags=tags or (kind, "manifest"),
        raw=spec,
    )


def load_app_manifest(
    path: str | Path,
    *,
    override_entry: Path | None = None,
) -> AppManifest:
    """Load and validate an ``app_manifest.json`` (v2) or ``World_Manifest.json`` (v1)."""
    target = Path(path).resolve()
    if target.is_dir():
        found = find_manifest_in_dir(target)
        if found is None:
            raise ValueError(f"No app_manifest.json or World_Manifest.json found in {target}")
        manifest_path = found
    else:
        manifest_path = target

    if not manifest_path.is_file():
        raise ValueError(f"Manifest file does not exist: {manifest_path}")

    try:
        spec = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid manifest {manifest_path}: {exc}") from exc

    if not isinstance(spec, dict):
        raise ValueError(f"Manifest must be a JSON object: {manifest_path}")

    version = spec.get("manifest_version")
    if version == 1:
        return _load_v1(spec, manifest_path, override_entry)
    if version == 2:
        return _load_v2(spec, manifest_path, override_entry)
    raise ValueError(f"Unsupported manifest_version {version!r}. Expected 1 or 2.")


def manifest_to_v1_files(manifest: AppManifest) -> tuple[dict[str, Any], list[Path]]:
    """Return ``(raw_spec, ordered_files)`` for backwards-compatible v1 callers."""
    return manifest.raw, list(manifest.ordered_files())
