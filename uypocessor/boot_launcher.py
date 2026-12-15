"""Human-facing Interactive Kernel Boot Launcher for Uypocessor.

Provides a clean, compact boot menu with only the essential human workflows:
1. Run a Uypo (script, app, project, or world)
2. Resume Workspace (saved workspace/*.db)
3. Switch Kernel (select kernel profile)
0. Quit

For full programmatic / tool access (catalog queries, scaffolding, inspection,
session RPC, batch commands), use the Machine Interface
(``uypocessor.machine_interface`` or ``python -m uypocessor --machine``).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sqlite3
from typing import Callable, Sequence

from .catalog_bridge import CatalogDatabase
from .kernel_engine import DEFAULT_HOME_DIR, KernelHome, load_kernel_home, open_kernel_session
from .llm_provider import (
    DEFAULT_OLLAMA_MODEL,
    check_ollama_status,
    detect_cloud_api_keys,
    ensure_ollama_running,
    load_llm_settings,
    resolve_installed_ollama_model,
    save_llm_settings,
)
from .registry import (
    KernelProfileInfo,
    UypoEntry,
    WorkspaceEntry,
    discover_kernels,
    discover_uypos,
    discover_workspaces,
)


@dataclass
class BootState:
    """Mutable boot-launcher state before a program is launched."""

    home_dir: Path
    kernel_id: str
    home: KernelHome
    catalog: CatalogDatabase
    provider_name: str | None = None
    model: str | None = None
    threshold: float | None = None
    api_base: str | None = None
    api_key: str | None = None
    workspace: Path | None = None
    catalog_dir: Path | None = None
    auto_start_ollama: bool = True

    def effective_provider(self) -> str:
        return str(self.provider_name or self.home.default_provider or "ollama").strip().lower()

    def effective_model(self) -> str | None:
        return self.model if self.model is not None else self.home.default_model

    def save_settings(self) -> None:
        save_llm_settings(
            self.home.workspace_dir,
            {
                "provider": self.provider_name,
                "model": self.model,
                "api_base": self.api_base,
                "auto_start_ollama": self.auto_start_ollama,
            },
        )

    def reload_home(self, kernel_id: str | None = None) -> None:
        target_kernel = kernel_id if kernel_id is not None else self.kernel_id
        self.home = load_kernel_home(self.home_dir, kernel_name=target_kernel)
        self.kernel_id = self.home.kernel_id
        self.catalog = CatalogDatabase.open(
            home_root=self.home.root,
            catalog_dir=self.catalog_dir,
            manifest_paths=self.home.catalog_paths,
        )


_KERNEL_ORDER = ("general", "strict", "world", "builder", "inquiry")

_KERNEL_PLAIN_GUIDE: dict[str, tuple[str, str]] = {
    "general": (
        "Hybrid (Uypocode + optional Ollama)",
        "Default runner — executes Uypocode directly and uses Ollama for natural language.",
    ),
    "strict": (
        "Offline / No LLM",
        "100% deterministic offline runner — pure Uypocode, invariants, and transactions (no Ollama needed).",
    ),
    "world": (
        "Narrative Worlds",
        "Interactive simulations & stories (Farm Haven, Offline) with verified narration and notes.",
    ),
    "builder": (
        "Authoring / v7",
        "Draft, validate, and install new v7 relations and dictionaries in isolated previews.",
    ),
    "inquiry": (
        "Research & Audit",
        "Expanded context chunking for evidence ledgers, claims, hypotheses, and open notes.",
    ),
}


def _ordered_kernels(kernels: Sequence[KernelProfileInfo]) -> list[KernelProfileInfo]:
    rank = {kid: idx for idx, kid in enumerate(_KERNEL_ORDER)}
    return sorted(kernels, key=lambda k: (rank.get(k.id.lower(), 100), k.id.lower()))


def _format_provider_summary(state: BootState) -> str:
    prov = state.provider_name or state.home.default_provider
    mod = state.model if state.model is not None else state.home.default_model
    if str(prov).lower() == "none":
        return "none (offline — deterministic only)"
    return f"{prov}:{mod} (Uypocode runs offline; NL uses LLM)" if mod else str(prov)


def render_boot_banner(
    state: BootState,
    kernels: Sequence[KernelProfileInfo] | None = None,
    uypos: Sequence[UypoEntry] | None = None,
    workspaces: Sequence[WorkspaceEntry] | None = None,
) -> str:
    """Render the compact human boot menu."""
    del kernels, uypos, workspaces  # Kept optional for caller compatibility
    lines = [
        "============================================================",
        " Uypocessor",
        "============================================================",
        f" Kernel : {state.home.kernel_id} — {state.home.kernel_name}",
        f" LLM    : {_format_provider_summary(state)}",
        "------------------------------------------------------------",
        "  [1] Run a Uypo (Programs)",
        "  [2] Resume Workspace",
        "  [3] Switch Kernel",
        "  [4] LLM Settings",
        "  [0] Quit",
        "------------------------------------------------------------",
    ]
    return "\n".join(lines)


def _prepare_session_llm(
    state: BootState,
    *,
    kernel_id: str,
    show: Callable[[str], None],
) -> tuple[str | None, str | None]:
    """Ensure local Ollama is running & has an installed model when configured, or fall back cleanly."""
    target_home = state.home if kernel_id == state.kernel_id else load_kernel_home(state.home_dir, kernel_name=kernel_id)
    prov = str(state.provider_name or target_home.default_provider or "ollama").strip().lower()
    mod = state.model if state.model is not None else target_home.default_model

    if prov in ("none", "offline"):
        return "none", None
    if prov != "ollama":
        return prov, mod

    if state.auto_start_ollama:
        status = check_ollama_status(state.api_base, timeout=1.0)
        if not status["running"]:
            if status.get("cli_path"):
                show("Starting local Ollama server...")
                status = ensure_ollama_running(state.api_base, wait_seconds=8.0)
                if status["running"]:
                    show("Local Ollama is now running.")
                else:
                    show("Could not start Ollama automatically — launching in offline deterministic mode.")
                    return "none", None
            else:
                show("Ollama is not installed/running — launching in offline deterministic mode (configure [4] LLM Settings for cloud/local AI).")
                return "none", None

        installed = status.get("models") or []
        if installed:
            chosen = resolve_installed_ollama_model(mod, installed)
            if chosen and chosen != mod:
                show(f"Model '{mod}' not found locally; using installed Ollama model '{chosen}'.")
                mod = chosen
        else:
            show("Ollama is running, but no local models are pulled yet (run e.g. `ollama pull qwen2.5:7b`) — launching offline.")
            return "none", None
    return prov, mod


def _launch_kernel_session(
    state: BootState,
    *,
    target: Path | None,
    workspace: Path | None,
    kernel_id: str | None = None,
    ask: Callable[[str], str],
    show: Callable[[str], None],
) -> None:
    from . import external_cli

    active_kernel = kernel_id or state.kernel_id
    eff_provider, eff_model = _prepare_session_llm(state, kernel_id=active_kernel, show=show)
    with open_kernel_session(
        home_dir=state.home_dir,
        kernel_name=active_kernel,
        target=target,
        workspace=workspace,
        provider_name=eff_provider,
        model=eff_model,
        threshold=state.threshold,
        api_base=state.api_base,
        api_key=state.api_key,
    ) as session:
        external_cli.run_interactive(
            session,
            ask=ask,
            show=show,
            catalog=state.catalog,
        )


def _resolve_uypo_selection(
    state: BootState,
    uypos: Sequence[UypoEntry],
    choice: str,
) -> tuple[Path | None, UypoEntry | None, str | None]:
    """Resolve a user selection (index, id, title, or path) to a launchable target."""
    if choice.isdigit():
        pos = int(choice)
        if 1 <= pos <= len(uypos):
            entry = uypos[pos - 1]
            return entry.path, entry, None
        return None, None, f"Selection out of range: {choice}"

    low = choice.lower()
    for entry in uypos:
        if entry.id.lower() == low or entry.title.lower() == low:
            return entry.path, entry, None

    cand = Path(choice.strip('"').strip("'"))
    if not cand.is_absolute():
        cand = (state.home.root / cand).resolve()
    if not cand.exists():
        return None, None, f"Path not found: {cand}"
    return cand, None, None


def _is_program_bundle(entry: UypoEntry) -> bool:
    """Return True for full Programs (manifest apps, worlds, or project folders) vs standalone .uypo scripts."""
    if entry.path.is_dir():
        return True
    return entry.path.name.lower() in ("world_manifest.json", "app_manifest.json")


def _run_uypo_flow(
    state: BootState,
    *,
    ask: Callable[[str], str],
    show: Callable[[str], None],
    direct_choice: str | None = None,
) -> None:
    all_uypos = discover_uypos(
        state.home.root,
        uypos_dir=state.home.uypos_dir,
        include_ecosystem=True,
    )
    # Separate full Programs (manifest bundles / project folders) from standalone .uypo scripts
    programs = [u for u in all_uypos if _is_program_bundle(u)]
    scripts = [u for u in all_uypos if not _is_program_bundle(u)]
    # Sort ecosystem Programs (Farm Haven, Offline, etc.) ahead of examples
    programs.sort(key=lambda u: (0 if u.source_group == "programs" else 1, u.title.lower()))
    active_list = programs if programs else all_uypos

    if direct_choice is None:
        if programs:
            show("Programs:")
            for idx, entry in enumerate(programs, start=1):
                desc = f" — {entry.description}" if entry.description else ""
                show(f"  [{idx}] {entry.title}{desc}")
            if scripts:
                show(f"  [s] Starter scripts & examples ({len(scripts)} .uypo files)")
        elif all_uypos:
            show("Uypos:")
            for idx, entry in enumerate(all_uypos, start=1):
                desc = f" — {entry.description}" if entry.description else ""
                show(f"  [{idx}] {entry.title} ({entry.kind}){desc}")
        else:
            show("No Programs or Uypos discovered yet.")

        try:
            choice = ask("Select program (number, name, path, 's' for scripts, or 0 to back): ").strip()
        except (EOFError, KeyboardInterrupt):
            show("")
            return

        if choice.lower() in ("s", "scripts", "all") and scripts:
            show("Starter Scripts & Examples:")
            for idx, entry in enumerate(scripts, start=1):
                desc = f" — {entry.description}" if entry.description else ""
                show(f"  [{idx}] {entry.title}{desc}")
            active_list = scripts
            try:
                choice = ask("Select script (number, name, or path; 0 to back): ").strip()
            except (EOFError, KeyboardInterrupt):
                show("")
                return
    else:
        choice = direct_choice.strip()

    if not choice or choice.lower() in ("back", "b", "0"):
        return

    if choice.isdigit():
        target_path, chosen_entry, err = _resolve_uypo_selection(state, active_list, choice)
    else:
        target_path, chosen_entry, err = _resolve_uypo_selection(state, all_uypos, choice)
    if err is not None or target_path is None:
        show(err or "Unable to resolve selection.")
        return

    chosen_kernel = state.kernel_id
    if (
        direct_choice is None
        and chosen_entry is not None
        and chosen_entry.preferred_kernel
        and chosen_entry.preferred_kernel.lower() != state.kernel_id.lower()
    ):
        try:
            use_pref = ask(
                f"Use preferred kernel '{chosen_entry.preferred_kernel}' instead of '{state.kernel_id}'? [Y/n]: "
            ).strip().lower()
        except (EOFError, KeyboardInterrupt):
            show("")
            return
        if use_pref in ("", "y", "yes"):
            chosen_kernel = chosen_entry.preferred_kernel

    show(f"Launching {target_path.name} on kernel '{chosen_kernel}'...")
    try:
        _launch_kernel_session(
            state,
            target=target_path,
            workspace=state.workspace,
            kernel_id=chosen_kernel,
            ask=ask,
            show=show,
        )
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        show(f"Unable to launch Uypo: {exc}")


def _resume_workspace_flow(
    state: BootState,
    *,
    ask: Callable[[str], str],
    show: Callable[[str], None],
    direct_choice: str | None = None,
) -> None:
    workspaces = discover_workspaces(state.home.workspace_dir)
    if direct_choice is None:
        if workspaces:
            show("Workspaces:")
            for idx, ws in enumerate(workspaces, start=1):
                kb = max(1, (ws.size_bytes + 1023) // 1024)
                show(f"  [{idx}] {ws.name}.db  ({kb} KB, {ws.modified_iso})")
        else:
            show("No saved workspaces found.")
        try:
            choice = ask("Select workspace (number or path; 0 to back): ").strip()
        except (EOFError, KeyboardInterrupt):
            show("")
            return
    else:
        choice = direct_choice.strip()

    if not choice or choice.lower() in ("back", "b", "0"):
        return

    ws_path: Path
    if choice.isdigit():
        pos = int(choice)
        if 1 <= pos <= len(workspaces):
            ws_path = workspaces[pos - 1].path
        else:
            show(f"Selection out of range: {choice}")
            return
    else:
        raw = Path(choice.strip('"').strip("'"))
        ws_path = raw if raw.is_absolute() else (state.home.workspace_dir / raw)
        if ws_path.suffix.lower() != ".db":
            ws_path = ws_path.with_suffix(".db")

    show(f"Opening workspace {ws_path.name} on kernel '{state.kernel_id}'...")
    try:
        _launch_kernel_session(
            state,
            target=None,
            workspace=ws_path,
            ask=ask,
            show=show,
        )
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        show(f"Unable to open workspace: {exc}")


def _switch_kernel_flow(
    state: BootState,
    *,
    ask: Callable[[str], str],
    show: Callable[[str], None],
    direct_choice: str | None = None,
) -> None:
    kernels = _ordered_kernels(discover_kernels(state.home.root))
    if not kernels:
        show("No kernel profiles discovered.")
        return

    if direct_choice is None:
        show("Kernels (* = active):")
        for idx, k in enumerate(kernels, start=1):
            marker = "*" if k.id.lower() == state.kernel_id.lower() else " "
            guide = _KERNEL_PLAIN_GUIDE.get(k.id.lower())
            if guide is not None:
                badge, summary = guide
            else:
                badge = "Offline / No LLM" if k.provider.lower() == "none" else f"{k.provider}"
                summary = k.description or k.name
            show(f"  [{idx}] {marker} {k.id:<9} [{badge}]")
            show(f"        {summary}")
        try:
            choice = ask("Select kernel (number or id; 0 to back): ").strip()
        except (EOFError, KeyboardInterrupt):
            show("")
            return
    else:
        choice = direct_choice.strip()

    if not choice or choice.lower() in ("back", "b", "0"):
        return

    selected: KernelProfileInfo | None = None
    if choice.isdigit():
        pos = int(choice)
        if 1 <= pos <= len(kernels):
            selected = kernels[pos - 1]
    else:
        for k in kernels:
            if k.id.lower() == choice.lower() or k.name.lower() == choice.lower():
                selected = k
                break
    if selected is None:
        show(f"Unknown kernel selection: {choice!r}")
        return
    state.reload_home(selected.id)
    show(f"Switched active kernel to '{state.home.kernel_id}' ({state.home.kernel_name}).")


def _llm_settings_flow(
    state: BootState,
    *,
    ask: Callable[[str], str],
    show: Callable[[str], None],
) -> None:
    """Interactive LLM Settings menu: Local Ollama (with auto-start), Cloud APIs, or Offline."""
    while True:
        ollama_info = check_ollama_status(state.api_base, timeout=1.0)
        keys = detect_cloud_api_keys()
        if ollama_info["running"]:
            mcount = len(ollama_info["models"])
            ollama_str = f"Running ({mcount} local model{'s' if mcount != 1 else ''})"
        elif ollama_info.get("cli_path"):
            ollama_str = "Installed (not running)"
        else:
            ollama_str = "Not detected on PATH"

        detected_clouds = [k for k, present in keys.items() if present]
        cloud_str = ", ".join(detected_clouds) if detected_clouds else "none set (set OPENAI_API_KEY / GEMINI_API_KEY / ANTHROPIC_API_KEY)"
        auto_str = "ON" if state.auto_start_ollama else "OFF"

        show("------------------------------------------------------------")
        show(" LLM Settings")
        show(f"   Current      : {_format_provider_summary(state)}")
        show(f"   Ollama       : {ollama_str}")
        show(f"   Auto-start   : {auto_str}")
        show(f"   Cloud keys   : {cloud_str}")
        show("------------------------------------------------------------")
        show("  [1] Use Local Ollama (start if needed & pick installed model)")
        show("  [2] Use Cloud API (OpenAI / Gemini / Anthropic / OpenAI-compatible)")
        show("  [3] Use Offline / No LLM (deterministic only)")
        show(f"  [4] Toggle Auto-start Ollama (currently {auto_str})")
        show("  [0] Back")

        try:
            choice = ask("LLM Settings (0-4): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            show("")
            return

        if choice in ("0", "b", "back", ""):
            return

        if choice == "1":
            if not ollama_info["running"]:
                show("Starting local Ollama server...")
                ollama_info = ensure_ollama_running(state.api_base, wait_seconds=8.0)
            if not ollama_info["running"]:
                show("Unable to reach or start local Ollama. Install/launch Ollama or pick [2] Cloud API / [3] Offline.")
                continue
            models = ollama_info["models"]
            if models:
                show("Installed Ollama models:")
                for idx, m in enumerate(models, start=1):
                    show(f"  [{idx}] {m}")
                try:
                    pick = ask(f"Select model (1-{len(models)} or custom name; Enter for {models[0]}): ").strip()
                except (EOFError, KeyboardInterrupt):
                    show("")
                    return
                if not pick:
                    chosen_model = models[0]
                elif pick.isdigit() and 1 <= int(pick) <= len(models):
                    chosen_model = models[int(pick) - 1]
                else:
                    chosen_model = pick
            else:
                try:
                    pick = ask(f"No models pulled yet. Enter model name (default {DEFAULT_OLLAMA_MODEL}): ").strip()
                except (EOFError, KeyboardInterrupt):
                    show("")
                    return
                chosen_model = pick or DEFAULT_OLLAMA_MODEL
            state.provider_name = "ollama"
            state.model = chosen_model
            state.api_base = None
            state.save_settings()
            show(f"Saved: Local Ollama ({chosen_model}).")
            return

        if choice == "2":
            show("Cloud API Providers:")
            show(f"  [1] OpenAI            (OPENAI_API_KEY: {'set' if keys['openai'] else 'not set'})")
            show(f"  [2] Google Gemini     (GEMINI_API_KEY: {'set' if keys['gemini'] else 'not set'})")
            show(f"  [3] Anthropic Claude  (ANTHROPIC_API_KEY: {'set' if keys['anthropic'] else 'not set'})")
            show("  [4] OpenAI-compatible (custom base URL, e.g. LM Studio / vLLM / OpenRouter)")
            try:
                p_pick = ask("Select cloud provider (1-4; 0 to cancel): ").strip()
            except (EOFError, KeyboardInterrupt):
                show("")
                return
            prov_map = {
                "1": ("openai", "gpt-4o-mini", None),
                "2": ("gemini", "gemini-2.5-flash", None),
                "3": ("anthropic", "claude-sonnet-4-20250514", None),
                "4": ("openai-compatible", "local-model", "custom"),
            }
            if p_pick not in prov_map:
                continue
            prov_id, default_mod, base_hint = prov_map[p_pick]
            try:
                mod_in = ask(f"Model name (Enter for {default_mod}): ").strip()
                base_in = ""
                if base_hint == "custom":
                    base_in = ask("API Base URL (e.g. http://127.0.0.1:1234/v1): ").strip()
            except (EOFError, KeyboardInterrupt):
                show("")
                return
            state.provider_name = prov_id
            state.model = mod_in or default_mod
            state.api_base = base_in or None
            state.save_settings()
            show(f"Saved: {state.provider_name}:{state.model}.")
            if prov_id in keys and not keys[prov_id]:
                env_name = {"openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}[prov_id]
                show(f"Note: set environment variable {env_name} before running turns.")
            return

        if choice == "3":
            state.provider_name = "none"
            state.model = None
            state.save_settings()
            show("Saved: Offline / deterministic mode (no LLM).")
            return

        if choice == "4":
            state.auto_start_ollama = not state.auto_start_ollama
            state.save_settings()
            show(f"Auto-start Ollama is now {'ON' if state.auto_start_ollama else 'OFF'}.")
            continue

        show(f"Unknown option {choice!r}. Choose 1-4 or 0 to go back.")


def run_boot_launcher(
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
    ask: Callable[[str], str] = input,
    show: Callable[[str], None] = print,
) -> int:
    """Interactive Human Kernel Boot Menu shown when no Uypo program is loaded yet."""
    resolved_home_dir = Path(home_dir).resolve() if home_dir is not None else DEFAULT_HOME_DIR
    home = load_kernel_home(resolved_home_dir, kernel_name=kernel_name)
    resolved_catalog_dir = Path(catalog_dir).resolve() if catalog_dir is not None else None
    catalog = CatalogDatabase.open(
        home_root=home.root,
        catalog_dir=resolved_catalog_dir,
        manifest_paths=home.catalog_paths,
    )
    resolved_ws = Path(workspace).resolve() if workspace is not None else None
    saved = load_llm_settings(home.workspace_dir)
    init_provider = provider_name if provider_name is not None else saved.get("provider")
    init_model = model if model is not None else (saved.get("model") if provider_name is None else None)
    init_api_base = api_base if api_base is not None else saved.get("api_base")
    init_auto_start = bool(saved.get("auto_start_ollama", True))

    state = BootState(
        home_dir=resolved_home_dir,
        kernel_id=home.kernel_id,
        home=home,
        catalog=catalog,
        provider_name=init_provider,
        model=init_model,
        threshold=threshold,
        api_base=init_api_base,
        api_key=api_key,
        workspace=resolved_ws,
        catalog_dir=resolved_catalog_dir,
        auto_start_ollama=init_auto_start,
    )

    while True:
        show(render_boot_banner(state))
        try:
            raw = ask(f"boot[{state.kernel_id}]> ").strip()
        except (EOFError, KeyboardInterrupt):
            show("")
            return 0
        if not raw:
            continue
        cmd, _, rest = raw.partition(" ")
        low = cmd.lower()
        arg = rest.strip()
        if low in ("0", "q", "quit", "exit", ":quit"):
            return 0
        if low in ("1", "run", "uypo", "uypos", "load"):
            _run_uypo_flow(state, ask=ask, show=show, direct_choice=arg or None)
        elif low in ("2", "resume", "workspace", "workspaces"):
            _resume_workspace_flow(state, ask=ask, show=show, direct_choice=arg or None)
        elif low in ("3", "kernel", "kernels", "switch"):
            _switch_kernel_flow(state, ask=ask, show=show, direct_choice=arg or None)
        elif low in ("4", "llm", "model", "settings"):
            _llm_settings_flow(state, ask=ask, show=show)
        else:
            show(f"Unknown option {raw!r}. Choose 1-4 or 0 to quit.")
