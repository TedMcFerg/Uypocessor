"""Command-line runner and optional proposal-only Ollama console."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
import sys
from urllib.request import Request, urlopen

from .processor import Processor, Result
from .relation_resolver import LANGUAGES, MODES


def display(result, use_json=False):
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
    else:
        detail = result.stall
        print(f"{detail['reason']} — {detail.get('detail', '')}", file=sys.stderr)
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
        envelope = json.load(response)
    reply = json.loads(envelope["response"])
    source = reply.get("source") if isinstance(reply, dict) else None
    if not isinstance(source, str) or not source.strip():
        raise ValueError("No executable proposal. Clarify the request.")
    return source


HELP = """Enter Uypocode, precise English or a loose sketch. Use :run for a multiline file.
:dicts                 List available dictionaries
:use <import>          Import a dictionary, for example :use Systems@"0.1.0" as S
:schema                Show visible names, boundaries and signatures
:run <path>            Run a project file atomically
:preview <source>      Try a command without committing it
:ask <request>         Request a draft from local Ollama when configured
:relation <json>       Draft one relation from the last v7 Open miss. Never executes it.
:validate <json>       Check the last relation draft against example and counterexample fixtures
:review Accept|Reject  Decide on the latest validation trial without installing it
:accept                Apply only the current :ask draft
:reject                Discard the current draft
:quit                  Close this workspace"""


def console(proc, model=None):
    print(HELP)
    pending = None
    candidate = None
    relation_trial = None
    while True:
        try:
            line = input(f"uypo[{proc.revision}]> ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if not line:
            continue
        command, _, arg = line.partition(" ")
        if command in (":relation", ":validate", ":reject", ":ask"):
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
            elif command == ":reject":
                pending = None
                candidate = None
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
            elif command == ":preview":
                display(proc.execute(arg, preview=True, guided=True))
            elif command == ":use":
                display(proc.execute("Import " + arg))
            elif command.startswith(":"):
                print("Unknown command. Try :help.")
            else:
                candidate = None
                display(proc.execute(line, guided=True))
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
            print(f"Unable to complete command — {exc}", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Uypocessor • standalone Uypocode 6.1")
    parser.add_argument("--project", type=Path, help="Project directory with optional start.uypo and dictionaries/")
    parser.add_argument("--db", help="SQLite journal path. Use :memory: for a fresh session.")
    parser.add_argument("--dict-path", action="append", type=Path, default=[], help="Extra dictionary folder")
    parser.add_argument("--language", choices=LANGUAGES, default="6.1", help="Caller language for missing-member diagnosis")
    parser.add_argument("--mode", choices=MODES, default="Strict", help="Relation diagnosis policy (advisory only)")
    parser.add_argument("--max-steps", type=int, default=50000, help="Per-program evaluation budget")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--run", type=Path, help="Execute a strict file relative to the project")
    action.add_argument("--eval", metavar="SOURCE", help="Evaluate a single submission")
    action.add_argument("--list-dicts", action="store_true", help="List available dictionaries")
    action.add_argument("--schema", action="store_true", help="Show the active public schema")
    parser.add_argument("--json", action="store_true", help="Return one JSON object")
    parser.add_argument("--guided", action="store_true", help="Enable precise English and sketches for --eval")
    parser.add_argument("--preview", action="store_true", help="Discard changes from the submitted program")
    parser.add_argument("--ollama-model", help="Enable :ask and :relation against local Ollama in the console")
    args = parser.parse_args(argv)
    batch = args.eval is not None or args.run is not None
    if args.preview and not batch:
        parser.error("--preview requires --run or --eval")
    if args.json and not (batch or args.list_dicts or args.schema):
        parser.error("--json requires a batch action")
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
            if args.schema:
                result = Result(True, proc.schema(max_chars=12000), revision=proc.revision)
            elif args.run is not None:
                result = proc.run(args.run, preview=args.preview)
            elif args.eval is not None:
                result = proc.execute(args.eval, guided=args.guided, preview=args.preview)
            else:
                return console(proc, args.ollama_model)
            return display(result, args.json)
    except (OSError, ValueError, sqlite3.Error) as exc:
        return display(Result(False, stall={"reason": "Project_Error", "detail": str(exc)}), args.json)


if __name__ == "__main__":
    raise SystemExit(main())
