"""Portable path configuration and ecosystem discovery for Uypocessor.

Replaces hardcoded local directory paths with configurable environment variables,
manifest-declared relative paths, and portable sibling discovery across a
multi-project Uypocode layout (e.g., ``Dictionaries/``, ``Programs/``,
``Uypocesser/``, ``Uyportal/``).
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any, Sequence

ENV_HOME = "UYPOCESSOR_HOME"
ENV_DICT_PATHS = "UYPOCESSOR_DICT_PATHS"
ENV_CATALOG_DIR = "UYPOCESSOR_CATALOG_DIR"
ENV_APP_PATHS = "UYPOCESSOR_APP_PATHS"
ENV_WORKSPACE_DIR = "UYPOCESSOR_WORKSPACE_DIR"

PACKAGE_HOME_DIR = Path(__file__).resolve().parents[1]


def split_env_paths(var_name: str) -> tuple[Path, ...]:
    """Parse an OS path-separator-delimited environment variable into Paths."""
    raw = os.environ.get(var_name, "").strip()
    if not raw:
        return ()
    out: list[Path] = []
    for piece in raw.split(os.pathsep):
        cleaned = piece.strip().strip('"').strip("'")
        if cleaned:
            out.append(Path(cleaned))
    return tuple(out)


def _dedupe_paths(paths: Sequence[Path], *, require_dir: bool = False) -> tuple[Path, ...]:
    seen: set[Path] = set()
    result: list[Path] = []
    for raw in paths:
        try:
            resolved = raw.resolve()
        except OSError:
            continue
        if require_dir and not resolved.is_dir():
            continue
        if resolved not in seen:
            seen.add(resolved)
            result.append(resolved)
    return tuple(result)


def resolve_home_dir(home_dir: str | Path | None = None) -> Path:
    """Resolve the Uypocessor home root (explicit arg > UYPOCESSOR_HOME > package root)."""
    if home_dir is not None:
        return Path(home_dir).resolve()
    env_val = os.environ.get(ENV_HOME, "").strip()
    if env_val:
        return Path(env_val).resolve()
    return PACKAGE_HOME_DIR


@dataclass(frozen=True)
class PathConfig:
    """Resolved portable directory configuration for a Uypocessor runtime."""

    home_dir: Path
    ecosystem_root: Path
    dictionary_paths: tuple[Path, ...]
    catalog_paths: tuple[Path, ...]
    app_paths: tuple[Path, ...]
    workspace_dir: Path

    def to_dict(self) -> dict[str, Any]:
        return {
            "home_dir": str(self.home_dir),
            "ecosystem_root": str(self.ecosystem_root),
            "dictionary_paths": [str(p) for p in self.dictionary_paths],
            "catalog_paths": [str(p) for p in self.catalog_paths],
            "app_paths": [str(p) for p in self.app_paths],
            "workspace_dir": str(self.workspace_dir),
        }


def resolve_path_config(
    home_dir: str | Path | None = None,
    *,
    manifest: dict[str, Any] | None = None,
    extra_dict_paths: Sequence[str | Path] = (),
    extra_app_paths: Sequence[str | Path] = (),
    catalog_dir: str | Path | None = None,
    include_ecosystem: bool = True,
) -> PathConfig:
    """Compute portable search roots for dictionaries, catalogs, apps, and workspaces."""
    home = resolve_home_dir(home_dir)
    ecosystem = home.parent
    manifest_cfg = manifest if isinstance(manifest, dict) else {}

    # 1. Dictionary search paths
    dict_candidates: list[Path] = []
    for p in extra_dict_paths:
        dict_candidates.append(Path(p))
    dict_candidates.extend(split_env_paths(ENV_DICT_PATHS))
    for rel in manifest_cfg.get("dictionary_paths") or ["dictionaries"]:
        text = str(rel or "").strip()
        if text:
            p = Path(text)
            dict_candidates.append(p if p.is_absolute() else (home / p))
    dict_candidates.append(PACKAGE_HOME_DIR / "dictionaries")
    dictionary_paths = _dedupe_paths(dict_candidates, require_dir=True)

    # 2. Catalog lookup paths
    catalog_candidates: list[Path] = []
    if catalog_dir is not None:
        catalog_candidates.append(Path(catalog_dir))
    env_cat = os.environ.get(ENV_CATALOG_DIR, "").strip()
    if env_cat:
        catalog_candidates.append(Path(env_cat))
    catalog_candidates.append(home / "catalog")
    raw_cat = manifest_cfg.get("catalog_paths")
    if isinstance(raw_cat, list):
        for rel in raw_cat:
            text = str(rel or "").strip()
            if text:
                p = Path(text)
                catalog_candidates.append(p if p.is_absolute() else (home / p))
    if include_ecosystem:
        catalog_candidates.append(ecosystem / "Dictionaries")
        catalog_candidates.append(PACKAGE_HOME_DIR.parent / "Dictionaries")
    catalog_paths = _dedupe_paths(catalog_candidates, require_dir=False)

    # 3. Application / program discovery paths
    app_candidates: list[Path] = []
    uypos_rel = str(manifest_cfg.get("uypos_dir") or "uypos").strip()
    if uypos_rel:
        p = Path(uypos_rel)
        app_candidates.append(p if p.is_absolute() else (home / p))
    app_candidates.append(home / "examples")
    raw_apps = manifest_cfg.get("app_paths")
    if isinstance(raw_apps, list):
        for rel in raw_apps:
            text = str(rel or "").strip()
            if text:
                p = Path(text)
                app_candidates.append(p if p.is_absolute() else (home / p))
    app_candidates.extend(split_env_paths(ENV_APP_PATHS))
    for p in extra_app_paths:
        app_candidates.append(Path(p))
    if include_ecosystem:
        app_candidates.append(ecosystem / "Programs")
        app_candidates.append(ecosystem / "Uyportal")
    app_paths = _dedupe_paths(app_candidates, require_dir=True)

    # 4. Workspace directory
    env_ws = os.environ.get(ENV_WORKSPACE_DIR, "").strip()
    if env_ws:
        workspace_dir = Path(env_ws).resolve()
    else:
        ws_rel = str(manifest_cfg.get("workspace_dir") or "workspace").strip()
        ws_p = Path(ws_rel)
        workspace_dir = (ws_p if ws_p.is_absolute() else (home / ws_p)).resolve()

    return PathConfig(
        home_dir=home,
        ecosystem_root=ecosystem,
        dictionary_paths=dictionary_paths,
        catalog_paths=catalog_paths,
        app_paths=app_paths,
        workspace_dir=workspace_dir,
    )
