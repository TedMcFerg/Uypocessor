"""Extracted World_Interface adapter for Animals / Farm Haven / Offline worlds.

All ``World_Interface`` RPG/simulation conventions — including flat v6.0
dictionary ordering, ``World.Perceive("player")``, ``CommandAction``,
``ImproviseAction``, ``NoteAction``, ``Places``/``OtherCharacters`` context
compaction, and build/social cue heuristics — live here rather than inside
the general processor core.
"""
from __future__ import annotations

import json
import re
from typing import Any, Sequence

from .generic import _compact_note, _slice_list_chunks, _slice_mapping_chunks, _uypo_lit

REQUIRED_WORLD_VIEW_FIELDS: frozenset[str] = frozenset(
    {"World", "Goal", "Scene", "Actions", "Status", "State"}
)

# Legacy flat v6.0 dictionary dependency ordering used by Animals/World_Interface bundles
# that omit explicit `Depends = [...]` headers.
WORLD_INTERFACE_DICTIONARY_RANK: dict[str, int] = {
    "Physical_Dictionary": 10,
    "Material_Dictionary": 20,
    "Agent_Dictionary": 30,
    "Character_Dictionary": 40,
    "Narrative_Dictionary": 50,
    "Action_Dictionary": 60,
    "World_Interface": 70,
    "Semantic_Interface": 80,
}

WORLD_BUILD_CUES: frozenset[str] = frozenset({
    "build", "fence", "enclosure", "construct", "craft", "extend", "wood",
    "hammer", "carpentry", "relation", "structure", "gate", "repair", "make",
})

WORLD_SOCIAL_CUES: frozenset[str] = frozenset({
    "hello", "hi", "hey", "goodbye", "bye", "greet", "say", "tell", "ask",
    "call", "wave", "speak", "talk", "everyone", "both", "all",
})

WORLD_EXPLORE_CUES: frozenset[str] = frozenset({
    "explore", "search", "find", "look", "inspect", "check", "inside", "enter",
    "barn", "store", "shed", "crawlspace", "attic", "woods", "creek", "pond",
    "radio", "meet", "stranger", "neighbor", "scavenge", "forage", "rumor",
})


def compact_world_object(obj: dict[str, Any]) -> dict[str, Any]:
    """Extract compact physical/item fields from a World_Interface place object."""
    out: dict[str, Any] = {
        "Name": obj.get("Name"),
        "Material": obj.get("Material"),
        "Quantity": obj.get("Quantity"),
        "Durability": obj.get("Durability"),
    }
    if obj.get("Container"):
        out["Container"] = obj["Container"]
    if obj.get("Uses"):
        out["Uses"] = obj["Uses"]
    return out


