"""Command-line runner and Open-mode interactive console with optional local Ollama translation."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from http.client import HTTPException
import json
from pathlib import Path
import sqlite3
import sys
from urllib.request import Request, urlopen

from .nl_router import (
    DEFAULT_CONFIDENCE_THRESHOLD,
    DEFAULT_OLLAMA_MODEL,
    MAX_PENDING_FRAGMENTS,
    MAX_RECENT_TURNS,
    TurnRecord,
    handle_open_input,
    resolve_ollama_model,
    summarize_result_for_history,
)
from .processor import Processor, Result
from .relation_resolver import LANGUAGES, MODES
from .slang import SlangDictionary


def display(result, use_json=False, *, show_null=False):
    if use_json:
        payload = asdict(result)
        if result.resolution is None:
            payload.pop("resolution")
        if result.discovery is None:
            payload.pop("discovery")
        print(json.dumps(payload, ensure_ascii=False))
    elif result.ok:
        for value in result.emitted:
            print(value)
        if result.value is not None:
            print(result.value if isinstance(result.value, str) else json.dumps(result.value, ensure_ascii=False, indent=2))
        elif show_null and not result.emitted:
            print("Null")
    else:
        detail = result.stall
        reason = detail["reason"]
        extra = detail.get("detail", "")
        print(f"{reason} — {extra}" if extra and extra != reason else reason, file=sys.stderr)
        if result.resolution is not None:
            miss = result.resolution
            action = miss.action
            if result.discovery and result.discovery.status != "No_Match":
                action = result.discovery.status
            print(f"{miss.observation} at {miss.span.line}:{miss.span.col} "
                  f"({miss.receiver_type}.{miss.member}) — {action}", file=sys.stderr)
        if result.discovery is not None:
            for hit in result.discovery.suggestions:
                print(f"  {hit.kind} — {hit.expression} ({hit.reason})", file=sys.stderr)
        if detail.get("snippet"):
            print(detail["snippet"], file=sys.stderr)
    return 0 if result.ok else 1


def draft(processor, model, text):
    """Send only the explicit request and visible signatures to local Ollama."""
    prompt = (
        "Return one JSON object with a single string field 'source' containing executable Uypocode 6.1. "
        "Use only the public symbols below. Declare with := and update with =. "
        "Use Name.New(Field = value), Object.Method(args) and Must condition Else \"Reason\". "
        "Send an empty source if the request is ambiguous.\n"
        + processor.schema() + "\nRequest: " + text
    )
    body = json.dumps({"model": model, "prompt": prompt, "stream": False, "format": "json"}).encode()
    request = Request("http://127.0.0.1:11434/api/generate", data=body,
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=60) as response:
        data = response.read(131073)
    if len(data) > 131072:
        raise ValueError("Ollama response too large.")
    envelope = json.loads(data)
    if not isinstance(envelope, dict) or not isinstance(envelope.get("response"), str):
        raise ValueError("Invalid Ollama response envelope.")
    reply = json.loads(envelope["response"])
    source = reply.get("source") if isinstance(reply, dict) else None
    if not isinstance(source, str) or not source.strip():
        raise ValueError("No executable proposal. Clarify the request.")
    return source


HELP = """Enter Uypocode, precise English, a loose sketch, or natural language (Open mode). Use :run for a multiline file.
:dicts                 List available dictionaries
:use <import>          Import a dictionary, for example :use Systems@"0.1.0" as S
:schema                Show visible names, boundaries and signatures
:run <path>            Run a project file atomically
:load <path>           Load any .uypo file path into this workspace atomically
:preview <source>      Try a command without committing it
:undo                  Roll back the last committed submission
:slang [add|remove|clear]  Inspect or manage the backup Slang dictionary
:ask <request>         Request a preview-only draft from local Ollama (confirm with :accept/:reject)
:relation <json>       Draft one relation from the last v7 Open miss. Never executes it.
:validate <json>       Check the last relation draft against example and counterexample fixtures
:review Accept|Reject  Decide on the latest validation trial without installing it
:accept                Apply only the current :ask draft
:reject                Discard the current draft and pending natural-language fragments
:quit                  Close this workspace"""


def _format_translation_banner(outcome):
    parts = []
    if outcome.confidence is not None:
        parts.append(f"confidence {outcome.confidence:.2f}")
    if outcome.resolution_note:
        parts.append(outcome.resolution_note)
    suffix = f" ({' — '.join(parts)})" if parts else ""
    return f"~> {outcome.translated_source}{suffix}"


def _handle_slang_command(slang: SlangDictionary, arg: str):
    sub, _, rest = arg.strip().partition(" ")
    if not sub:
        entries = slang.entries()
        if not entries:
            print("Slang backup dictionary is empty.")
            return
        for entry in entries:
            note = f"  // {entry.note}" if entry.note else ""
            print(f'"{entry.phrase}" => {entry.target}{note}')
    elif sub == "add":
        phrase, sep, target = rest.partition("=>")
        if not sep or not phrase.strip() or not target.strip():
            raise ValueError("Usage: :slang add <phrase> => <uypocode>")
        saved = slang.add(phrase, target, note="User added")
        print(f'Saved slang: "{saved.phrase}" => {saved.target}')
    elif sub == "remove":
        if not rest.strip():
            raise ValueError("Usage: :slang remove <phrase>")
        print("Removed." if slang.remove(rest) else "Phrase not found.")
    elif sub == "clear":
        slang.clear()
        print("Slang backup dictionary cleared.")
    else:
        raise ValueError("Usage: :slang [add <phrase> => <uypocode> | remove <phrase> | clear]")


def console(proc, model=None, *, threshold=DEFAULT_CONFIDENCE_THRESHOLD, slang: SlangDictionary | None = None):
    print(HELP)
    print(f"Mode: {proc.resolver.mode} | Language: {proc.resolver.language} | "
          f"Ollama: {model or 'off'} (threshold {threshold:.2f})")
    active_slang = slang if slang is not None else SlangDictionary(parser=proc.parser)
    pending = None
    candidate = None
    relation_trial = None
    pending_fragments: list[str] = []
    recent_turns: list[TurnRecord] = []
    learned_by_revision: dict[int, str] = {}
    while True:
        try:
            line = input(f"uypo[{proc.revision}]> ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if not line:
            continue
        command, _, arg = line.partition(" ")
        if command in (":relation", ":validate", ":reject", ":ask", ":undo"):
            proc.discard_relation_review()
            relation_trial = None
        elif command in (":run", ":preview", ":use") or not command.startswith(":"):
            relation_trial = None
        try:
            if command in (":quit", ":exit", ":q"):
                return 0
            if command == ":help":
                print(HELP)
            elif command == ":dicts":
                for d in proc.catalog():
                    print(f"{d['name']}@{d['version']}  {', '.join(d['exports'])}")
            elif command == ":schema":
                print(proc.schema(max_chars=12000))
            elif command == ":slang":
                _handle_slang_command(active_slang, arg)
            elif command == ":undo":
                candidate = None
                pending = None
                undone = proc.undo()
                if undone.ok:
                    rev = undone.value["undone_revision"]
                    learned = learned_by_revision.pop(rev, None)
                    if learned is not None:
                        active_slang.remove(learned)
                    if recent_turns:
                        recent_turns.pop()
                display(undone)
            elif command == ":reject":
                pending = None
                candidate = None
                pending_fragments.clear()
                print("Draft discarded.")
            elif command == ":accept":
                if pending is None:
                    print("No pending draft.")
                    continue
                source, revision = pending
                pending = None
                display(proc.execute(source, expected_revision=revision))
            elif command == ":review":
                if relation_trial is None:
                    raise ValueError("First validate the current relation with :validate.")
                result = proc.review_relation(candidate, relation_trial, decision=arg)
                print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
                if result.review is not None:
                    relation_trial = None
            elif command == ":validate":
                if candidate is None or proc.last_relation_miss is None:
                    raise ValueError("First request a relation draft with :relation.")
                fixtures = json.loads(arg)
                if not isinstance(fixtures, dict) or set(fixtures) != {"example", "counterexample"}:
                    raise ValueError("Expected example and counterexample fixtures.")
                relation_trial = proc.validate_relation(candidate, **fixtures)
                print(json.dumps(relation_trial.to_dict(), ensure_ascii=False, indent=2))
            elif command == ":relation":
                candidate = None
                pending = None  # A relation candidate never enters the legacy :accept path.
                if proc.last_relation_miss is None:
                    raise ValueError("First submit a missing instance call in v7 Open mode.")
                contract = json.loads(arg)
                required = {"intent", "example", "counterexample"}
                if (not isinstance(contract, dict) or not required <= contract.keys()
                        or contract.keys() - required - {"source", "max_effect"}):
                    raise ValueError("Expected intent, example, counterexample and optional max_effect or source.")
                if "source" not in contract:
                    if not model:
                        raise ValueError("Provide source or start with --ollama-model NAME.")
                    contract["model"] = model
                candidate = proc.generate_relation(proc.last_relation_miss, **contract)
                print(json.dumps({"candidate": candidate.to_dict(), "required_checks": candidate.required_checks,
                                  "next_step": "Run_Checks"}, ensure_ascii=False, indent=2))
            elif command == ":ask":
                candidate = None
                pending = None
                if not model:
                    print("Start with --ollama-model NAME to enable local proposals.")
                    continue
                source = draft(proc, model, arg)
                print("Proposed source\n" + source)
                trial = proc.execute(source, preview=True)
                display(trial)
                if trial.ok:
                    pending = (source, trial.revision)
                    print("Preview only. Use :accept or :reject.")
            elif command == ":run":
                display(proc.run(arg))
            elif command == ":load":
                load_path = Path(arg.strip().strip('"').strip("'"))
                if not load_path.is_file():
                    raise ValueError(f"File not found: {load_path}")
                display(proc.execute(load_path.read_text(encoding="utf-8-sig")))
            elif command == ":preview":
                if proc.resolver.mode == "Open":
                    outcome = handle_open_input(
                        proc, arg, model=model, threshold=threshold, preview=True,
                        prior_fragments=pending_fragments, recent_turns=recent_turns, slang=active_slang,
                    )
                    if outcome.translated_source:
                        print(_format_translation_banner(outcome))
                    display(outcome.result)
                else:
                    display(proc.execute(arg, preview=True, guided=(proc.resolver.mode != "Strict")))
            elif command == ":use":
                display(proc.execute("Import " + arg))
            elif command.startswith(":"):
                print("Unknown command. Try :help.")
            else:
                candidate = None
                if proc.resolver.mode == "Open":
                    outcome = handle_open_input(
                        proc, line, model=model, threshold=threshold,
                        prior_fragments=pending_fragments, recent_turns=recent_turns, slang=active_slang,
                    )
                    if outcome.supersedes_prior:
                        pending_fragments.clear()
                    if outcome.productive_stall:
                        pending_fragments.append(line)
                        if len(pending_fragments) > MAX_PENDING_FRAGMENTS:
                            del pending_fragments[:-MAX_PENDING_FRAGMENTS]
                    if outcome.learned_slang is not None and outcome.result.ok:
                        learned_by_revision[outcome.result.revision] = outcome.learned_slang
                    # Do not record hard runtime/syntax error stalls in recent_turns so
                    # the LLM does not parrot broken user expressions on later turns.
                    if outcome.result.ok:
                        recent_turns.append(
                            TurnRecord(
                                user_input=line,
                                compiled_source=outcome.translated_source,
                                outcome_summary=summarize_result_for_history(outcome.result),
                            )
                        )
                        if len(recent_turns) > MAX_RECENT_TURNS:
                            del recent_turns[:-MAX_RECENT_TURNS]
                    if outcome.translated_source:
                        print(_format_translation_banner(outcome))
                    display(outcome.result, show_null=True)
                else:
                    display(proc.execute(line, guided=(proc.resolver.mode != "Strict")), show_null=True)
        except (OSError, HTTPException, ValueError, KeyError, TypeError, RecursionError, sqlite3.Error) as exc:
            print(f"Unable to complete command — {exc}", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Uypocessor • standalone Uypocode 7.0 (Open mode default)")
    parser.add_argument("--project", type=Path, help="Project directory with optional start.uypo and dictionaries/")
    parser.add_argument("--home", "--dir", dest="home_dir", type=Path, help="Uypocessor kernel home folder (kernel/, dictionaries/, workspace/)")
    parser.add_argument("--load", type=Path, help="Load any .uypo file, World_Manifest.json, or world folder into a kernel session")
    parser.add_argument("--external-stdio", action="store_true", help="Run as a JSON stdin/stdout external processor (for play.py --external)")
    parser.add_argument("--provider", help="LLM provider for kernel sessions: ollama, openai, gemini, anthropic, or none")
    parser.add_argument("--model", help="LLM model name (or provider:model) for kernel sessions")
    parser.add_argument("--api-base", help="Custom LLM API base URL for kernel sessions")
    parser.add_argument("--db", help="SQLite journal path. Use :memory: for a fresh session.")
    parser.add_argument("--dict-path", action="append", type=Path, default=[], help="Extra dictionary folder")
    parser.add_argument("--language", choices=LANGUAGES, default="7.0", help="Caller language (default: 7.0)")
    parser.add_argument("--mode", choices=MODES, default="Open", help="Execution and diagnosis mode (default: Open)")
    parser.add_argument("--max-steps", type=int, default=50000, help="Per-program evaluation budget")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--run", type=Path, help="Execute a strict file relative to the project")
    action.add_argument("--eval", metavar="SOURCE", help="Evaluate a single submission")
    action.add_argument("--list-dicts", action="store_true", help="List available dictionaries")
    action.add_argument("--schema", action="store_true", help="Show the active public schema")
    parser.add_argument("--json", action="store_true", help="Return one JSON object")
    parser.add_argument("--guided", action="store_true", help="Enable precise English and sketches for --eval in Strict mode")
    parser.add_argument("--preview", action="store_true", help="Discard changes from the submitted program")
    parser.add_argument(
        "--ollama-model",
        help=f"Local Ollama model for natural language, :ask, and :relation (default: UYPOCESSOR_OLLAMA_MODEL or {DEFAULT_OLLAMA_MODEL})",
    )
    parser.add_argument("--no-ollama", action="store_true", help="Disable Ollama calls (unresolved natural language produces a Productive_Stall)")
    parser.add_argument(
        "--confidence-threshold",
        type=float,
        default=DEFAULT_CONFIDENCE_THRESHOLD,
        help=f"Minimum LLM confidence in [0.0, 1.0] to auto-execute natural language (default: {DEFAULT_CONFIDENCE_THRESHOLD:.2f})",
    )
    args = parser.parse_args(argv)
    if args.external_stdio:
        from . import external_cli
        ext_argv: list[str] = []
        if args.home_dir is not None:
            ext_argv.extend(["--dir", str(args.home_dir)])
        if args.db and args.db != ":memory:":
            ext_argv.extend(["--workspace", str(args.db)])
        if args.provider:
            ext_argv.extend(["--provider", args.provider])
        chosen_model = args.model or args.ollama_model
        if args.no_ollama and not args.provider and not args.model:
            ext_argv.extend(["--provider", "none"])
        elif chosen_model:
            ext_argv.extend(["--model", chosen_model])
        if args.api_base:
            ext_argv.extend(["--api-base", args.api_base])
        ext_argv.extend(["--threshold", str(args.confidence_threshold)])
        return external_cli.main(ext_argv)

    batch = args.eval is not None or args.run is not None
    if (args.load is not None or args.home_dir is not None) and not (batch or args.list_dicts or args.schema):
        from . import external_cli
        from .kernel_engine import open_kernel_session
        chosen_model = args.model or args.ollama_model
        provider_name = "none" if (args.no_ollama and not args.provider and not args.model) else args.provider
        ws = None if (args.db is None or args.db == ":memory:") else Path(args.db)
        try:
            with open_kernel_session(
                home_dir=args.home_dir,
                target=args.load,
                workspace=ws,
                provider_name=provider_name,
                model=chosen_model,
                threshold=args.confidence_threshold,
                api_base=args.api_base,
            ) as session:
                return external_cli.run_interactive(session)
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            print(f"Cannot run kernel session: {exc}", file=sys.stderr)
            return 1
    if args.preview and not batch:
        parser.error("--preview requires --run or --eval")
    if args.json and not (batch or args.list_dicts or args.schema):
        parser.error("--json requires a batch action")
    if not (0.0 <= args.confidence_threshold <= 1.0):
        parser.error("--confidence-threshold must be between 0.0 and 1.0")
    model = resolve_ollama_model(args.ollama_model, no_ollama=args.no_ollama)
    try:
        if args.list_dicts:
            # Discovery should never run start.uypo or touch a project's journal.
            roots = list(args.dict_path)
            if args.project is not None:
                if not args.project.is_dir():
                    raise ValueError(f"Missing project directory {args.project}")
                local = args.project / "dictionaries"
                if local.is_dir():
                    roots.append(local)
            with Processor(dictionary_paths=roots) as proc:
                return display(Result(True, proc.catalog()), args.json)
        with Processor(args.project, db=args.db, dictionary_paths=args.dict_path, max_steps=args.max_steps,
                       language=args.language, mode=args.mode) as proc:
            slang_path = (proc.project / ".uypocessor" / "slang.uypo") if args.project is not None else None
            slang = SlangDictionary(
                slang_path,
                persist=(args.project is not None and args.db != ":memory:"),
                parser=proc.parser,
            )
            if args.schema:
                result = Result(True, proc.schema(max_chars=12000), revision=proc.revision)
            elif args.run is not None:
                result = proc.run(args.run, preview=args.preview)
            elif args.eval is not None:
                if args.mode == "Open":
                    outcome = handle_open_input(
                        proc, args.eval, model=model, threshold=args.confidence_threshold,
                        preview=args.preview, slang=slang,
                    )
                    if not args.json and outcome.translated_source:
                        print(_format_translation_banner(outcome), file=sys.stderr)
                    result = outcome.result
                else:
                    result = proc.execute(args.eval, guided=(args.guided or args.mode == "Guided"), preview=args.preview)
            else:
                return console(proc, model, threshold=args.confidence_threshold, slang=slang)
            return display(result, args.json)
    except (OSError, ValueError, sqlite3.Error) as exc:
        return display(Result(False, stall={"reason": "Project_Error", "detail": str(exc)}), args.json)


if __name__ == "__main__":
    raise SystemExit(main())
