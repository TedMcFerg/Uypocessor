"""Observe absent instance members at lookup time (Uypocode v7 Open mode).

Captures an immutable diagnostic when a call or field lookup misses on a live
instance without evaluating arguments or mutating state, ready for a human or
LLM agent to inspect or synthesize in future versions.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .parser import AttrAccess, CallExpr, SourceSpan, TrailingBlockExpr
from .writer import format_node

if TYPE_CHECKING:
    from .evaluator import UypoInstance, UypoModule


LANGUAGES = ("6.0", "6.1", "7.0")
MODES = ("Strict", "Guided", "Open")

_RESERVED = frozenset({
    "Is", "Is_Lineage", "Identical", "Content_Equals", "Field", "Inspect",
    "Snapshot", "Snapshots", "Diff", "Restore", "Copy", "DeepCopy", "Delete",
    "Migrate", "With", "Instance_ID", "To_Record", "Try", "Must", "On_Stall",
    "Each", "Times", "Run", "Call", "New",
})


@dataclass(frozen=True)
class ArgumentSyntax:
    kind: str
    name: str | None
    source: str


@dataclass(frozen=True)
class Resolution:
    """Immutable missing-member diagnostic containing no live objects."""

    observation: str
    action: str
    original_reason: str
    language: str
    mode: str
    caller: str
    form: str
    receiver_type: str
    owner_version: str
    receiver_id: str
    member: str
    call_source: str
    span: SourceSpan
    arguments: tuple[ArgumentSyntax, ...]
    caller_effect: str
    in_transaction: bool
    base_revision: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "observation": self.observation,
            "action": self.action,
            "original_reason": self.original_reason,
            "language": self.language,
            "mode": self.mode,
            "caller": self.caller,
            "form": self.form,
            "receiver_type": self.receiver_type,
            "owner_version": self.owner_version,
            "receiver_id": self.receiver_id,
            "member": self.member,
            "arity": len(self.arguments),
            "call_source": self.call_source,
            "span": {
                "line": self.span.line,
                "col": self.span.col,
                "end_line": self.span.end_line,
                "end_col": self.span.end_col,
            },
            "arguments": [
                {"kind": a.kind, "name": a.name, "source": a.source}
                for a in self.arguments
            ],
            "caller_effect": self.caller_effect,
            "in_transaction": self.in_transaction,
            "base_revision": self.base_revision,
        }


@dataclass(frozen=True)
class RelationResolver:
    """Policy for one call scope. A nested call can narrow permission, never widen it."""

    language: str = "7.0"
    mode: str = "Open"
    caller: str = "Session"

    def __post_init__(self) -> None:
        if self.language not in LANGUAGES:
            raise ValueError(f"Unsupported language {self.language!r}")
        if self.mode not in MODES:
            raise ValueError(f"Unsupported mode {self.mode!r}")

    def within(self, module: UypoModule | RelationResolver | None, modifiers=()) -> RelationResolver:
        caller = module.caller if isinstance(module, RelationResolver) else (module.name if module else "Session")
        language = module.language if module else self.language
        mode = module.mode if module else self.mode
        mode = next((m.name for m in modifiers if m.name in MODES), mode)
        if language not in LANGUAGES or mode not in MODES:
            return RelationResolver(self.language, "Strict", caller)
        language = min(self.language, language, key=LANGUAGES.index)
        mode = min(self.mode, mode, key=MODES.index)
        if (language, mode, caller) == (self.language, self.mode, self.caller):
            return self
        return RelationResolver(language, mode, caller)

    def capture(
        self,
        receiver: UypoInstance,
        site: AttrAccess | CallExpr | TrailingBlockExpr,
        *,
        effect: str,
        in_transaction: bool,
        original_reason: str,
    ) -> Resolution:
        target = site.target if isinstance(site, TrailingBlockExpr) else site
        member = target.callee if isinstance(target, CallExpr) else target
        is_call = not isinstance(site, AttrAccess)
        args: tuple[ArgumentSyntax, ...] = ()
        if isinstance(target, CallExpr):
            args = tuple(ArgumentSyntax(a.kind, a.name, format_node(a.value)) for a in target.args)
        if isinstance(site, TrailingBlockExpr):
            args += (ArgumentSyntax("block", None, format_node(site.body)),)

        observation = "Missing_Relation" if is_call else "Missing_Field"
        action = "Propagate_Stall"
        names = [arg.name for arg in args if arg.name is not None]
        if len(set(names)) != len(names):
            observation = "Invalid_Arguments"
        elif member.attr in _RESERVED:
            observation = "Reserved_Operation"
        elif self.mode != "Strict" and original_reason in {
            "Missing_Field", "Missing_Relation", "Unknown_Member", "Unknown_Method"
        }:
            if not is_call:
                action = "Request_Clarification"
            elif self.language == "7.0" and self.mode == "Open":
                action = "Request_Relation_Draft"
            else:
                action = "Suggest_Existing_Composition"

        structure = receiver.struct_def
        session = structure.module_name == "__workspace__"
        return Resolution(
            observation=observation,
            action=action,
            original_reason=original_reason,
            language=self.language,
            mode=self.mode,
            caller=self.caller,
            form="Call" if is_call else "Member",
            receiver_type=f"Session.{structure.name}" if session else structure.qualified_name,
            owner_version="0.0.0-draft" if session else structure.schema_version,
            receiver_id=receiver.instance_id,
            member=member.attr,
            call_source=format_node(site),
            span=site.span,
            arguments=args,
            caller_effect=effect,
            in_transaction=in_transaction,
        )
