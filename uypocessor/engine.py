"""Common application-independent Processor Interface for the Uypocode ecosystem.

Defines a single, uniform contract for:
1. Loading programs (``app_manifest.json`` v2, ``World_Manifest.json`` v1,
   folder bundles, or standalone ``.uypo`` scripts)
2. Evaluating Uypocode expressions (committed or read-only preview)
3. Handling natural-language or command inputs (deterministic + LLM-assisted)
4. Managing persistent workspace state (view, context, state, notes, undo,
   snapshots/restore, vocabulary introspection)
5. Returning uniform structured results (``EngineResult``)

Applications interact with ``ProcessorEngine`` (or ``open_engine(...)``) without
requiring any application-specific modifications to Uypocessor's Python source.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterator, Sequence

from .adapters import ApplicationAdapter, resolve_adapter_for_session
from .app_manifest import AppManifest, find_manifest_for_target, load_app_manifest
from .kernel_engine import KernelSession, open_kernel_session
from .llm_provider import LLMProvider
from .paths import PathConfig, resolve_path_config


@dataclass(frozen=True)
class EngineResult:
    """Uniform structured result returned by all mutating/query engine operations."""

    ok: bool
    value: Any = None
    stall: dict[str, Any] | None = None
    emitted: tuple[Any, ...] = ()
    narration: str = ""
    feedback: str = ""
    perspective: str = ""
    effects: tuple[dict[str, Any], ...] = ()
    notes: tuple[dict[str, Any], ...] = ()
    surface: str = "Canonical"
    revision: int = 0
    confidence: float = 1.0
    needs_user: bool = False
    question: str = ""
    options: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["emitted"] = list(self.emitted)
        payload["effects"] = list(self.effects)
        payload["notes"] = list(self.notes)
        payload["options"] = list(self.options)
        return payload


class ProcessorEngine:
    """Universal, application-independent execution engine facade.

    Wraps an active ``KernelSession`` behind a clean, stable, domain-neutral
    API so applications (Uyportal, Animals, Offline, or brand-new ``.uypo``
    apps) never need to reach into private runtime internals.
    """

    def __init__(
        self,
        session: KernelSession,
        *,
        path_config: PathConfig | None = None,
        adapter_name: str | None = None,
    ) -> None:
        self._session = session
        if adapter_name is not None:
            self._session._adapter_name = adapter_name
        self._path_config = path_config or resolve_path_config(
            session.home.root,
            manifest=session.home.manifest,
        )
        self._snapshots: dict[str, int] = {}
        self._snapshot_seq = 0

    # --- Properties ---

    @property
    def session(self) -> KernelSession:
        return self._session

    @property
    def manifest(self) -> AppManifest | None:
        return self._session.app_manifest

    @property
    def adapter(self) -> ApplicationAdapter:
        return self._session.adapter

    @property
    def kernel_id(self) -> str:
        return self._session.home.kernel_id

    @property
    def revision(self) -> int:
        return self._session.revision

    @property
    def workspace(self) -> Any:
        return self._session.workspace

    @property
    def path_config(self) -> PathConfig:
        return self._path_config

    def close(self) -> None:
        self._session.close()

    def __enter__(self) -> ProcessorEngine:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    # --- 1. Loading Programs ---

    def load(self, target: str | Path) -> EngineResult:
        """Load an ``app_manifest.json``, ``World_Manifest.json``, folder, or ``.uypo`` file."""
        try:
            view = self._session.load_program(target)
            return EngineResult(
                ok=True,
                value=view,
                revision=self._session.revision,
                metadata={
                    "adapter": self.adapter.name,
                    "kernel": self.kernel_id,
                    "manifest_id": self.manifest.id if self.manifest else None,
                },
            )
        except ValueError as exc:
            return EngineResult(
                ok=False,
                stall={"reason": "Load_Error", "source": "ProcessorEngine", "detail": str(exc)},
                revision=self._session.revision,
            )

    # --- 2. Evaluating Expressions ---

    def query(self, source: str) -> EngineResult:
        """Fast read-only expression query against live workspace state."""
        out = self._session.query(source)
        if out.get("ok"):
            return EngineResult(
                ok=True,
                value=out.get("value"),
                revision=int(out.get("revision", self._session.revision)),
                metadata={"read_only": True},
            )
        return EngineResult(
            ok=False,
            stall=out.get("stall") or {"reason": "Query_Error", "source": "ProcessorEngine", "detail": ""},
            revision=int(out.get("revision", self._session.revision)),
            metadata={"read_only": True},
        )

    def evaluate(
        self,
        source: str,
        *,
        preview: bool = False,
        guided: bool = False,
    ) -> EngineResult:
        """Evaluate Uypocode source atomically (or read-only when ``preview=True``)."""
        out = self._session.eval_source(source, preview=preview, guided=guided)
        if out.get("ok"):
            return EngineResult(
                ok=True,
                value=out.get("value"),
                emitted=tuple(out.get("emitted") or ()),
                surface=str(out.get("surface") or "Canonical"),
                revision=int(out.get("revision", self._session.revision)),
                metadata={"preview": bool(preview)},
            )
        return EngineResult(
            ok=False,
            stall=out.get("stall") or {"reason": "Evaluation_Error", "source": "ProcessorEngine", "detail": str(out.get("error") or "")},
            surface=str(out.get("surface") or "Canonical"),
            revision=int(out.get("revision", self._session.revision)),
            metadata={"preview": bool(preview)},
        )

    # --- 3. Handling Natural Language & Commands ---

    def preview(self, text: str) -> dict[str, Any]:
        """Preview a command or expression read-only via the active application adapter."""
        return self._session.preview(text)

    def handle_input(
        self,
        inputs: str | Sequence[str],
        *,
        mode: str = "turn",
        max_turns: int = 5,
        auto_multi_turn: bool = True,
    ) -> EngineResult:
        """Process one or more user commands, Uypocode expressions, or natural-language goals."""
        if isinstance(inputs, str):
            items = [inputs]
        else:
            items = [str(item) for item in inputs]
        try:
            if mode == "goal":
                goal_text = " ; ".join(i.strip() for i in items if i.strip())
                raw = self._session.pursue_goal(goal_text, max_turns=max_turns)
            else:
                raw = self._session.run_turn(items, auto_multi_turn=auto_multi_turn, max_turns=max_turns)
            effects = tuple(raw.get("effects") or ())
            notes = tuple(raw.get("notes") or ())
            options = tuple(str(o) for o in (raw.get("options") or ()))
            return EngineResult(
                ok=True,
                value=raw.get("view"),
                narration=str(raw.get("narration") or ""),
                feedback=str(raw.get("feedback") or ""),
                perspective=str(raw.get("perspective") or ""),
                effects=effects,
                notes=notes,
                revision=self._session.revision,
                confidence=float(raw.get("confidence", 1.0)),
                needs_user=bool(raw.get("needs_user", False)),
                question=str(raw.get("question") or ""),
                options=options,
                metadata={
                    "mode": mode,
                    "turns_taken": int(raw.get("turns_taken", 1)),
                    "goal_status": str(raw.get("goal_status", "done")),
                    "adapter": self.adapter.name,
                },
            )
        except ValueError as exc:
            return EngineResult(
                ok=False,
                stall={"reason": "Input_Error", "source": "ProcessorEngine", "detail": str(exc)},
                revision=self._session.revision,
            )

    # --- 4. Managing State ---

    def view(self) -> dict[str, Any]:
        """Return the current structured application view."""
        return self._session.view()

    def context(self) -> dict[str, Any]:
        """Return full read-only context including workspace vocabulary."""
        return self._session.context()

    def state(self) -> dict[str, Any]:
        """Return the current application state mapping plus revision metadata."""
        v = self._session.view()
        return {
            "revision": self._session.revision,
            "kernel": self.kernel_id,
            "adapter": self.adapter.name,
            "status": v.get("Status"),
            "state": v.get("State", {}),
        }

    def notes(self, limit: int = 12) -> dict[str, Any]:
        """Return active workspace notes (Open, Facts, Recent, Total)."""
        return self._session.notes(limit=limit)

    def vocabulary(self) -> dict[str, Any]:
        """Return dynamic introspection of loaded modules, structures, functions, and bindings."""
        return self._session.vocabulary_snapshot()

    def can_undo(self) -> bool:
        return self._session.can_undo()

    def undo(self) -> EngineResult:
        """Roll back the latest non-boot/non-init journal entry and replay state."""
        res = self._session.undo()
        if res.get("ok"):
            return EngineResult(
                ok=True,
                value=res,
                revision=self._session.revision,
            )
        return EngineResult(
            ok=False,
            stall={"reason": "Nothing_To_Undo", "source": "ProcessorEngine", "detail": str(res.get("error") or "Nothing to undo.")},
            revision=self._session.revision,
        )

    def snapshot(self, label: str | None = None) -> EngineResult:
        """Record a logical revision checkpoint that can be restored via ``restore()``."""
        self._snapshot_seq += 1
        snap_id = label.strip() if isinstance(label, str) and label.strip() else f"snap-{self._snapshot_seq}"
        self._snapshots[snap_id] = self._session.revision
        return EngineResult(
            ok=True,
            value={"snapshot_id": snap_id, "revision": self._session.revision},
            revision=self._session.revision,
        )

    def restore(self, snapshot_id: str) -> EngineResult:
        """Restore the workspace journal back to a previously recorded snapshot revision."""
        if snapshot_id not in self._snapshots:
            return EngineResult(
                ok=False,
                stall={"reason": "Unknown_Snapshot", "source": "ProcessorEngine", "detail": f"Unknown snapshot {snapshot_id!r}."},
                revision=self._session.revision,
            )
        target_rev = self._snapshots[snapshot_id]
        if target_rev > self._session.revision:
            return EngineResult(
                ok=False,
                stall={"reason": "Invalid_Snapshot", "source": "ProcessorEngine", "detail": "Snapshot is ahead of current revision."},
                revision=self._session.revision,
            )
        while self._session.revision > target_rev and self._session.can_undo():
            self._session.undo()
        return EngineResult(
            ok=True,
            value={"snapshot_id": snapshot_id, "revision": self._session.revision, "view": self.view()},
            revision=self._session.revision,
        )


def _peek_manifest(target: str | Path | None) -> AppManifest | None:
    if target is None:
        return None
    try:
        path = Path(target).resolve()
    except OSError:
        return None
    manifest_path = find_manifest_for_target(path)
    if manifest_path is None:
        return None
    override = path if (path.is_file() and path.suffix.lower() == ".uypo") else None
    try:
        return load_app_manifest(manifest_path, override_entry=override)
    except ValueError:
        return None


@contextmanager
def open_engine(
    target: str | Path | None = None,
    *,
    home_dir: str | Path | None = None,
    kernel_name: str | None = None,
    workspace: str | Path | None = None,
    use_manifest_workspace: bool = False,
    provider: LLMProvider | None = None,
    provider_name: str | None = None,
    model: str | None = None,
    threshold: float | None = None,
    api_base: str | None = None,
    api_key: str | None = None,
    adapter: str | None = None,
    extra_dict_paths: Sequence[str | Path] = (),
    max_steps: int | None = None,
) -> Iterator[ProcessorEngine]:
    """Open or resume any Uypocode application through the universal ``ProcessorEngine``.

    Automatically respects manifest v2 ``kernel``, ``dictionaries``,
    ``capabilities``, ``interface``, and ``persistence`` settings unless
    explicitly overridden by caller arguments.
    """
    manifest = _peek_manifest(target)

    eff_kernel = kernel_name
    eff_provider_name = provider_name
    eff_model = model
    eff_threshold = threshold
    eff_max_steps = max_steps
    eff_workspace = workspace

    if manifest is not None:
        if eff_kernel is None and manifest.kernel.profile:
            eff_kernel = manifest.kernel.profile
        if eff_provider_name is None and provider is None and manifest.kernel.provider:
            eff_provider_name = manifest.kernel.provider
        if eff_model is None and provider is None and manifest.kernel.model:
            eff_model = manifest.kernel.model
        if eff_threshold is None and manifest.kernel.confidence_threshold is not None:
            eff_threshold = manifest.kernel.confidence_threshold
        if eff_max_steps is None and manifest.kernel.max_steps is not None:
            eff_max_steps = manifest.kernel.max_steps
        if eff_workspace is None and use_manifest_workspace:
            eff_workspace = manifest.resolved_workspace()

    with open_kernel_session(
        home_dir=home_dir,
        kernel_name=eff_kernel,
        target=target,
        workspace=eff_workspace,
        provider=provider,
        provider_name=eff_provider_name,
        model=eff_model,
        threshold=eff_threshold,
        api_base=api_base,
        api_key=api_key,
        extra_dict_paths=extra_dict_paths,
        max_steps=eff_max_steps,
        adapter_name=adapter,
    ) as session:
        path_cfg = resolve_path_config(
            session.home.root,
            manifest=session.home.manifest,
            extra_dict_paths=extra_dict_paths,
        )
        engine = ProcessorEngine(session, path_config=path_cfg, adapter_name=adapter)
        yield engine
