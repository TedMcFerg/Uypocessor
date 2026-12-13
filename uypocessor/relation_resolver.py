"""Observe absent instance members at lookup time (Master Dictionary v7 §§2, 4, 6).

Only the evaluator knows which lookup failed. Never infer a relation from a
stall message, evaluate an argument, or invoke a provider during diagnosis.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .uypo_parser import AttrAccess, CallExpr, SourceSpan, TrailingBlockExpr
from .uypo_writer import format_node

if TYPE_CHECKING:
    from .evaluator import UypoInstance, UypoModule


LANGUAGES = ("6.0", "6.1", "7.0")
MODES = ("Strict", "Guided", "Open")

# Even an unimplemented kernel/control operation is not a project extension.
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
    """Immutable diagnostic. Contains no live objects or evaluated argument values."""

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


@dataclass(frozen=True)
class RelationResolver:
    """Policy for one call scope. The caller opts in, never the receiver."""

    language: str = "6.1"
    mode: str = "Strict"
    caller: str = "Session"

    def __post_init__(self):
        if self.language not in LANGUAGES:
            raise ValueError(f"Unsupported language {self.language!r}")
        if self.mode not in MODES:
            raise ValueError(f"Unsupported mode {self.mode!r}")

    def within(self, module: UypoModule | RelationResolver | None, modifiers=()) -> RelationResolver:
        """A nested call can narrow the caller's permission, never widen it."""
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
        self, receiver: UypoInstance, site: AttrAccess | CallExpr | TrailingBlockExpr,
        *, effect: str, in_transaction: bool, original_reason: str,
    ) -> Resolution:
        """Call only at the final absent-member branch for a live instance."""
        target = site.target if isinstance(site, TrailingBlockExpr) else site
        member = target.callee if isinstance(target, CallExpr) else target
        is_call = not isinstance(site, AttrAccess)
        args = ()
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
            observation=observation, action=action, original_reason=original_reason,
            language=self.language, mode=self.mode,
            caller=self.caller,
            form="Call" if is_call else "Member",
            receiver_type=f"Session.{structure.name}" if session else structure.qualified_name,
            owner_version="0.0.0-draft" if session else structure.schema_version,
            receiver_id=receiver.instance_id, member=member.attr, call_source=format_node(site),
            span=site.span, arguments=args, caller_effect=effect, in_transaction=in_transaction,
        )