def compact_world_core(full_ctx: dict[str, Any], open_notes: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a focused, non-duplicated scene core for a World_Interface world."""
    details = full_ctx.get("Details") if isinstance(full_ctx.get("Details"), dict) else {}
    place = details.get("Place") if isinstance(details.get("Place"), dict) else {}
    compact_place: dict[str, Any] = {}
    if place:
        compact_place = {
            "Name": place.get("Name"),
            "Detail": place.get("Detail"),
            "Exits": place.get("Exits", []),
            "Objects": [
                compact_world_object(o)
                for o in (place.get("Objects") or [])
                if isinstance(o, dict)
            ],
        }
    other_chars = details.get("OtherCharacters") if isinstance(details.get("OtherCharacters"), list) else []
    roster = [
        {
            "Name": ch.get("Name"),
            "Location": ch.get("Location"),
            "Mood": ch.get("Mood"),
        }
        for ch in other_chars
        if isinstance(ch, dict)
    ]
    core: dict[str, Any] = {
        "World": full_ctx.get("World"),
        "Status": full_ctx.get("Status"),
        "Goal": full_ctx.get("Goal"),
        "Scene": full_ctx.get("Scene"),
        "Actions": full_ctx.get("Actions", []),
        "State": full_ctx.get("State", {}),
        "OpenNotes": [_compact_note(n) for n in open_notes if isinstance(n, dict)],
    }
    if compact_place:
        core["Place"] = compact_place
    if isinstance(details.get("CharactersHere"), list):
        core["CharactersHere"] = details["CharactersHere"]
    if roster:
        core["OtherCharactersRoster"] = roster
    if isinstance(details.get("Rules"), dict):
        core["Rules"] = details["Rules"]
    return core


def build_world_chunks(
    inputs: Sequence[str],
    full_ctx: dict[str, Any],
    open_notes: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[tuple[str, int, Any]]]:
    """Split a World_Interface workspace into compact scene core + prioritized chunks."""
    joined_low = " ".join(inputs).lower()
    tokens = set(re.findall(r"[a-z0-9_]+", joined_low))
    wants_build = bool(tokens & WORLD_BUILD_CUES)
    wants_social = bool(tokens & WORLD_SOCIAL_CUES)
    wants_explore = bool(tokens & WORLD_EXPLORE_CUES)
    notes_text = " ".join(str(n.get("Summary") or "") for n in open_notes if isinstance(n, dict)).lower()
    vocab = full_ctx.get("Vocabulary") if isinstance(full_ctx.get("Vocabulary"), dict) else {}

    core = compact_world_core(full_ctx, open_notes)
    details = full_ctx.get("Details") if isinstance(full_ctx.get("Details"), dict) else {}
    chunks: list[tuple[str, int, Any]] = []

    other_chars = details.get("OtherCharacters") if isinstance(details.get("OtherCharacters"), list) else []
    for ch in other_chars:
        if not isinstance(ch, dict):
            continue
        cname = str(ch.get("Name") or "character")
        clow = cname.lower()
        if clow in joined_low:
            prio = 100
        elif wants_social or clow in notes_text:
            prio = 75
        else:
            prio = 25
        chunks.append((f"character:{cname}", prio, ch))

    if isinstance(details.get("Construction"), dict):
        chunks.append(("construction", 95 if wants_build else 30, details["Construction"]))

    if isinstance(details.get("Subplots"), list) and details["Subplots"]:
        chunks.append(("subplots", 78 if (wants_social or wants_explore) else 62, details["Subplots"]))

    if isinstance(details.get("Archetypes"), list) and details["Archetypes"]:
        chunks.append(("archetypes", 70 if (wants_social or wants_explore) else 32, details["Archetypes"]))

    if isinstance(details.get("Lore"), dict) and details["Lore"]:
        chunks.append(("lore", 65 if wants_explore else 45, details["Lore"]))

    notes_block = full_ctx.get("Notes") if isinstance(full_ctx.get("Notes"), dict) else {}
    facts = notes_block.get("Facts") if isinstance(notes_block.get("Facts"), list) else []
    if facts:
        compact_facts = [_compact_note(f) for f in facts if isinstance(f, dict)]
        chunks.append(("world_facts", 60, compact_facts))

    structs = vocab.get("structures") if isinstance(vocab.get("structures"), dict) else {}
    if structs:
        for cname, cdata in _slice_mapping_chunks("structures", structs):
            mentioned = any(k.lower() in joined_low for k in cdata)
            prio = 90 if (wants_build or mentioned) else 10
            chunks.append((cname, prio, cdata))

    funcs = vocab.get("functions") if isinstance(vocab.get("functions"), list) else []
    if funcs:
        for cname, cdata in _slice_list_chunks("functions", funcs):
            mentioned = any(str(f).split("(", 1)[0].lower() in joined_low for f in cdata)
            prio = 85 if (wants_build or mentioned) else 5
            chunks.append((cname, prio, cdata))

    return core, chunks


def build_world_proposal_expr(
    prop: dict[str, Any],
    *,
    defer_on_block_default: bool = False,
    sanitize_effects: Any = None,
) -> tuple[str, str]:
    """Translate a structured proposal dict into a safe World_Interface Uypocode call."""
    choice = str(prop.get("choice") or "").strip().lower()
    defer = bool(prop.get("defer_on_block", defer_on_block_default))
    if choice == "play":
        cmd = str(prop.get("command") or prop.get("target") or "").strip()
        if not cmd:
            raise ValueError("Missing command for play proposal.")
        expr = f"CommandAction({_uypo_lit(cmd)})"
        if defer:
            expr = f'{expr}.Set("DeferOnBlock", True)'
            if prop.get("summary"):
                expr = f'{expr}.Set("Summary", {_uypo_lit(str(prop["summary"]).strip())})'
            if prop.get("feedback"):
                expr = f'{expr}.Set("Feedback", {_uypo_lit(str(prop["feedback"]).strip())})'
        return "play", expr

    if choice == "improvise":
        intent = str(prop.get("intent") or "act").strip()
        target = str(prop.get("target") or "scene").strip()
        summary = str(prop.get("summary") or f"{intent} {target}").strip()
        raw_cost = prop.get("energy_cost", 0)
        energy_cost = float(raw_cost) if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool) else 0
        raw_effects = prop.get("effects")
        effects = sanitize_effects(raw_effects) if callable(sanitize_effects) else (raw_effects if isinstance(raw_effects, dict) else {})
        feedback = str(prop.get("feedback") or "").strip()
        expr = (
            f"ImproviseAction({_uypo_lit(intent)}, {_uypo_lit(target)}, {_uypo_lit(summary)}, "
            f"EnergyCost = {_uypo_lit(energy_cost)}, Effects = {_uypo_lit(effects)}, "
            f"Feedback = {_uypo_lit(feedback)})"
        )
        if defer:
            expr = f'{expr}.Set("DeferOnBlock", True)'
        return "improvise", expr

    if choice == "note":
        summary = str(prop.get("summary") or prop.get("feedback") or "").strip()
        if not summary:
            raise ValueError("Missing summary for note proposal.")
        kind = str(prop.get("kind") or "outcome").strip().lower()
        if kind not in ("outcome", "open_thread", "observation", "world_fact", "stall"):
            kind = "outcome"
        status = str(prop.get("status") or ("open" if kind in ("open_thread", "stall") else "noted")).strip().lower()
        if status not in ("open", "revisited", "noted", "resolved", "superseded"):
            status = "noted"
        subject_raw = prop.get("subject")
        subject = str(subject_raw).strip() if isinstance(subject_raw, str) and subject_raw.strip() else None
        feedback = str(prop.get("feedback") or "").strip()
        expr = (
            f"NoteAction({_uypo_lit(summary)}, Kind = {_uypo_lit(kind)}, "
            f"Subject = {_uypo_lit(subject)}, Status = {_uypo_lit(status)}, "
            f"Feedback = {_uypo_lit(feedback)})"
        )
        return "note", expr

    raise ValueError(f"Unsupported world batch proposal choice: {choice!r}")


_OFFLINE_STOPWORDS = {
    "a", "an", "the", "to", "at", "in", "on", "of", "for", "my", "our", "me",
    "i", "want", "please", "can", "we", "try", "and", "with", "into", "from", "up", "out",
}

_OFFLINE_SYNONYMS: dict[str, set[str]] = {
    "listen": {"tune", "radio", "hear", "check"},
    "hear": {"tune", "radio", "listen"},
    "radio": {"tune", "radio"},
    "upstairs": {"upper", "upper_level", "bedrooms"},
    "downstairs": {"lower", "lower_level", "basement", "utility"},
    "basement": {"lower", "lower_level", "utility"},
    "outside": {"driveway", "yard", "driveway_yard"},
    "walk": {"go", "move"},
    "head": {"go", "move"},
    "enter": {"go", "move"},
    "swap": {"switch", "play", "lead"},
    "change": {"switch", "play", "lead"},
    "collect": {"fill", "gather", "draw"},
    "bathtub": {"bathtubs", "tub", "water", "fill"},
    "bathtubs": {"bathtub", "tub", "water", "fill"},
    "tub": {"bathtubs", "water", "fill"},
    "pots": {"fill", "water", "bathtubs"},
}


def _tokenize_intent(text: str) -> set[str]:
    raw_tokens = re.findall(r"[a-z0-9_]+", text.lower())
    out: set[str] = set()
    for tok in raw_tokens:
        if tok in _OFFLINE_STOPWORDS:
            continue
        out.add(tok)
        if "_" in tok:
            out.update(p for p in tok.split("_") if p and p not in _OFFLINE_STOPWORDS)
    return out


def _expand_intent_tokens(tokens: set[str]) -> set[str]:
    expanded = set(tokens)
    for tok in list(tokens):
        expanded.update(_OFFLINE_SYNONYMS.get(tok, ()))
    return expanded


def _match_offline_world_command(
    adapter: WorldInterfaceAdapter,
    session: Any,
    item: str,
) -> tuple[str, str] | None:
    """Deterministically match a natural-language phrase to an allowed live Suggestion or Action."""
    q_core = _tokenize_intent(item)
    if not q_core:
        return None
    q_exp = _expand_intent_tokens(q_core)

    view = adapter.view(session)
    candidates: list[tuple[str, str]] = []  # (command, label)
    seen_cmds: set[str] = set()

    raw_sugs = view.get("Suggestions")
    if isinstance(raw_sugs, list):
        for entry in raw_sugs:
            if isinstance(entry, dict):
                cmd = str(entry.get("Command") or entry.get("Action") or "").strip()
                lbl = str(entry.get("Label") or entry.get("Text") or cmd).strip()
            elif isinstance(entry, str) and entry.strip():
                cmd = entry.strip()
                lbl = cmd
            else:
                continue
            if cmd and cmd.lower() not in seen_cmds:
                seen_cmds.add(cmd.lower())
                candidates.append((cmd, lbl))

    raw_actions = view.get("Actions")
    if isinstance(raw_actions, list):
        for act in raw_actions:
            cmd = str(act).strip()
            if cmd and cmd.lower() not in seen_cmds:
                seen_cmds.add(cmd.lower())
                candidates.append((cmd, cmd))

    scored: list[tuple[float, str, str]] = []
    for cmd, lbl in candidates:
        c_tokens = _tokenize_intent(f"{cmd} {lbl}")
        if not c_tokens:
            continue
        direct_hits = len(q_core & c_tokens)
        expanded_hits = len(q_exp & c_tokens)
        if expanded_hits == 0:
            continue
        # Score favors direct noun/verb overlap + coverage of user query
        score = direct_hits * 2.0 + (expanded_hits - direct_hits) * 1.1 + (expanded_hits / max(len(q_core), 1))
        if direct_hits >= 1 or expanded_hits >= 2:
            scored.append((score, cmd, lbl))

    if not scored:
        return None
    scored.sort(key=lambda t: (-t[0], t[1]))
    top_score, top_cmd, top_lbl = scored[0]
    # Avoid ambiguous guesses when two completely different commands tie equally
    if len(scored) > 1 and abs(top_score - scored[1][0]) < 0.05 and top_score < 3.0:
        return None
    decision = adapter.preview(session, top_cmd)
    if isinstance(decision, dict) and decision.get("Allowed"):
        return top_cmd, top_lbl
    return None


class WorldInterfaceAdapter:
    """Adapter for worlds exporting the Animals/Offline ``World_Interface`` contract."""

    name = "world_interface"

    def matches(self, session: Any) -> bool:
        return bool(
            session.has_binding("World")
            and session.has_binding("Evaluate")
            and session.has_binding("Apply")
        )

    def initialize(self, session: Any) -> dict[str, Any]:
        session._sync()
        if session.has_binding("Initialize"):
            view = session._read_call("Initialize()")
            if not isinstance(view, dict) or not REQUIRED_WORLD_VIEW_FIELDS.issubset(view):
                raise ValueError("The world did not return a complete initial view.")
            return view
        return self.view(session)

    def view(self, session: Any) -> dict[str, Any]:
        session._sync()
        if session.has_binding("World"):
            v = session._read_call('World.Perceive("player")')
            if isinstance(v, dict):
                v.setdefault("Actions", [])
                v.setdefault("State", {})
                return v
        if session.has_binding("Perceive"):
            v = session._read_call("Perceive()")
            if isinstance(v, dict):
                v.setdefault("Actions", [])
                v.setdefault("State", {})
                return v
        raise ValueError("World_Interface adapter expected World.Perceive or Perceive binding.")

    def context(self, session: Any) -> dict[str, Any]:
        session._sync()
        if session.has_binding("World"):
            try:
                ctx = session._read_call("World.Context()")
                base = ctx if isinstance(ctx, dict) else {"View": self.view(session)}
            except ValueError:
                base = self.view(session)
        else:
            base = self.view(session)
        base["Vocabulary"] = session.vocabulary_snapshot()
        return base

    def preview(self, session: Any, text: str) -> dict[str, Any]:
        session._sync()
        if session.has_binding("CommandAction"):
            return session._read_call(f"Evaluate(CommandAction({json.dumps(text, ensure_ascii=False)}))")
        return {"Allowed": False, "Error": "World does not export CommandAction."}

    def offline_turn(self, session: Any, cleaned: list[str]) -> dict[str, Any]:
        narrations: list[str] = []
        effects: list[dict[str, Any]] = []
        feedback_items: list[str] = []
        for item in cleaned:
            decision = self.preview(session, item)
            matched_cmd: str | None = None
            matched_lbl: str = ""
            if isinstance(decision, dict) and decision.get("Allowed"):
                matched_cmd = item
            else:
                matched = _match_offline_world_command(self, session, item)
                if matched is not None:
                    matched_cmd, matched_lbl = matched

            if matched_cmd is not None:
                result = session._commit_call(f"Apply(CommandAction({_uypo_lit(matched_cmd)}))", kind="turn")
                narrations.append(str(result))
                eff: dict[str, Any] = {"choice": "play", "input": item, "command": matched_cmd, "summary": str(result), "status": "applied"}
                if matched_lbl and matched_cmd != item:
                    eff["matched_label"] = matched_lbl
                effects.append(eff)
            else:
                note_feedback = f"Noted for open play: {item}"
                try:
                    session._add_note(
                        f"Player input without a fixed rule: {item}",
                        kind="open_thread",
                        status="open",
                        feedback=note_feedback,
                    )
                except ValueError:
                    pass
                effects.append({"choice": "note", "input": item, "summary": note_feedback, "status": "deferred"})
                feedback_items.append(f"Held as an open workspace note ({item!r}).")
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
        return build_world_chunks(inputs, full_ctx, open_notes)
