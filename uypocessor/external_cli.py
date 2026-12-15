"""JSON stdin/stdout envelope CLI and interactive kernel REPL for Uypocessor.

Plugs directly into Animals' ``play.py --external``::

    python play.py World_Manifest.json ^
        --external "python -m uypocessor.external_cli --dir ../../Uypocesser" ^
        --save haven.db

Or run any ``.uypo`` file directly from the Uypocessor home folder::

    python -m uypocessor.external_cli --dir . ^
        --load ../Programs/Animals-feature-uypocode-farm/worlds/Farm_Haven.uypo ^
        --interactive
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import textwrap
from typing import Any, Callable

from .catalog_bridge import (
    CATALOG_HELP,
    CatalogDatabase,
    execute_catalog_command,
    format_catalog_response,
)
from .dictionary_index import (
    DictionaryIndex,
    DiscoveryContext,
    format_dependencies,
    format_describe,
    format_search_results,
)
from .kernel_engine import (
    DEFAULT_HOME_DIR,
    PROTOCOL_VERSION,
    KernelSession,
    load_kernel_home,
    open_kernel_session,
)
from .llm_provider import LLMProvider
from .machine_interface import (
    MACHINE_ONLY_ACTIONS,
    MachineInterface,
    dispatch_machine_request,
    run_machine_stdio,
)
from .registry import discover_kernels, discover_uypos


def dispatch_envelope(
    envelope: dict[str, Any],
    *,
    default_home: str | Path | None = None,
    default_kernel: str | None = None,
    default_catalog_dir: str | Path | None = None,
    default_workspace: str | Path | None = None,
    default_provider: str | None = None,
    default_model: str | None = None,
    default_threshold: float | None = None,
    api_base: str | None = None,
    api_key: str | None = None,
    provider_override: LLMProvider | None = None,
) -> dict[str, Any]:
    """Process one JSON Input Envelope and return one JSON Output Envelope."""
    if not isinstance(envelope, dict):
        raise ValueError("Input envelope must be a JSON object.")
    action = str(envelope.get("action") or "").strip().lower()
    if not action:
        raise ValueError("Missing required 'action' field in input envelope.")

    home_dir = envelope.get("kernel_dir") or envelope.get("dir") or envelope.get("home") or default_home
    kernel_name = envelope.get("kernel") or default_kernel
    catalog_dir = envelope.get("catalog_dir") or default_catalog_dir
    world = envelope.get("world") or envelope.get("program")
    workspace = envelope.get("workspace") or default_workspace
    provider_name = envelope.get("provider") or default_provider
    model = envelope.get("model") if envelope.get("model") is not None else default_model
    threshold = envelope.get("threshold") if envelope.get("threshold") is not None else default_threshold

    if str(envelope.get("interface") or "").strip().lower() == "machine" or action in MACHINE_ONLY_ACTIONS:
        return dispatch_machine_request(
            envelope,
            home_dir=home_dir,
            kernel_name=kernel_name,
            catalog_dir=catalog_dir,
            workspace=workspace,
            provider_name=provider_name,
            model=model,
            threshold=float(threshold) if threshold is not None else None,
            api_base=api_base,
            api_key=api_key,
            provider_override=provider_override,
        )

    if workspace is None:
        home = load_kernel_home(home_dir, kernel_name=kernel_name)
        workspace = home.default_workspace

    # For read-only/subsequent actions, resume existing workspace without reloading world files.
    target = world if action == "init" else None
    if action == "load":
        target = None

    with open_kernel_session(
        home_dir=home_dir,
        kernel_name=kernel_name,
        target=target,
        workspace=workspace,
        provider=provider_override,
        provider_name=provider_name,
        model=model,
        threshold=float(threshold) if threshold is not None else None,
        api_base=api_base,
        api_key=api_key,
    ) as session:
        if action == "init":
            view = session.initialize()
            return {
                "protocol_version": PROTOCOL_VERSION,
                "narration": "",
                "perspective": "",
                "effects": [],
                "notes": session.open_notes(),
                "feedback": "",
                "view": view,
            }
        if action == "load":
            load_target = envelope.get("program") or envelope.get("world") or envelope.get("path")
            if not load_target:
                raise ValueError("Action 'load' requires a 'world', 'program', or 'path' file.")
            view = session.load_program(load_target)
            return {
                "protocol_version": PROTOCOL_VERSION,
                "narration": "",
                "perspective": "",
                "effects": [{"choice": "load", "summary": f"Loaded {load_target}", "status": "applied"}],
                "notes": session.open_notes(),
                "feedback": "",
                "view": view,
            }
        if action == "view":
            return {"view": session.view()}
        if action == "context":
            return session.context()
        if action == "notes":
            return {"notes": session.notes(12)}
        if action == "preview":
            inputs = envelope.get("inputs")
            if not isinstance(inputs, list) or not inputs:
                raise ValueError("Action 'preview' requires a non-empty 'inputs' list.")
            return session.preview(str(inputs[0]))
        if action == "turn":
            inputs = envelope.get("inputs")
            if not isinstance(inputs, list) or not inputs:
                raise ValueError("Action 'turn' requires a non-empty 'inputs' list.")
            out = session.turn([str(item) for item in inputs])
            out.setdefault("protocol_version", PROTOCOL_VERSION)
            return out
        if action == "goal":
            goal_text = str(envelope.get("goal") or "").strip()
            if not goal_text:
                raise ValueError("Action 'goal' requires a non-empty 'goal' string.")
            max_turns = int(envelope.get("max_turns") or 6)
            out = session.pursue_goal(goal_text, max_turns=max_turns)
            out.setdefault("protocol_version", PROTOCOL_VERSION)
            return out
        raise ValueError(
            f"Unsupported action {action!r}. Expected one of: init, turn, goal, view, context, notes, preview, load, "
            "or any Machine Interface action (use action='capabilities' to list all)."
        )


def _format_notes_text(snapshot: dict[str, Any]) -> str:
    sections: list[str] = []
    open_notes = snapshot.get("Open") or []
    facts = snapshot.get("Facts") or []
    recent = snapshot.get("Recent") or []
    if open_notes:
        lines = [f"  - [{n.get('Id', '?')}] ({n.get('Status', 'open')}) {n.get('Summary', '')}" for n in open_notes]
        sections.append("Open threads:\n" + "\n".join(lines))
    if facts:
        lines = [f"  - [{n.get('Id', '?')}] {n.get('Summary', '')}" for n in facts]
        sections.append("World facts:\n" + "\n".join(lines))
    if recent and not open_notes and not facts:
        lines = [f"  - [{n.get('Id', '?')}] ({n.get('Kind', 'note')}) {n.get('Summary', '')}" for n in recent]
        sections.append("Recent notes:\n" + "\n".join(lines))
    return "\n".join(sections) if sections else "No workspace notes recorded yet."


def _wrap_block(text: str, width: int) -> str:
    """Wrap prose paragraphs cleanly to terminal width while preserving indented/structured lines."""
    out_lines: list[str] = []
    for raw_line in str(text).splitlines():
        if not raw_line.strip() or raw_line.startswith(("  ", "=", "-", "[", "Options:", "Quick")):
            out_lines.append(raw_line)
        else:
            out_lines.append(textwrap.fill(raw_line, width=max(48, width)))
    return "\n".join(out_lines)


def _extract_suggestions(suggestions: Any) -> list[tuple[str, str]]:
    """Extract normalized (label, command) pairs from a world's optional Suggestions list."""
    pairs: list[tuple[str, str]] = []
    if not isinstance(suggestions, list):
        return pairs
    for item in suggestions[:6]:
        if isinstance(item, dict):
            cmd = str(item.get("Command") or item.get("command") or "").strip()
            lbl = str(item.get("Label") or item.get("label") or cmd).strip()
            if cmd:
                pairs.append((lbl, cmd))
        elif isinstance(item, str) and item.strip():
            pairs.append((item.strip(), item.strip()))
    return pairs


