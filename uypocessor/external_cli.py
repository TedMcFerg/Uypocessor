"""JSON stdin/stdout envelope CLI and interactive kernel REPL for Uypocessor.

Plugs directly into Animals' ``play.py --external``::

    python play.py World_Manifest.json ^
        --external "python -m uypocessor.external_cli --dir E:\\Projects\\Uypocessor-codex-general-processor" ^
        --save haven.db

Or run any ``.uypo`` file directly from the Uypocessor home folder::

    python -m uypocessor.external_cli --dir E:\\Projects\\Uypocessor-codex-general-processor ^
        --load E:\\Projects\\Animals-feature-uypocode-farm\\worlds\\Farm_Haven.uypo ^
        --interactive
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any, Callable

from .kernel_engine import (
    DEFAULT_HOME_DIR,
    PROTOCOL_VERSION,
    KernelSession,
    load_kernel_home,
    open_kernel_session,
)
from .llm_provider import LLMProvider


def dispatch_envelope(
    envelope: dict[str, Any],
    *,
    default_home: str | Path | None = None,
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
    world = envelope.get("world") or envelope.get("program")
    workspace = envelope.get("workspace") or default_workspace
    provider_name = envelope.get("provider") or default_provider
    model = envelope.get("model") if envelope.get("model") is not None else default_model
    threshold = envelope.get("threshold") if envelope.get("threshold") is not None else default_threshold

    if workspace is None:
        home = load_kernel_home(home_dir)
        workspace = home.default_workspace

    # For read-only/subsequent actions, resume existing workspace without reloading world files.
    target = world if action == "init" else None
    if action == "load":
        target = None

    with open_kernel_session(
        home_dir=home_dir,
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
            f"Unsupported action {action!r}. Expected one of: init, turn, goal, view, context, notes, preview, load."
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


def run_interactive(
    session: KernelSession,
    *,
    ask: Callable[[str], str] = input,
    show: Callable[[str], None] = print,
) -> int:
    """Interactive REPL for any loaded .uypo program or world."""
    view = session.view()
    show(view["World"])
    show(view["Goal"])
    show(view["Scene"])
    show("Shortcuts: :goal <objective>   :load <path>   :notes   :context   :state   :moves   :preview <cmd>   :quit")

    def _display_step(step_num: int, out: dict[str, Any], *, multi: bool = False) -> None:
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
                show(out["question"])
            elif out.get("narration"):
                show(out["narration"])
            opts = out.get("options") or []
            if opts:
                show("Options: " + " | ".join(str(o) for o in opts))
            return
        if out.get("narration"):
            show(out["narration"])
        if out.get("feedback"):
            show(f"[Note] {out['feedback']}")

    while True:
        try:
            line = ask(f"uypo[{session.revision}]> ").strip()
        except (EOFError, KeyboardInterrupt):
            show("")
            return 0
        if not line:
            continue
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
                show(view["Scene"])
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
            elif low in (":help", "/help"):
                show("Enter natural language or Uypocode (separate multiple inputs with ';').")
                show(":goal <objective> lets the processor plan and execute multiple turns autonomously, pausing if confidence drops below threshold.")
                show(":load <path> loads any .uypo file, manifest, or world folder into this workspace.")
                show(":notes, :context, :state, :moves, :preview <cmd>, :quit")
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
        help="Path to the Uypocessor home folder containing kernel/, dictionaries/, and workspace/",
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
        "--interactive",
        action="store_true",
        help="Run an interactive terminal session instead of reading a JSON envelope from stdin",
    )
    args = parser.parse_args(argv)

    if args.threshold is not None and not (0.0 <= args.threshold <= 1.0):
        parser.error("--threshold must be between 0.0 and 1.0.")

    provider_name = "none" if (args.no_ollama and not args.provider and not args.model) else args.provider
    if args.interactive:
        try:
            with open_kernel_session(
                home_dir=args.home_dir,
                target=args.target,
                workspace=args.workspace,
                provider_name=provider_name,
                model=args.model,
                threshold=args.threshold,
                api_base=args.api_base,
                api_key=args.api_key,
            ) as session:
                return run_interactive(session)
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
