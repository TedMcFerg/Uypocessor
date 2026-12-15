"""Minimal tool-driven LLM agent loop over a mounted Uypocessor session.

The LLM handles natural language, planning, dictionary exploration, and
Uypocode drafting; Uypocessor remains the deterministic ground-truth verifier
and state machine.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any

from .llm import LLMProvider
from .session import Uypocessor

AGENT_SYSTEM_TEMPLATE = """You are an agent operating a deterministic Uypocessor workspace.
Uypocode execution is ground truth: never claim a state change happened unless `execute` or `run` succeeded with `ok: true`.

Uypocode quick syntax:
- Bind new variable: `X := expr` | Update existing variable or field: `X = expr`
- Import a mounted dictionary: `Import DictName@"1.0.0" as D`
- Construct structure: `D.Thing.New(Field = value)`
- Call method/relation: `Obj.Method(arg1, Name = arg2)`
- Assert invariant: `Must condition Else "Reason"`
- Transaction rollback: `Transaction { ... }`
- Imprecision: `~10`, `4..8`, `10 +- 2`, `Sketch Draft : Legs = 4, Top = "flat"`

Always respond with ONE JSON object matching one of these shapes:
1. Call a tool:
   {"action": "<tool>", "args": { ... }, "thought": "brief reason"}
2. Finish and answer the user:
   {"action": "final", "reply": "concise answer grounded in observed results"}

Available tools:
- `list_dicts`: {} -> list dictionaries found in mounted folders (names, versions, exports)
- `describe_dict`: {"name": "DictName", "version": "optional"} -> inspect public signatures
- `list_scripts`: {} -> list `.uypo` scripts found in mounted folders
- `schema`: {} -> inspect currently loaded modules and live bindings
- `state`: {} -> inspect live values and current revision
- `query`: {"source": "..."} -> fast read-only expression check (no commit)
- `preview`: {"source": "..."} -> dry-run Uypocode without committing state
- `execute`: {"source": "..."} -> atomically commit Uypocode (rolls back on stall)
- `run`: {"path": "file.uypo", "preview": false} -> run a `.uypo` file from mounted folders
- `undo`: {} -> roll back the last committed step

