"""Application-independent default adapter for arbitrary Uypocode programs.

Supports any unfamiliar ``.uypo`` application using:
1. Optional declarative ``interface`` hooks from ``app_manifest.json``
   (``init_function``, ``view_function``, ``context_function``,
   ``command_function``, ``preview_function``, ``state_function``,
   ``actions_function``), OR
2. Pure live workspace bindings, direct Uypocode expression evaluation, and
   ``Kernel_Runtime`` notes when no custom hooks are declared.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Sequence
import uuid

from ..evaluator import FunctionDef, StructureDef, UypoModule, to_plain_data


def _uypo_lit(value: Any) -> str:
    if value is None:
        return "Null"
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_uypo_lit(item) for item in value) + "]"
    if isinstance(value, dict):
        return "(" + ", ".join(f"{k} = {_uypo_lit(v)}" for k, v in value.items()) + ")"
    return json.dumps(str(value), ensure_ascii=False)


def _slice_mapping_chunks(prefix: str, mapping: dict[str, Any], max_chars: int = 900) -> list[tuple[str, dict[str, Any]]]:
    chunks: list[tuple[str, dict[str, Any]]] = []
    cur: dict[str, Any] = {}
    cur_len = 2
    idx = 1
    for key, val in mapping.items():
        piece_len = len(json.dumps({key: val}, ensure_ascii=False))
        if cur and cur_len + piece_len > max_chars:
            chunks.append((f"{prefix}:{idx}", cur))
            idx += 1
            cur = {}
            cur_len = 2
        cur[key] = val
        cur_len += piece_len
    if cur:
        chunks.append((f"{prefix}:{idx}", cur))
    return chunks


def _slice_list_chunks(prefix: str, items: list[Any], max_chars: int = 900) -> list[tuple[str, list[Any]]]:
    chunks: list[tuple[str, list[Any]]] = []
    cur: list[Any] = []
    cur_len = 2
    idx = 1
    for item in items:
        piece_len = len(json.dumps(item, ensure_ascii=False))
        if cur and cur_len + piece_len > max_chars:
            chunks.append((f"{prefix}:{idx}", cur))
            idx += 1
            cur = []
            cur_len = 2
        cur.append(item)
        cur_len += piece_len
    if cur:
        chunks.append((f"{prefix}:{idx}", cur))
    return chunks


def _compact_note(note: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "Id": note.get("Id", ""),
        "Kind": note.get("Kind", ""),
        "Status": note.get("Status", ""),
        "Summary": note.get("Summary", ""),
    }
    if note.get("Subject"):
        out["Subject"] = note["Subject"]
    return out


class GenericAppAdapter:
    """Universal adapter requiring zero application-specific Python code."""

    name = "generic"

    def matches(self, session: Any) -> bool:
        return True

    def _manifest(self, session: Any) -> Any:
        return getattr(session, "app_manifest", None)

    def _app_name(self, session: Any) -> str:
        manifest = self._manifest(session)
        if manifest is not None and getattr(manifest, "name", ""):
            return str(manifest.name)
        meta_row = session.db.execute(
            "SELECT value FROM uypo_manifest_meta WHERE key = 'program_path'"
        ).fetchone()
        return Path(meta_row["value"]).name if meta_row and meta_row["value"] else "Uypocode Workspace"

    def _live_state(self, session: Any) -> dict[str, Any]:
        manifest = self._manifest(session)
        if manifest is not None and manifest.interface.state_function:
            fn = manifest.interface.state_function
            if session.has_binding(fn):
                val = session._read_call(f"{fn}()")
                if isinstance(val, dict):
                    return val
                return {"Value": val}
        state: dict[str, Any] = {}
        for name, val in sorted(session.workspace.root_env.bindings.items()):
            if name.startswith("_Kernel") or name == "Kernel_Runtime":
                continue
            if isinstance(val, (FunctionDef, StructureDef, UypoModule)):
                continue
            try:
                plain = to_plain_data(val)
                json.dumps(plain, allow_nan=False)
                state[name] = plain
            except (TypeError, ValueError):
                state[name] = repr(val)
        return state

    def initialize(self, session: Any) -> dict[str, Any]:
        session._sync()
        manifest = self._manifest(session)
        if manifest is not None and manifest.entry.init_function:
            fn = manifest.entry.init_function
            if session.has_binding(fn):
                args_str = ", ".join(_uypo_lit(a) for a in manifest.entry.init_args)
                # Only commit init on a freshly booted workspace that has not run init yet.
                init_row = session.db.execute(
                    "SELECT value FROM uypo_manifest_meta WHERE key = 'init_completed'"
                ).fetchone()
                if init_row is None:
                    res = session._commit_call(f"{fn}({args_str})", kind="init")
                    with session.db:
                        session.db.execute(
                            "INSERT OR REPLACE INTO uypo_manifest_meta(key, value) VALUES (?, ?)",
                            ("init_completed", "1"),
                        )
                    if isinstance(res, dict) and {"World", "Status", "State"}.issubset(res):
                        return res
        return self.view(session)

    def view(self, session: Any) -> dict[str, Any]:
        session._sync()
        manifest = self._manifest(session)
        if manifest is not None and manifest.interface.view_function:
            fn = manifest.interface.view_function
            if session.has_binding(fn):
                raw = session._read_call(f"{fn}()")
                if isinstance(raw, dict):
                    result = dict(raw)
                    result.setdefault("App", self._app_name(session))
                    result.setdefault("World", result["App"])
                    result.setdefault("Goal", manifest.description or "Interact with the loaded Uypocode application.")
                    result.setdefault("Scene", f"{result['App']} | revision {session.revision}")
                    result.setdefault("Status", "ready")
                    result.setdefault("Actions", [])
                    result.setdefault("State", self._live_state(session))
                    return result

        prog_name = self._app_name(session)
        state = self._live_state(session)
        actions: list[Any] = []
        if manifest is not None and manifest.interface.actions_function:
            afn = manifest.interface.actions_function
            if session.has_binding(afn):
                raw_actions = session._read_call(f"{afn}()")
                if isinstance(raw_actions, list):
                    actions = raw_actions
        return {
            "App": prog_name,
            "World": prog_name,
            "Goal": (
                manifest.description
                if manifest is not None and manifest.description
                else "Interact with the loaded Uypocode workspace using Uypocode or natural language."
            ),
            "Scene": f"{prog_name} | revision {session.revision} | {len(state)} live bindings",
            "Status": "playing",
            "Actions": actions,
            "State": state,
        }

    def context(self, session: Any) -> dict[str, Any]:
        session._sync()
        manifest = self._manifest(session)
        if manifest is not None and manifest.interface.context_function:
            fn = manifest.interface.context_function
            if session.has_binding(fn):
                raw = session._read_call(f"{fn}()")
                if isinstance(raw, dict):
                    base = dict(raw)
                    base["Vocabulary"] = session.vocabulary_snapshot()
                    return base
        v = self.view(session)
        return {
            "App": v.get("App", v.get("World")),
            "World": v.get("World"),
            "Status": v.get("Status"),
            "Goal": v.get("Goal"),
            "Scene": v.get("Scene"),
            "Actions": v.get("Actions", []),
            "State": v.get("State", {}),
            "Details": {},
            "Notes": session.notes(limit=8),
            "Vocabulary": session.vocabulary_snapshot(),
        }

    def preview(self, session: Any, text: str) -> dict[str, Any]:
        session._sync()
        manifest = self._manifest(session)
        if manifest is not None and manifest.interface.preview_function:
            fn = manifest.interface.preview_function
            if session.has_binding(fn):
                res = session._read_call(f"{fn}({_uypo_lit(text)})")
                if isinstance(res, dict):
                    return res
                return {"Allowed": bool(res), "Result": res}
        clone = session._clone_evaluator()
        try:
            seed = uuid.uuid5(session._session_ns, f"preview:{session.revision}:{text}").hex
            val = session._eval_program_raw(clone, text, seed, session.max_steps)
            return {"Allowed": True, "Result": to_plain_data(val)}
        except ValueError as exc:
            return {"Allowed": False, "Error": str(exc)}

    def offline_turn(self, session: Any, cleaned: list[str]) -> dict[str, Any]:
        narrations: list[str] = []
        effects: list[dict[str, Any]] = []
        feedback_items: list[str] = []
        manifest = self._manifest(session)
        cmd_fn = (
            manifest.interface.command_function
            if manifest is not None and manifest.interface.command_function and session.has_binding(manifest.interface.command_function)
            else None
        )
        preview_fn = (
            manifest.interface.preview_function
            if manifest is not None and manifest.interface.preview_function and session.has_binding(manifest.interface.preview_function)
            else None
        )

        for item in cleaned:
            # 1. If the application manifest declares a command handler, try it first.
            if cmd_fn is not None:
                allowed = True
                decision: Any = None
                if preview_fn is not None:
                    decision = self.preview(session, item)
                    allowed = bool(decision.get("Allowed")) if isinstance(decision, dict) else bool(decision)
                if allowed:
                    try:
                        val = session._commit_call(f"{cmd_fn}({_uypo_lit(item)})", kind="turn")
                        rendered = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
                        narrations.append(rendered)
                        effects.append({"choice": "command", "input": item, "summary": rendered, "status": "applied", "result": val})
                        continue
                    except ValueError as exc:
                        # Fall through to direct Uypocode parse if command handler rejected raw Uypocode.
                        parsed = session.parser.parse(item, mode="Strict")
                        if not (parsed.ok and parsed.program and parsed.program.statements):
                            effects.append({"choice": "command", "input": item, "summary": str(exc), "status": "blocked"})
                            feedback_items.append(str(exc))
                            continue

            # 2. Direct Uypocode evaluation (Guided mode supports canonical + CNL + sketches)
            parsed = session.parser.parse(item, mode="Guided")
            if parsed.ok and parsed.program and parsed.program.statements:
                try:
                    val = session._commit_call(parsed.compiled_source, kind="turn")
                    rendered = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
                    narrations.append(rendered)
                    effects.append({"choice": "eval", "input": item, "summary": rendered, "status": "applied", "result": val})
                    continue
                except ValueError as exc:
                    effects.append({"choice": "eval", "input": item, "summary": str(exc), "status": "blocked"})
                    feedback_items.append(str(exc))
                    continue

            # 3. Record unrecognized prose as an open workspace note
            note_fb = f"Noted: {item}"
            session._add_note(item, kind="open_thread", status="open", feedback=note_fb)
            effects.append({"choice": "note", "input": item, "summary": note_fb, "status": "deferred"})
            feedback_items.append(note_fb)

        return {
            "narration": "\n".join(narrations),
            "perspective": "",
            "effects": effects,
            "notes": session.open_notes(),
            "feedback": " ".join(feedback_items),
            "view": self.view(session),
        }

    def compact_context(
        self,
        session: Any,
        inputs: Sequence[str],
        full_ctx: dict[str, Any],
        open_notes: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], list[tuple[str, int, Any]]]:
        joined_low = " ".join(inputs).lower()
        vocab = full_ctx.get("Vocabulary") if isinstance(full_ctx.get("Vocabulary"), dict) else {}
        state = full_ctx.get("State") if isinstance(full_ctx.get("State"), dict) else {}
        chunks: list[tuple[str, int, Any]] = []

        core = {
            "World": full_ctx.get("World"),
            "Status": full_ctx.get("Status"),
            "Scene": full_ctx.get("Scene"),
            "OpenNotes": [_compact_note(n) for n in open_notes if isinstance(n, dict)],
            "BindingNames": sorted(state.keys()),
        }
        for cname, cdata in _slice_mapping_chunks("state", state):
            mentioned = any(k.lower() in joined_low for k in cdata)
            chunks.append((cname, 100 if mentioned else 70, cdata))

        structs = vocab.get("structures") if isinstance(vocab.get("structures"), dict) else {}
        for cname, cdata in _slice_mapping_chunks("structures", structs):
            mentioned = any(k.lower() in joined_low for k in cdata)
            chunks.append((cname, 95 if mentioned else 60, cdata))

        funcs = vocab.get("functions") if isinstance(vocab.get("functions"), list) else []
        for cname, cdata in _slice_list_chunks("functions", funcs):
            mentioned = any(str(f).split("(", 1)[0].lower() in joined_low for f in cdata)
            chunks.append((cname, 90 if mentioned else 55, cdata))

        avail = vocab.get("available_dictionaries") if isinstance(vocab.get("available_dictionaries"), list) else []
        for cname, cdata in _slice_list_chunks("available_dicts", avail):
            mentioned = any(str(d.get("name", "")).lower() in joined_low for d in cdata if isinstance(d, dict))
            chunks.append((cname, 90 if mentioned else 20, cdata))

        return core, chunks