def run_interactive(
    session: KernelSession,
    *,
    ask: Callable[[str], str] = input,
    show: Callable[[str], None] = print,
    catalog: CatalogDatabase | None = None,
) -> int:
    """Interactive REPL for any loaded .uypo program or world."""
    width = max(56, min(96, shutil.get_terminal_size((84, 24)).columns - 2))
    active_catalog = catalog if catalog is not None else CatalogDatabase.open(
        home_root=session.home.root,
        manifest_paths=session.home.catalog_paths,
    )
    view = session.view()
    show(f"[Kernel: {session.home.kernel_id} — {session.home.kernel_name}]")
    show(_wrap_block(view["World"], width))
    show(_wrap_block(view["Goal"], width))
    show(_wrap_block(view["Scene"], width))
    show("Shortcuts: :goal <obj>  :load <path>  :catalog <cmd>  :uypos  :kernels  :notes  :context  :state  :moves  :preview <cmd>  :quit")

    active_menu: list[tuple[str, str]] = []
    pending_options: list[str] = []

    def _show_menu(current_view: dict[str, Any]) -> None:
        nonlocal active_menu
        active_menu = _extract_suggestions(current_view.get("Suggestions"))
        if active_menu:
            show(f"Quick actions (enter 1-{len(active_menu)}, or type anything):")
            for idx, (lbl, _) in enumerate(active_menu, start=1):
                show(f"  [{idx}] {lbl}")

    def _display_step(step_num: int, out: dict[str, Any], *, multi: bool = False) -> None:
        nonlocal pending_options
        if multi and step_num > 1:
            show(f"--- [Auto-step {step_num}] ---")
        if out.get("perspective"):
            show(f"[Perspective: {out['perspective']}]")
        if out.get("needs_user"):
            conf = out.get("confidence", 0.0)
            if conf < session.threshold:
                show(f"[Decision needed | confidence {conf:.2f} < {session.threshold:.2f}]")
            else:
                show(f"[Decision needed | confidence {conf:.2f}]")
            if out.get("question"):
                show(_wrap_block(out["question"], width))
            elif out.get("narration"):
                show(_wrap_block(out["narration"], width))
            opts = [str(o).strip() for o in (out.get("options") or []) if str(o).strip()]
            pending_options = opts
            if opts:
                show(f"Choose an option (enter 1-{len(opts)} or reply):")
                for idx, opt in enumerate(opts, start=1):
                    show(f"  [{idx}] {opt}")
            return
        pending_options = []
        if out.get("narration"):
            show(_wrap_block(out["narration"], width))
        if out.get("feedback"):
            show(_wrap_block(f"[Note] {out['feedback']}", width))

    _show_menu(view)
    while True:
        try:
            line = ask(f"uypo[{session.revision}]> ").strip()
        except (EOFError, KeyboardInterrupt):
            show("")
            return 0
        if not line:
            continue
        direct_menu_cmd = False
        if line.isdigit():
            pick = int(line)
            if pending_options and 1 <= pick <= len(pending_options):
                line = pending_options[pick - 1]
                pending_options = []
                show(f"-> {line}")
            elif active_menu and 1 <= pick <= len(active_menu):
                chosen_label, chosen_cmd = active_menu[pick - 1]
                show(f"-> {chosen_label}")
                line = chosen_cmd
                direct_menu_cmd = True
        cmd, _, rest = line.partition(" ")
        low = cmd.lower()
        if low in (":quit", ":exit", ":q", "/quit", "quit", "exit"):
            return 0
        try:
            if low in (":load", "/load"):
                if not rest.strip():
                    raise ValueError("Usage: :load <path-to-.uypo-or-manifest-or-folder>")
                view = session.load_program(rest.strip().strip('"').strip("'"))
                show(f"Loaded: {view['World']}")
                show(_wrap_block(view["Scene"], width))
                _show_menu(view)
            elif low in (":state", "/state"):
                show(json.dumps(session.view(), indent=2, ensure_ascii=False))
            elif low in (":context", "/context"):
                show(json.dumps(session.context(), indent=2, ensure_ascii=False))
            elif low in (":notes", "/notes"):
                show(_format_notes_text(session.notes(12)))
            elif low in (":moves", "/moves"):
                actions = session.view().get("Actions") or []
                show("Moves  " + " | ".join(actions) if actions else f"Status  {session.view().get('Status')}")
            elif low in (":preview", "/preview"):
                if not rest.strip():
                    raise ValueError("Usage: :preview <command-or-expression>")
                show(json.dumps(session.preview(rest.strip()), indent=2, ensure_ascii=False))
            elif low in (":goal", "/goal", ":auto", "/auto"):
                if not rest.strip():
                    raise ValueError("Usage: :goal <objective to pursue autonomously across turns>")
                res = session.pursue_goal(
                    rest.strip(),
                    max_turns=6,
                    on_step=lambda idx, step_out: _display_step(idx, step_out, multi=True),
                )
                if res.get("goal_status") == "max_turns_reached":
                    show(f"[Paused after {res.get('turns_taken', 0)} turns — type ':goal {rest.strip()}' to keep going or enter your next command.]")
                if not pending_options:
                    _show_menu(session.view())
            elif low in (":catalog", "/catalog", ":cat"):
                cmd_text = rest.strip() or "status"
                active_pins = [
                    f"{mod.name}@{mod.version}"
                    for mod in session.evaluator.workspace.modules.values()
                ]
                action, data = execute_catalog_command(active_catalog, cmd_text, active_pins=active_pins)
                show(str(data) if action == "help" else format_catalog_response(action, data))
            elif low in (":search", "/search"):
                if not rest.strip():
                    raise ValueError("Usage: :search <concept>")
                d_idx = DictionaryIndex.from_loader(session.loader)
                ctx = DiscoveryContext(
                    query=rest.strip(),
                    loaded_modules=tuple(session.evaluator.workspace.modules.keys()),
                )
                show(format_search_results(d_idx, rest.strip(), ctx=ctx))
            elif low in (":describe", "/describe"):
                parts = rest.strip().split(None, 1)
                if not parts:
                    raise ValueError("Usage: :describe <dictionary> [L1|L2|L3|L4|Symbol]")
                d_idx = DictionaryIndex.from_loader(session.loader)
                show(format_describe(d_idx, parts[0], detail=parts[1] if len(parts) > 1 else ""))
            elif low in (":dependencies", "/dependencies"):
                if not rest.strip():
                    raise ValueError("Usage: :dependencies <dictionary>")
                d_idx = DictionaryIndex.from_loader(session.loader)
                show(format_dependencies(d_idx, rest.strip()))
            elif low in (":why-loaded", "/why-loaded"):
                if not rest.strip():
                    raise ValueError("Usage: :why-loaded <dictionary>")
                target_name = rest.strip()
                mod = session.evaluator.workspace.modules.get(target_name)
                if mod is None:
                    show(f"{target_name}: not loaded in active workspace.")
                else:
                    show(f"{mod.name}@{mod.version}: loaded in workspace (requires: {', '.join(mod.requires) or 'none'}).")
            elif low in (":kernels", "/kernels"):
                for k in discover_kernels(session.home.root):
                    star = "*" if k.id.lower() == session.home.kernel_id.lower() else " "
                    show(f"  {star} {k.id:<10} ({k.mode}) — {k.name}")
            elif low in (":uypos", "/uypos"):
                entries = discover_uypos(session.home.root, uypos_dir=session.home.uypos_dir)
                if not entries:
                    show("No runnable Uypos discovered.")
                for entry in entries:
                    pref = f" [kernel: {entry.preferred_kernel}]" if entry.preferred_kernel else ""
                    show(f"  - {entry.title} ({entry.kind}){pref} — {entry.rel_path}")
            elif low in (":help", "/help"):
                show("Enter a menu number (1-5), natural language, or Uypocode (separate multiple inputs with ';').")
                show(":goal <objective> lets the processor plan and execute multiple turns autonomously, pausing if confidence drops below threshold.")
                show(":load <path> loads any .uypo file, manifest, or world folder into this workspace.")
                show(":catalog <cmd> queries Dictionary_of_Dictionaries read-only (status, search, locate, providers, ops, preview, folder).")
                show(":uypos lists runnable Uypos; :kernels lists kernel profiles.")
                show(":notes, :context, :state, :moves, :preview <cmd>, :quit")
            elif direct_menu_cmd and session.has_world_interface and session.preview(line).get("Allowed"):
                out = session._offline_turn([line])
                _display_step(1, out, multi=False)
                _show_menu(out.get("view") or session.view())
            else:
                parts = [p.strip() for p in line.split(";") if p.strip()] if ";" in line else [line]
                res = session.run_turn(
                    parts,
                    auto_multi_turn=True,
                    max_turns=5,
                    on_step=lambda idx, step_out: _display_step(idx, step_out, multi=True),
                )
                if res.get("goal_status") == "max_turns_reached":
                    show(f"[Paused after {res.get('turns_taken', 0)} turns — enter your next instruction or ':goal <objective>' to continue.]")
                if not pending_options:
                    _show_menu(session.view())
        except (ValueError, RuntimeError, OSError) as exc:
            show(f"Error: {exc}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Uypocessor kernel-driven JSON envelope processor and interactive .uypo runner."
    )
    parser.add_argument(
        "--dir",
        "--home",
        dest="home_dir",
        type=Path,
        default=DEFAULT_HOME_DIR,
        help="Path to the Uypocessor home folder containing kernel/, kernels/, dictionaries/, uypos/, and workspace/",
    )
    parser.add_argument(
        "--kernel",
        dest="kernel_name",
        help="Kernel profile id from kernels/ (default: general) or explicit manifest path",
    )
    parser.add_argument(
        "--catalog-dir",
        type=Path,
        help="Optional explicit directory containing Dictionary_of_Dictionaries.uypo / .json",
    )
    parser.add_argument(
        "--load",
        "--world",
        dest="target",
        type=Path,
        help="Optional .uypo file, World_Manifest.json, or world folder to load",
    )
    parser.add_argument(
        "--workspace",
        "--save",
        dest="workspace",
        type=Path,
        help="SQLite workspace file path (auto-resumes if existing)",
    )
    parser.add_argument("--provider", help="LLM provider: ollama (default), openai, gemini, anthropic, or none")
    parser.add_argument("--model", help="LLM model name (or provider:model; default: ornith-1.5:9b on local Ollama)")
    parser.add_argument("--no-ollama", action="store_true", help="Disable LLM calls and run in deterministic offline mode")
    parser.add_argument("--api-base", help="Custom LLM API base URL")
    parser.add_argument("--api-key", help="Explicit LLM API key (defaults to provider env vars)")
    parser.add_argument("--threshold", type=float, help="Confidence threshold in [0.0, 1.0]")
    parser.add_argument(
        "--boot",
        action="store_true",
        help="Launch the interactive Human Boot Launcher menu",
    )
    parser.add_argument(
        "--machine",
        action="store_true",
        help="Run the extensive Machine Interface JSON stdio protocol",
    )
    parser.add_argument(
        "--stream",
        "--ndjson",
        dest="stream",
        action="store_true",
        help="Run a persistent line-delimited JSON (NDJSON) RPC loop over stdin/stdout",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Run an interactive terminal session instead of reading a JSON envelope from stdin",
    )
    args = parser.parse_args(argv)

    if args.threshold is not None and not (0.0 <= args.threshold <= 1.0):
        parser.error("--threshold must be between 0.0 and 1.0.")

    provider_name = "none" if (args.no_ollama and not args.provider and not args.model) else args.provider
    if args.machine or args.stream:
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
                return run_machine_stdio(machine, stream=args.stream)
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
            print(f"Cannot start Uypocessor Machine Interface: {exc}", file=sys.stderr)
            return 1

    if args.boot:
        from .boot_launcher import run_boot_launcher
        try:
            return run_boot_launcher(
                home_dir=args.home_dir,
                kernel_name=args.kernel_name,
                catalog_dir=args.catalog_dir,
                workspace=args.workspace,
                provider_name=provider_name,
                model=args.model,
                threshold=args.threshold,
                api_base=args.api_base,
                api_key=args.api_key,
            )
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
            print(f"Cannot start Uypocessor Boot Launcher: {exc}", file=sys.stderr)
            return 1

    if args.interactive:
        try:
            with open_kernel_session(
                home_dir=args.home_dir,
                kernel_name=args.kernel_name,
                target=args.target,
                workspace=args.workspace,
                provider_name=provider_name,
                model=args.model,
                threshold=args.threshold,
                api_base=args.api_base,
                api_key=args.api_key,
            ) as session:
                catalog = CatalogDatabase.open(
                    home_root=session.home.root,
                    catalog_dir=args.catalog_dir,
                    manifest_paths=session.home.catalog_paths,
                )
                return run_interactive(session, catalog=catalog)
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
            print(f"Cannot start Uypocessor: {exc}", file=sys.stderr)
            return 1

    # Standard stdin/stdout JSON envelope mode
    raw = sys.stdin.read()
    if not raw.strip():
        print("Expected one JSON input envelope on stdin.", file=sys.stderr)
        return 1
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"Invalid JSON on stdin: {exc}", file=sys.stderr)
        return 1

    try:
        response = dispatch_envelope(
            envelope,
            default_home=args.home_dir,
            default_kernel=args.kernel_name,
            default_catalog_dir=args.catalog_dir,
            default_workspace=args.workspace,
            default_provider=provider_name,
            default_model=args.model,
            default_threshold=args.threshold,
            api_base=args.api_base,
            api_key=args.api_key,
        )
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 0
    except (RuntimeError, OSError, sqlite3.Error) as exc:
        print(f"Processor fatal error: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(response, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
