"""Pluggable application adapters for the universal Uypocessor engine.

Separates application-specific interaction conventions (such as the
``World_Interface`` RPG/simulation contract used by Animals and Offline) from
the application-independent processor core.
"""
from __future__ import annotations

from typing import Any, Protocol, Sequence

from .generic import GenericAppAdapter
from .world_interface import (
    WORLD_BUILD_CUES,
    WORLD_INTERFACE_DICTIONARY_RANK,
    WORLD_SOCIAL_CUES,
    WorldInterfaceAdapter,
    build_world_chunks,
    build_world_proposal_expr,
    compact_world_core,
    compact_world_object,
)


class ApplicationAdapter(Protocol):
    """Protocol implemented by application interaction adapters."""

    name: str

    def matches(self, session: Any) -> bool:
        """Return True if this adapter should handle ``session`` in ``auto`` mode."""

    def initialize(self, session: Any) -> dict[str, Any]:
        """Run initial entry hook (if any) and return the initial structured view."""

    def view(self, session: Any) -> dict[str, Any]:
        """Return a read-only structured view of the loaded application."""

    def context(self, session: Any) -> dict[str, Any]:
        """Return rich read-only context including workspace vocabulary."""

    def preview(self, session: Any, text: str) -> dict[str, Any]:
        """Preview a command or expression read-only without mutating state."""

    def offline_turn(self, session: Any, cleaned: list[str]) -> dict[str, Any]:
        """Execute a deterministic turn without an LLM provider."""

    def compact_context(
        self,
        session: Any,
        inputs: Sequence[str],
        full_ctx: dict[str, Any],
        open_notes: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], list[tuple[str, int, Any]]]:
        """Produce a token-budgeted core context plus prioritized semantic chunks."""


_ADAPTER_REGISTRY: dict[str, ApplicationAdapter] = {
    "generic": GenericAppAdapter(),
    "world_interface": WorldInterfaceAdapter(),
}


def register_adapter(adapter: ApplicationAdapter) -> None:
    """Register a custom application adapter by name."""
    key = str(getattr(adapter, "name", "")).strip().lower()
    if not key:
        raise ValueError("Adapter must define a non-empty 'name'.")
    _ADAPTER_REGISTRY[key] = adapter


def get_adapter(name: str) -> ApplicationAdapter:
    """Look up a registered adapter by name."""
    key = str(name or "").strip().lower()
    if key not in _ADAPTER_REGISTRY:
        available = ", ".join(sorted(_ADAPTER_REGISTRY))
        raise ValueError(f"Unknown adapter {name!r}. Registered adapters: {available}")
    return _ADAPTER_REGISTRY[key]


def resolve_adapter_for_session(session: Any, requested: str | None = None) -> ApplicationAdapter:
    """Select an adapter from explicit name, manifest interface hint, or live capability probe."""
    name = (requested or "").strip().lower()
    if not name or name == "auto":
        manifest = getattr(session, "app_manifest", None)
        if manifest is not None:
            hint = str(getattr(manifest.interface, "adapter", "auto") or "auto").strip().lower()
            if hint and hint != "auto":
                return get_adapter(hint)
        # In auto mode, check specialized adapters before falling back to generic.
        for key, adapter in _ADAPTER_REGISTRY.items():
            if key == "generic":
                continue
            if adapter.matches(session):
                return adapter
        return _ADAPTER_REGISTRY["generic"]
    return get_adapter(name)


__all__ = [
    "ApplicationAdapter",
    "GenericAppAdapter",
    "WORLD_BUILD_CUES",
    "WORLD_INTERFACE_DICTIONARY_RANK",
    "WORLD_SOCIAL_CUES",
    "WorldInterfaceAdapter",
    "build_world_chunks",
    "build_world_proposal_expr",
    "compact_world_core",
    "compact_world_object",
    "get_adapter",
    "register_adapter",
    "resolve_adapter_for_session",
]
