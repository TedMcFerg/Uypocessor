"""Single minimal CLI for Uypocessor: batch runner, NDJSON stdio pipe, LLM agent, and REPL."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .agent import Agent
from .llm import create_llm
from .resolver import LANGUAGES
from .session import ProjectError, Result, Uypocessor


def _display_result(result: Result, *, as_json: bool = False) -> int:
    if as_json:
        print(json.dumps(result.to_dict(), ensure_ascii=False))
        return 0 if result.ok else 1

    if result.ok:
        for item in result.emitted:
            print(item)
        if result.value is not None:
            if isinstance(result.value, str):
                print(result.value)
            else:
                print(json.dumps(result.value, ensure_ascii=False, indent=2))
        return 0

    stall = result.stall or {}
    reason = stall.get("reason", "Stall")
    detail = stall.get("detail", "")
    print(f"{reason} — {detail}" if detail and detail != reason else reason, file=sys.stderr)
    if result.missing_relation:
        mr = result.missing_relation
        print(
            f"  missing_relation: {mr.get('receiver_type')}.{mr.get('member')} "
            f"(arity={mr.get('arity')}, action={mr.get('action')})",
            file=sys.stderr,
        )
    if stall.get("snippet"):
        print(stall["snippet"], file=sys.stderr)
    return 1


def _handle_stdio_request(proc: Uypocessor, agent: Agent | None, req: dict[str, Any]) -> dict[str, Any]:
    req_id = req.get("id")
    op = str(req.get("op") or req.get("action") or "").strip().lower()

    def _wrap(body: dict[str, Any]) -> dict[str, Any]:
        return {"id": req_id, **body} if req_id is not None else body

    if op == "eval" or op == "execute":
        return _wrap(proc.execute(str(req.get("source", "")), preview=bool(req.get("preview", False))).to_dict())
    if op == "preview":
        return _wrap(proc.preview(str(req.get("source", ""))).to_dict())
    if op == "query":
        return _wrap(proc.query(str(req.get("source", ""))).to_dict())
    if op == "run":
        return _wrap(proc.run(str(req.get("path", "")), preview=bool(req.get("preview", False))).to_dict())
    if op == "undo":
        return _wrap(proc.undo().to_dict())
    if op == "snapshot":
        return _wrap({"ok": True, "snapshot": proc.snapshot(str(req.get("label", "")))})
    if op == "snapshots":
        return _wrap({"ok": True, "snapshots": proc.snapshots()})
    if op == "restore":
        return _wrap(proc.restore(str(req.get("snapshot", req.get("id_or_label", "")))).to_dict())
    if op == "schema":
        return _wrap({"ok": True, "schema": proc.schema()})
    if op == "state":
        return _wrap({"ok": True, "state": proc.state_summary()})
    if op in ("dicts", "list_dicts"):
        return _wrap({"ok": True, "dictionaries": proc.list_dicts()})
    if op == "describe_dict":
        name = str(req.get("name", ""))
        desc = proc.describe_dict(name, version=req.get("version"))
        if desc is None:
            return _wrap({"ok": False, "error": f"Dictionary {name!r} not found."})
        return _wrap({"ok": True, "name": name, "schema": desc})
    if op == "scripts":
        return _wrap({"ok": True, "scripts": proc.list_scripts()})
    if op == "agent":
        if agent is None:
            return _wrap({"ok": False, "error": "No LLM provider configured."})
        return _wrap(agent.run(str(req.get("goal", req.get("prompt", "")))).to_dict())
    return _wrap({"ok": False, "error": f"Unknown op: {op!r}"})


def _run_stdio(proc: Uypocessor, agent: Agent | None) -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ValueError("Request must be a JSON object.")
        except Exception as exc:
            print(json.dumps({"ok": False, "error": f"Invalid JSON request: {exc}"}), flush=True)
            continue
        resp = _handle_stdio_request(proc, agent, req)
        print(json.dumps(resp, ensure_ascii=False), flush=True)
    return 0


REPL_HELP = """Commands:
  :dicts                  List dictionaries discovered in mounted folders
  :describe <name>        Show public signatures of a dictionary
  :scripts                List runnable .uypo scripts in mounted folders
  :schema                 Show loaded modules and live bindings
  :state                  Show live values as JSON
  :run <path>             Run a .uypo file atomically
  :preview <code>         Dry-run Uypocode without committing
  :query <expr>           Fast read-only query
  :undo                   Roll back last committed step
  :snapshot [label]       Save a named revision checkpoint
  :restore <id|label>     Rewind to a saved snapshot
  :ask <goal>             Run the LLM agent on a natural-language goal
  :quit                   Exit"""


def _run_repl(proc: Uypocessor, agent: Agent | None, *, agent_first: bool = False) -> int:
    mode_tag = "agent" if agent_first else f"{proc.language}/{proc.mode}"
    print(f"Uypocessor ({mode_tag}) | folders={len(proc.folders)} | dicts={len(proc.loader.index)} | rev={proc.revision}")
    print("Type :help for commands, :quit to exit.")
    while True:
        try:
            line = input("uypo> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not line:
            continue
        if line in (":quit", ":q", ":exit"):
            return 0
        if line in (":help", ":h"):
            print(REPL_HELP)
            continue
        if line == ":dicts":
            for d in proc.list_dicts():
                print(f"  {d['name']}@{d['version']}  exports={d['exports']}")
            continue
        if line.startswith(":describe "):
            name = line[len(":describe "):].strip()
            print(proc.describe_dict(name) or f"Dictionary {name!r} not found.")
            continue
        if line == ":scripts":
            for s in proc.list_scripts():
                print(f"  {s}")
            continue
        if line == ":schema":
            print(proc.schema())
            continue
        if line == ":state":
            print(json.dumps(proc.state_summary(), ensure_ascii=False, indent=2))
            continue
        if line.startswith(":run "):
            _display_result(proc.run(line[len(":run "):].strip()))
            continue
        if line.startswith(":preview "):
            _display_result(proc.preview(line[len(":preview "):].strip()))
            continue
        if line.startswith(":query "):
            _display_result(proc.query(line[len(":query "):].strip()))
            continue
        if line == ":undo":
            _display_result(proc.undo())
            continue
        if line.startswith(":snapshot"):
            label = line[len(":snapshot"):].strip()
            print(json.dumps(proc.snapshot(label), ensure_ascii=False))
            continue
        if line.startswith(":restore "):
            _display_result(proc.restore(line[len(":restore "):].strip()))
            continue
        if line.startswith(":ask "):
            if agent is None or not agent.llm.available:
                print("No LLM provider configured. Restart with --provider.", file=sys.stderr)
                continue
            ares = agent.run(line[len(":ask "):].strip())
            if ares.ok:
                print(ares.reply)
            else:
                print(f"Agent error: {ares.error}", file=sys.stderr)
            continue

        if agent_first:
            if agent is None or not agent.llm.available:
                print("No LLM provider configured.", file=sys.stderr)
                return 2
            ares = agent.run(line)
            if ares.ok:
                print(ares.reply)
            else:
                print(f"Agent error: {ares.error}", file=sys.stderr)
        else:
            _display_result(proc.execute(line))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="uypocessor",
        description="Minimal, deterministic, folder-first Uypocode processor and LLM agent.",
    )
    ap.add_argument("-f", "--folder", action="append", default=[], help="Mount a folder of .uypo files (repeatable).")
    ap.add_argument("--db", default=None, help="SQLite workspace DB path, ':memory:', or 'auto'.")
    ap.add_argument("--language", default="7.0", choices=LANGUAGES, help="Uypocode language version (default: 7.0).")
    ap.add_argument("--strict", action="store_true", help="Run in Strict mode instead of Open mode.")
    ap.add_argument("--max-steps", type=int, default=50_000, help="Deterministic step budget per submission.")
    ap.add_argument("--no-start", action="store_true", help="Skip auto-running start.uypo in the first folder.")

    ap.add_argument("--eval", dest="eval_source", help="Evaluate a Uypocode expression or snippet.")
    ap.add_argument("--run", dest="run_file", help="Run a .uypo file atomically.")
    ap.add_argument("--preview", action="store_true", help="Dry-run --eval or --run without committing.")
    ap.add_argument("--query", action="store_true", help="Fast read-only --eval without touching the journal.")
    ap.add_argument("--schema", action="store_true", help="Print loaded workspace schema.")
    ap.add_argument("--list-dicts", action="store_true", help="List dictionaries discovered in mounted folders.")
    ap.add_argument("--describe", dest="describe_name", help="Show public signatures of one dictionary.")
    ap.add_argument("--stdio", action="store_true", help="Run persistent NDJSON stdin/stdout machine pipe.")
    ap.add_argument("--json", dest="as_json", action="store_true", help="Emit JSON output.")

    ap.add_argument("--agent", nargs="?", const="", default=None, help="Run LLM agent (optionally with a one-shot goal).")
    ap.add_argument("--provider", default=None, help="LLM provider: ollama, openai, gemini, anthropic, none (or provider:model).")
    ap.add_argument("--model", default=None, help="LLM model name.")
    ap.add_argument("--api-base", default=None, help="Override LLM API base URL.")
    ap.add_argument("--api-key", default=None, help="Override LLM API key.")
    ap.add_argument("--max-turns", type=int, default=8, help="Max tool-calling turns for --agent.")
    ap.add_argument("--preview-only", action="store_true", help="Prevent --agent from committing state changes.")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    mode = "Strict" if args.strict else "Open"

    try:
        llm = create_llm(args.provider, args.model, api_base=args.api_base, api_key=args.api_key)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    try:
        proc = Uypocessor(
            folders=args.folder,
            db=args.db,
            language=args.language,
            mode=mode,
            max_steps=args.max_steps,
            auto_start=not args.no_start,
        )
    except ProjectError as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "stall": {"reason": "Project_Error", "detail": str(exc)}}))
        else:
            print(f"Project_Error — {exc}", file=sys.stderr)
        return 1

    agent = Agent(proc, llm, max_turns=args.max_turns, auto_commit=not args.preview_only) if llm.available else None

    with proc:
        if args.stdio:
            return _run_stdio(proc, agent)
        if args.list_dicts:
            dicts = proc.list_dicts()
            if args.as_json:
                print(json.dumps({"ok": True, "dictionaries": dicts}, ensure_ascii=False))
            else:
                for d in dicts:
                    print(f"{d['name']}@{d['version']} ({', '.join(d['exports'])})")
            return 0
        if args.describe_name:
            desc = proc.describe_dict(args.describe_name)
            if desc is None:
                print(f"Dictionary {args.describe_name!r} not found.", file=sys.stderr)
                return 1
            if args.as_json:
                print(json.dumps({"ok": True, "name": args.describe_name, "schema": desc}, ensure_ascii=False))
            else:
                print(desc)
            return 0
        if args.schema:
            text = proc.schema()
            if args.as_json:
                print(json.dumps({"ok": True, "schema": text}, ensure_ascii=False))
            else:
                print(text)
            return 0
        if args.run_file:
            return _display_result(proc.run(args.run_file, preview=args.preview), as_json=args.as_json)
        if args.eval_source is not None:
            if args.query:
                res = proc.query(args.eval_source)
            else:
                res = proc.execute(args.eval_source, preview=args.preview)
            return _display_result(res, as_json=args.as_json)
        if args.agent is not None:
            if agent is None:
                print("--agent requires a configured --provider (e.g. ollama, openai, gemini, anthropic).", file=sys.stderr)
                return 2
            if args.agent.strip():
                ares = agent.run(args.agent.strip())
                if args.as_json:
                    print(json.dumps(ares.to_dict(), ensure_ascii=False))
                elif ares.ok:
                    print(ares.reply)
                else:
                    print(f"Agent error: {ares.error}", file=sys.stderr)
                return 0 if ares.ok else 1
            return _run_repl(proc, agent, agent_first=True)

        return _run_repl(proc, agent, agent_first=False)


if __name__ == "__main__":
    raise SystemExit(main())