If a call stalls with `missing_relation`, inspect available dictionaries or explain clearly what operation is missing rather than fabricating results.
"""


@dataclass(frozen=True)
class AgentStep:
    tool: str
    args: dict[str, Any]
    result: dict[str, Any]
    thought: str = ""


@dataclass(frozen=True)
class AgentResult:
    ok: bool
    reply: str
    steps: tuple[AgentStep, ...] = ()
    revision: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": self.ok,
            "reply": self.reply,
            "revision": self.revision,
            "steps": [
                {
                    "tool": s.tool,
                    "args": s.args,
                    "thought": s.thought,
                    "result": s.result,
                }
                for s in self.steps
            ],
        }
        if self.error is not None:
            out["error"] = self.error
        return out


class Agent:
    """Thin LLM agent that inspects mounted folders and executes verified Uypocode."""

    def __init__(
        self,
        processor: Uypocessor,
        llm: LLMProvider,
        *,
        max_turns: int = 8,
        auto_commit: bool = True,
        system_prompt: str | None = None,
        temperature: float = 0.2,
    ) -> None:
        self.processor = processor
        self.llm = llm
        self.max_turns = max(1, int(max_turns))
        self.auto_commit = auto_commit
        self.system_prompt = system_prompt or AGENT_SYSTEM_TEMPLATE
        self.temperature = temperature
        self.history: list[dict[str, str]] = []

    def _build_system_prompt(self) -> str:
        dicts = self.processor.list_dicts()
        dict_lines = [
            f"- {d['name']}@{d['version']} (exports: {', '.join(d['exports']) or 'none'})"
            + (f" - {d['docstring']}" if d.get("docstring") else "")
            for d in dicts
        ]
        commit_note = (
            "Commits are enabled (`execute` persists changes)."
            if self.auto_commit
            else "Preview-only mode is active: `execute` will dry-run without committing."
        )
        return "\n".join(
            [
                self.system_prompt.strip(),
                "",
                f"Mode: {self.processor.language} {self.processor.mode} | Revision: {self.processor.revision} | {commit_note}",
                f"Mounted folders: {[str(f) for f in self.processor.folders]}",
                "Available dictionaries:\n" + ("\n".join(dict_lines) if dict_lines else "(none)"),
                "Current workspace schema:\n" + self.processor.schema(max_chars=2400),
            ]
        )

    def _dispatch_tool(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        p = self.processor
        if tool == "list_dicts":
            return {"ok": True, "dictionaries": p.list_dicts()}
        if tool == "describe_dict":
            name = str(args.get("name", "")).strip()
            version = args.get("version")
            desc = p.describe_dict(name, version=str(version) if version else None)
            if desc is None:
                return {"ok": False, "error": f"Dictionary {name!r} not found."}
            return {"ok": True, "name": name, "schema": desc}
        if tool == "list_scripts":
            return {"ok": True, "scripts": p.list_scripts()}
        if tool == "schema":
            return {"ok": True, "schema": p.schema()}
        if tool == "state":
            return {"ok": True, "state": p.state_summary()}
        if tool == "query":
            return p.query(str(args.get("source", ""))).to_dict()
        if tool == "preview":
            return p.preview(str(args.get("source", ""))).to_dict()
        if tool == "execute":
            src = str(args.get("source", ""))
            res = p.execute(src, preview=not self.auto_commit).to_dict()
            if not self.auto_commit:
                res["preview_only"] = True
            return res
        if tool == "run":
            path = str(args.get("path", ""))
            preview = bool(args.get("preview", False)) or (not self.auto_commit)
            res = p.run(path, preview=preview).to_dict()
            if not self.auto_commit:
                res["preview_only"] = True
            return res
        if tool == "undo":
            if not self.auto_commit:
                return {"ok": False, "error": "Undo is disabled in preview-only mode."}
            return p.undo().to_dict()
        return {"ok": False, "error": f"Unknown tool: {tool!r}"}

    def run(self, goal: str) -> AgentResult:
        """Run a bounded tool-calling loop to satisfy a user goal."""
        if not self.llm.available:
            return AgentResult(
                ok=False,
                reply="",
                revision=self.processor.revision,
                error="No LLM provider configured. Pass --provider (e.g. ollama, openai, gemini, anthropic).",
            )

        messages: list[dict[str, str]] = [*self.history, {"role": "user", "content": goal}]
        steps: list[AgentStep] = []

        for _ in range(self.max_turns):
            system = self._build_system_prompt()
            try:
                response = self.llm.complete_json(system, messages, temperature=self.temperature)
            except Exception as exc:
                return AgentResult(
                    ok=False,
                    reply="",
                    steps=tuple(steps),
                    revision=self.processor.revision,
                    error=str(exc),
                )

            action = str(response.get("action") or "").strip().lower()
            thought = str(response.get("thought") or "").strip()

            if action == "final":
                reply = str(response.get("reply") or "").strip()
                self.history.append({"role": "user", "content": goal})
                self.history.append({"role": "assistant", "content": reply})
                return AgentResult(
                    ok=True,
                    reply=reply,
                    steps=tuple(steps),
                    revision=self.processor.revision,
                )

            args = response.get("args") if isinstance(response.get("args"), dict) else {}
            tool_result = self._dispatch_tool(action, args)
            steps.append(AgentStep(tool=action, args=args, result=tool_result, thought=thought))

            messages.append({"role": "assistant", "content": json.dumps(response, ensure_ascii=False)})
            messages.append(
                {
                    "role": "user",
                    "content": "Tool result:\n" + json.dumps(tool_result, ensure_ascii=False),
                }
            )

        return AgentResult(
            ok=False,
            reply="",
            steps=tuple(steps),
            revision=self.processor.revision,
            error=f"Reached max_turns ({self.max_turns}) without a final response.",
        )
