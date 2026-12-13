"""Native .uypo LALR(1) parser, post-lexer, CNL/Sketch ingress, and AST model
for Uypocessor (Uypocode v6.1).
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from lark import Discard, Lark, Token, Transformer, UnexpectedInput, v_args
from lark.lark import PostLex
from lark.exceptions import VisitError

DEFAULT_GRAMMAR_PATH = Path(__file__).resolve().parent / "uypo_grammar.lark"

HEADER_KIND_RE = re.compile(
    r"^\s*//\s*@uypo-kind\s*:\s*([A-Za-z0-9_-]+)",
    re.MULTILINE,
)
MD_UYPO_BLOCK_RE = re.compile(
    r"```(?:uypocode|uypo)\s*\r?\n(.*?)```",
    re.DOTALL | re.IGNORECASE,
)


# ----------------------------------------------------------------------
# Source Spans & AST Node Hierarchy
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class SourceSpan:
    line: int = 1
    col: int = 1
    end_line: int = 1
    end_col: int = 1


@dataclass(frozen=True)
class ASTNode:
    span: SourceSpan = field(default_factory=SourceSpan, kw_only=True)


# --- Top-Level & Module Nodes ---


@dataclass(frozen=True)
class Program(ASTNode):
    statements: tuple[ASTNode, ...]
    file_kind: str = "module"  # "dictionary" | "world" | "catalog" | "sketch" | "test" | "module"
    source_name: str = "<input>"


@dataclass(frozen=True)
class ImportStmt(ASTNode):
    module_path: tuple[str, ...]
    version: str | None = None
    selective: tuple[str, ...] = ()
    alias: str | None = None


@dataclass(frozen=True)
class BoundaryBlock(ASTNode):
    attrs: tuple[tuple[str, ASTNode], ...]


@dataclass(frozen=True)
class DictionaryDecl(ASTNode):
    name: str
    docstring: str | None = None
    attrs: tuple[tuple[str, ASTNode], ...] = ()
    boundary: BoundaryBlock | None = None
    items: tuple[ASTNode, ...] = ()


@dataclass(frozen=True)
class TypeAtom(ASTNode):
    name: str
    type_args: tuple[TypeExpr, ...] = ()
    nullable: bool = False


@dataclass(frozen=True)
class TypeExpr(ASTNode):
    options: tuple[TypeAtom, ...]


@dataclass(frozen=True)
class Modifier(ASTNode):
    name: str
    args: tuple[CallArg, ...] = ()


@dataclass(frozen=True)
class FieldDecl(ASTNode):
    name: str
    type_expr: TypeExpr
    default: ASTNode | None = None


@dataclass(frozen=True)
class StructureDecl(ASTNode):
    name: str
    parent: str | None = None
    modifiers: tuple[Modifier, ...] = ()
    docstring: str | None = None
    fields: tuple[FieldDecl, ...] = ()


@dataclass(frozen=True)
class Param(ASTNode):
    name: str
    type_expr: TypeExpr | None = None
    default: ASTNode | None = None


@dataclass(frozen=True)
class Block(ASTNode):
    statements: tuple[ASTNode, ...]


@dataclass(frozen=True)
class RelationDecl(ASTNode):
    target_path: tuple[str, ...]
    params: tuple[Param, ...] = ()
    return_type: TypeExpr | None = None
    modifiers: tuple[Modifier, ...] = ()
    body: Block = field(default_factory=lambda: Block(()))


@dataclass(frozen=True)
class FunctionDecl(ASTNode):
    name: str
    params: tuple[Param, ...] = ()
    return_type: TypeExpr | None = None
    modifiers: tuple[Modifier, ...] = ()
    body: Block = field(default_factory=lambda: Block(()))


@dataclass(frozen=True)
class SketchDecl(ASTNode):
    """v6.1 deferred loose object declaration: `Sketch Table : Legs = 4, Top = "flat"`."""

    name: str
    fields: tuple[tuple[str, ASTNode], ...]
    docstring: str | None = None


# --- Statements ---


@dataclass(frozen=True)
class BindStmt(ASTNode):
    name: str
    value: ASTNode


@dataclass(frozen=True)
class AssignStmt(ASTNode):
    target: ASTNode  # VarRef | AttrAccess | IndexAccess
    value: ASTNode


@dataclass(frozen=True)
class MustStmt(ASTNode):
    condition: ASTNode
    else_expr: ASTNode | None = None


@dataclass(frozen=True)
class ReturnStmt(ASTNode):
    value: ASTNode | None = None


@dataclass(frozen=True)
class BreakStmt(ASTNode):
    value: ASTNode | None = None


@dataclass(frozen=True)
class SkipStmt(ASTNode):
    pass


# --- Control Flow Expressions ---


@dataclass(frozen=True)
class IfExpr(ASTNode):
    branches: tuple[tuple[ASTNode, Block], ...]
    else_block: Block | None = None


@dataclass(frozen=True)
class WhenPatternAtom(ASTNode):
    kind: str  # "string" | "number" | "range" | "bool" | "null" | "ident"
    value: Any


@dataclass(frozen=True)
class WhenArm(ASTNode):
    patterns: tuple[WhenPatternAtom, ...]  # empty tuple marks `Else =>`
    body: ASTNode
    is_else: bool = False


@dataclass(frozen=True)
class WhenExpr(ASTNode):
    subject: ASTNode
    arms: tuple[WhenArm, ...]


@dataclass(frozen=True)
class WhileExpr(ASTNode):
    condition: ASTNode
    body: Block


@dataclass(frozen=True)
class TryExpr(ASTNode):
    try_block: Block
    catch_var: str | None
    on_stall_block: Block


@dataclass(frozen=True)
class TransactionExpr(ASTNode):
    body: Block


# --- Operators, Imprecision & Access Expressions ---


@dataclass(frozen=True)
class UnaryOp(ASTNode):
    op: str  # "-" | "not"
    operand: ASTNode


@dataclass(frozen=True)
class BinaryOp(ASTNode):
    op: str
    left: ASTNode
    right: ASTNode


@dataclass(frozen=True)
class ApproxExpr(ASTNode):
    """v6.1 numeric/value approximation: `~5`."""

    value: ASTNode


@dataclass(frozen=True)
class RangeExpr(ASTNode):
    """v6.1 bounded interval: `3..7`."""

    low: ASTNode
    high: ASTNode


@dataclass(frozen=True)
class SpreadExpr(ASTNode):
    """v6.1 center +- spread uncertainty: `5 +- 1.5`."""

    center: ASTNode
    spread: ASTNode


@dataclass(frozen=True)
class SketchLit(ASTNode):
    """v6.1 inline deferred draft: `~(Legs = 4, Top = "flat")`."""

    fields: tuple[tuple[str, ASTNode], ...]


@dataclass(frozen=True)
class RefExpr(ASTNode):
    target_path: tuple[str, ...]
    call_args: tuple[CallArg, ...] | None = None


@dataclass(frozen=True)
class AttrAccess(ASTNode):
    target: ASTNode
    attr: str


@dataclass(frozen=True)
class CallArg(ASTNode):
    kind: str  # "pos" | "named" | "lambda"
    value: ASTNode
    name: str | None = None


@dataclass(frozen=True)
class CallExpr(ASTNode):
    callee: ASTNode
    args: tuple[CallArg, ...]


@dataclass(frozen=True)
class IndexAccess(ASTNode):
    target: ASTNode
    index: ASTNode


@dataclass(frozen=True)
class TrailingBlockExpr(ASTNode):
    target: ASTNode
    body: Block


# --- Literals & References ---


@dataclass(frozen=True)
class NumberLit(ASTNode):
    value: int | float


@dataclass(frozen=True)
class StringLit(ASTNode):
    value: str


@dataclass(frozen=True)
class BoolLit(ASTNode):
    value: bool


@dataclass(frozen=True)
class NullLit(ASTNode):
    pass


@dataclass(frozen=True)
class VarRef(ASTNode):
    name: str
    version: str | None = None


@dataclass(frozen=True)
class ListLit(ASTNode):
    items: tuple[ASTNode, ...]


@dataclass(frozen=True)
class RecordLit(ASTNode):
    fields: tuple[tuple[str, ASTNode], ...]


# --- Parse Results & Diagnostics ---


@dataclass(frozen=True)
class ParseStall:
    """First-class Uypocode Stall envelope for parse/syntax failures."""

    reason: str
    detail: str
    snippet: str = ""
    span: SourceSpan = field(default_factory=SourceSpan)
    expected: tuple[str, ...] = ()
    resume_hint: str = (
        "Check Uypocode v6.1 syntax (braces, := vs =, or use Sketch Name : Key = Val)."
    )

    def to_uypo_dict(self) -> dict[str, Any]:
        return {
            "__uypo__": "Stall",
            "reason": self.reason,
            "detail": self.detail,
            "snippet": self.snippet,
            "span": [self.span.line, self.span.col, self.span.end_line, self.span.end_col],
            "expected": list(self.expected),
            "resume_hint": self.resume_hint,
        }


@dataclass(frozen=True)
class ParseResult:
    ok: bool
    program: Program | None = None
    stall: ParseStall | None = None
    surface: str = "Canonical"  # "Canonical" | "Precise_English" | "Loose_Sketch" | "Natural_Prose"
    compiled_source: str = ""


@dataclass(frozen=True)
class RouteDecision:
    route: str  # "deterministic_local" | "llm_semantic"
    surface: str
    confidence: float
    parse_result: ParseResult | None = None
    reason: str = ""


def ast_to_dict(node: Any) -> Any:
    """Convert frozen AST dataclasses into JSON-serializable nested dicts."""
    if dataclasses.is_dataclass(node) and not isinstance(node, type):
        out: dict[str, Any] = {"__node__": type(node).__name__}
        for f in dataclasses.fields(node):
            val = getattr(node, f.name)
            if f.name == "span" and isinstance(val, SourceSpan):
                out["span"] = [val.line, val.col, val.end_line, val.end_col]
            else:
                out[f.name] = ast_to_dict(val)
        return out
    if isinstance(node, (list, tuple)):
        return [ast_to_dict(item) for item in node]
    if isinstance(node, dict):
        return {str(k): ast_to_dict(v) for k, v in node.items()}
    return node


# ----------------------------------------------------------------------
# Post-Lexer (Multiline Continuation & Lookahead Filtering)
# ----------------------------------------------------------------------


# Operators after which a NEWLINE is always a line continuation, never a statement break.
_CONTINUATION_PREV_VALUES: frozenset[str] = frozenset(
    {
        ",",
        ".",
        "(",
        "[",
        "+",
        "-",
        "*",
        "/",
        "%",
        "==",
        "!=",
        "<=",
        ">=",
        "<",
        ">",
        "and",
        "or",
        "not",
        "..",
        "+-",
        ":=",
        "=",
        "=>",
        "->",
        "|",
    }
)


class UypoPostLex(PostLex):
    """Strips continuation NEWLINEs while preserving statement separators inside `{ ... }`."""

    always_accept = ("NEWLINE",)

    def process(self, stream: Iterator[Token]) -> Iterator[Token]:
        tokens = list(stream)
        n = len(tokens)
        delim_stack: list[str] = []
        last_emitted: Token | None = None

        i = 0
        while i < n:
            tok = tokens[i]
            if tok.type != "NEWLINE":
                # The v6 grammar permits these soft keywords as member names.
                if last_emitted is not None and last_emitted.value == "." and tok.type in {
                    "_KW_TRY", "_KW_MUST", "_KW_RETURN", "_KW_WHEN", "_KW_WHILE",
                    "_KW_TRANSACTION", "_KW_BOUNDARY", "_KW_IMPORT", "_KW_DICTIONARY",
                    "_KW_STRUCTURE", "_KW_RELATION", "_KW_FUNCTION", "SKETCH_KW",
                }:
                    tok = Token.new_borrow_pos("IDENT", tok.value, tok)
                val = tok.value
                if val in ("(", "[", "{"):
                    delim_stack.append(val)
                elif val in (")", "]", "}") and delim_stack:
                    delim_stack.pop()
                yield tok
                last_emitted = tok
                i += 1
                continue

            # Collapse consecutive NEWLINEs and inspect the next real token
            j = i
            while j < n and tokens[j].type == "NEWLINE":
                j += 1

            # Drop leading/trailing file newlines
            if last_emitted is None or j >= n:
                i = j
                continue

            next_tok = tokens[j]
            next_next_tok = tokens[j + 1] if (j + 1) < n else None

            # 1. Inside `(...)` or `[...]` (when not nested inside `{...}`): drop newlines
            if delim_stack and delim_stack[-1] in ("(", "["):
                i = j
                continue

            # 2. Leading dot continuation (`Pulse\n    .Propagate(C)`)
            if next_tok.value == ".":
                i = j
                continue

            # 3. `If ... { ... }\n Else ...` or `Must ...\n Else ...`
            #    IMPORTANT: keep newline before `Else =>` inside `When { ... }`!
            if next_tok.value == "Else" and (
                next_next_tok is None or next_next_tok.value != "=>"
            ):
                i = j
                continue

            # 4. `Try { ... }\n On_Stall ...`
            if next_tok.value == "On_Stall":
                i = j
                continue

            # 5. Trailing continuation operator (`A +\n B`, `X :=\n ...`)
            if last_emitted.value in _CONTINUATION_PREV_VALUES:
                i = j
                continue

            # 6. Drop redundant newline right after `{` or `;`, or right before `}`
            if last_emitted.value in ("{", ";") or next_tok.value == "}":
                i = j
                continue

            # Otherwise emit a single NEWLINE statement separator
            yield tok
            last_emitted = tok
            i = j


# ----------------------------------------------------------------------
# Internal Transformer Helpers & AST Builder
# ----------------------------------------------------------------------


class _SemanticSyntaxError(Exception):
    def __init__(self, reason: str, detail: str, span: SourceSpan) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail
        self.span = span


@dataclass(frozen=True)
class _Docstring:
    text: str


@dataclass(frozen=True)
class _ImportRest:
    subpath: tuple[str, ...] = ()
    version: str | None = None
    selective: tuple[str, ...] = ()


@dataclass(frozen=True)
class _ReturnType:
    type_expr: TypeExpr


@dataclass(frozen=True)
class _ModifierList:
    modifiers: tuple[Modifier, ...]


@dataclass(frozen=True)
class _BindRHS:
    value: ASTNode


@dataclass(frozen=True)
class _AssignRHS:
    value: ASTNode


@dataclass(frozen=True)
class _ElseTail:
    elifs: tuple[tuple[ASTNode, Block], ...]
    else_block: Block | None


def _meta_span(meta: Any) -> SourceSpan:
    if meta is None or getattr(meta, "empty", True):
        return SourceSpan()
    return SourceSpan(
        line=int(getattr(meta, "line", 1)),
        col=int(getattr(meta, "column", 1)),
        end_line=int(getattr(meta, "end_line", getattr(meta, "line", 1))),
        end_col=int(getattr(meta, "end_column", getattr(meta, "column", 1))),
    )


def _unescape_string(raw_token: str) -> str:
    try:
        return str(json.loads(raw_token))
    except json.JSONDecodeError:
        return raw_token[1:-1]


def _parse_number(raw: str) -> int | float:
    if "." in raw:
        return float(raw)
    return int(raw)


def _flatten_seq(items: Sequence[Any]) -> list[Any]:
    out: list[Any] = []
    for item in items:
        if isinstance(item, Token) and item.type in ("NEWLINE", "SEMI"):
            continue
        if isinstance(item, list):
            out.extend(item)
        elif item is not None:
            out.append(item)
    return out


class UypoTransformer(Transformer):
    """Transforms Lark parse trees into frozen Uypocode v6.1 AST nodes."""
    def NEWLINE(self, _tok: Token) -> Any:
        return Discard

    def SEMI(self, _tok: Token) -> Any:
        return Discard
    def __init__(self, source: str, source_name: str = "<input>", file_kind: str = "module") -> None:
        super().__init__()
        self.source = source
        self.source_name = source_name
        self.file_kind = file_kind

    # --- Lists & Helpers ---

    def stmt_list(self, items: list[Any]) -> list[ASTNode]:
        return _flatten_seq(items)

    def dict_body(self, items: list[Any]) -> list[Any]:
        return _flatten_seq(items)

    def boundary_body(self, items: list[Any]) -> list[tuple[str, ASTNode]]:
        return _flatten_seq(items)

    def struct_body(self, items: list[Any]) -> list[Any]:
        return _flatten_seq(items)

    def param_list(self, items: list[Any]) -> list[Param]:
        return _flatten_seq(items)

    def sketch_inline_items(self, items: list[Any]) -> list[tuple[str, ASTNode]]:
        return _flatten_seq(items)

    def sketch_block_items(self, items: list[Any]) -> list[Any]:
        return _flatten_seq(items)

    def type_args(self, items: list[Any]) -> list[TypeExpr]:
        return _flatten_seq(items)

    def when_arms(self, items: list[Any]) -> list[WhenArm]:
        return _flatten_seq(items)

    def list_items(self, items: list[Any]) -> list[ASTNode]:
        return _flatten_seq(items)

    def record_fields(self, items: list[Any]) -> list[tuple[str, ASTNode]]:
        return _flatten_seq(items)

    def arg_list(self, items: list[Any]) -> list[CallArg]:
        return _flatten_seq(items)

    def ident_list(self, items: list[Any]) -> list[str]:
        return [str(tok) for tok in _flatten_seq(items)]

    def dotted_name(self, items: list[Token]) -> tuple[str, ...]:
        return tuple(str(tok) for tok in items)

    def version_pin(self, items: list[Token]) -> str:
        return _unescape_string(str(items[0]))

    def docstring(self, items: list[Token]) -> _Docstring:
        return _Docstring(_unescape_string(str(items[0])))

    # --- Top-Level ---

    @v_args(meta=True)
    def start(self, meta: Any, items: list[Any]) -> Program:
        stmts = tuple(_flatten_seq(items))
        return Program(
            statements=stmts,
            file_kind=self.file_kind,
            source_name=self.source_name,
            span=_meta_span(meta),
        )

    # --- Imports ---

    def import_subpath(self, items: list[Any]) -> _ImportRest:
        head = str(items[0])
        if len(items) > 1 and isinstance(items[1], _ImportRest):
            rest = items[1]
            return _ImportRest(
                subpath=(head, *rest.subpath),
                version=rest.version,
                selective=rest.selective,
            )
        return _ImportRest(subpath=(head,))

    def import_selective(self, items: list[Any]) -> _ImportRest:
        return _ImportRest(selective=tuple(items[0]))

    def import_versioned(self, items: list[Any]) -> _ImportRest:
        ver = str(items[0])
        sel = tuple(items[1]) if len(items) > 1 else ()
        return _ImportRest(version=ver, selective=sel)

    @v_args(meta=True)
    def import_stmt(self, meta: Any, items: list[Any]) -> ImportStmt:
        root = str(items[0])
        rest = _ImportRest()
        alias: str | None = None
        for item in items[1:]:
            if isinstance(item, _ImportRest):
                rest = item
            else:
                alias = str(item)
        return ImportStmt(
            module_path=(root, *rest.subpath),
            version=rest.version,
            selective=rest.selective,
            alias=alias,
            span=_meta_span(meta),
        )

    # --- Dictionaries & Boundaries ---

    def boundary_attr(self, items: list[Any]) -> tuple[str, ASTNode]:
        return (str(items[0]), items[1])

    @v_args(meta=True)
    def boundary_block(self, meta: Any, items: list[Any]) -> BoundaryBlock:
        attrs = tuple(items[0]) if items else ()
        return BoundaryBlock(attrs=attrs, span=_meta_span(meta))

    def dict_attr(self, items: list[Any]) -> tuple[str, ASTNode]:
        return (str(items[0]), items[1])

    @v_args(meta=True)
    def dictionary_decl(self, meta: Any, items: list[Any]) -> DictionaryDecl:
        name = str(items[0])
        body = items[1] if len(items) > 1 else []
        doc: str | None = None
        attrs: list[tuple[str, ASTNode]] = []
        boundary: BoundaryBlock | None = None
        decls: list[ASTNode] = []

        for entry in body:
            if isinstance(entry, _Docstring) and doc is None:
                doc = entry.text
            elif isinstance(entry, BoundaryBlock):
                boundary = entry
            elif isinstance(entry, tuple) and len(entry) == 2:
                attrs.append(entry)
            elif isinstance(entry, ASTNode):
                decls.append(entry)

        return DictionaryDecl(
            name=name,
            docstring=doc,
            attrs=tuple(attrs),
            boundary=boundary,
            items=tuple(decls),
            span=_meta_span(meta),
        )

    # --- Types & Modifiers ---

    def type_name(self, items: list[Any]) -> str:
        first = items[0]
        if isinstance(first, tuple):
            return ".".join(first)
        return str(first)

    @v_args(meta=True)
    def type_atom(self, meta: Any, items: list[Any]) -> TypeAtom:
        name = str(items[0])
        args: tuple[TypeExpr, ...] = ()
        nullable = False
        for item in items[1:]:
            if isinstance(item, list):
                args = tuple(item)
            elif isinstance(item, Token) and item.type == "QMARK":
                nullable = True
        return TypeAtom(name=name, type_args=args, nullable=nullable, span=_meta_span(meta))

    @v_args(meta=True)
    def type_expr(self, meta: Any, items: list[TypeAtom]) -> TypeExpr:
        return TypeExpr(options=tuple(items), span=_meta_span(meta))

    def return_type(self, items: list[TypeExpr]) -> _ReturnType:
        return _ReturnType(items[0])

    @v_args(meta=True)
    def modifier(self, meta: Any, items: list[Any]) -> Modifier:
        name = str(items[0])
        args = tuple(items[1]) if len(items) > 1 else ()
        return Modifier(name=name, args=args, span=_meta_span(meta))

    def modifier_list(self, items: list[Modifier]) -> list[Modifier]:
        return list(items)

    def modifier_clause(self, items: list[Any]) -> _ModifierList:
        return _ModifierList(tuple(items[0]))

    # --- Structures, Relations, Functions, Sketches ---

    def boundary_name(self, items: list[Any]) -> str:
        return "Boundary"

    @v_args(meta=True)
    def field_decl(self, meta: Any, items: list[Any]) -> FieldDecl:
        name = str(items[0])
        if len(items) > 1 and isinstance(items[1], TypeExpr):
            type_expr = items[1]
            default = items[2] if len(items) > 2 else None
        else:
            type_expr = TypeExpr(options=(TypeAtom(name="Any"),))
            default = items[1] if len(items) > 1 else None
        return FieldDecl(name=name, type_expr=type_expr, default=default, span=_meta_span(meta))

    @v_args(meta=True)
    def structure_decl(self, meta: Any, items: list[Any]) -> StructureDecl:
        name = str(items[0])
        parent: str | None = None
        modifiers: tuple[Modifier, ...] = ()
        body: list[Any] = []

        for item in items[1:]:
            if isinstance(item, tuple):
                parent = ".".join(item)
            elif isinstance(item, _ModifierList):
                modifiers = item.modifiers
            elif isinstance(item, list):
                body = item

        doc: str | None = None
        fields: list[FieldDecl] = []
        for entry in body:
            if isinstance(entry, _Docstring) and doc is None:
                doc = entry.text
            elif isinstance(entry, FieldDecl):
                fields.append(entry)

        return StructureDecl(
            name=name,
            parent=parent,
            modifiers=modifiers,
            docstring=doc,
            fields=tuple(fields),
            span=_meta_span(meta),
        )

    @v_args(meta=True)
    def param(self, meta: Any, items: list[Any]) -> Param:
        name = str(items[0])
        type_expr: TypeExpr | None = None
        default: ASTNode | None = None
        for item in items[1:]:
            if isinstance(item, TypeExpr):
                type_expr = item
            else:
                default = item
        return Param(name=name, type_expr=type_expr, default=default, span=_meta_span(meta))

    @v_args(meta=True)
    def block(self, meta: Any, items: list[Any]) -> Block:
        stmts = tuple(_flatten_seq(items))
        return Block(statements=stmts, span=_meta_span(meta))

    def logic_block(self, items: list[Block]) -> Block:
        return items[0]

    @v_args(meta=True)
    def relation_decl(self, meta: Any, items: list[Any]) -> RelationDecl:
        target_path = items[0]
        params: tuple[Param, ...] = ()
        ret: TypeExpr | None = None
        mods: tuple[Modifier, ...] = ()
        body = Block(())
        for item in items[1:]:
            if isinstance(item, list):
                params = tuple(item)
            elif isinstance(item, _ReturnType):
                ret = item.type_expr
            elif isinstance(item, _ModifierList):
                mods = item.modifiers
            elif isinstance(item, Block):
                body = item
        return RelationDecl(
            target_path=target_path,
            params=params,
            return_type=ret,
            modifiers=mods,
            body=body,
            span=_meta_span(meta),
        )

    @v_args(meta=True)
    def function_decl(self, meta: Any, items: list[Any]) -> FunctionDecl:
        name = str(items[0])
        params: tuple[Param, ...] = ()
        ret: TypeExpr | None = None
        mods: tuple[Modifier, ...] = ()
        body = Block(())
        for item in items[1:]:
            if isinstance(item, list):
                params = tuple(item)
            elif isinstance(item, _ReturnType):
                ret = item.type_expr
            elif isinstance(item, _ModifierList):
                mods = item.modifiers
            elif isinstance(item, Block):
                body = item
        return FunctionDecl(
            name=name,
            params=params,
            return_type=ret,
            modifiers=mods,
            body=body,
            span=_meta_span(meta),
        )

    def sketch_kv_eq(self, items: list[Any]) -> tuple[str, ASTNode]:
        return (str(items[0]), items[1])

    def sketch_kv_colon(self, items: list[Any]) -> tuple[str, ASTNode]:
        return (str(items[0]), items[1])

    @v_args(meta=True)
    def sketch_inline_decl(self, meta: Any, items: list[Any]) -> SketchDecl:
        # items: [SKETCH_KW, IDENT, list[(key, expr)]]
        name = str(items[1])
        fields = tuple(items[2])
        return SketchDecl(name=name, fields=fields, span=_meta_span(meta))

    @v_args(meta=True)
    def sketch_block_decl(self, meta: Any, items: list[Any]) -> SketchDecl:
        name = str(items[1])
        entries = items[2] if len(items) > 2 else []
        doc: str | None = None
        fields: list[tuple[str, ASTNode]] = []
        for entry in entries:
            if isinstance(entry, _Docstring) and doc is None:
                doc = entry.text
            elif isinstance(entry, tuple):
                fields.append(entry)
        return SketchDecl(name=name, fields=tuple(fields), docstring=doc, span=_meta_span(meta))

    # --- Statements ---

    @v_args(meta=True)
    def must_stmt(self, meta: Any, items: list[Any]) -> MustStmt:
        cond = items[0]
        else_expr = items[1] if len(items) > 1 else None
        return MustStmt(condition=cond, else_expr=else_expr, span=_meta_span(meta))

    @v_args(meta=True)
    def return_stmt(self, meta: Any, items: list[Any]) -> ReturnStmt:
        return ReturnStmt(value=items[0] if items else None, span=_meta_span(meta))

    @v_args(meta=True)
    def break_stmt(self, meta: Any, items: list[Any]) -> BreakStmt:
        return BreakStmt(value=items[0] if items else None, span=_meta_span(meta))

    @v_args(meta=True)
    def skip_stmt(self, meta: Any, _items: list[Any]) -> SkipStmt:
        return SkipStmt(span=_meta_span(meta))

    def bind_rhs(self, items: list[ASTNode]) -> _BindRHS:
        return _BindRHS(items[0])

    def assign_rhs(self, items: list[ASTNode]) -> _AssignRHS:
        return _AssignRHS(items[0])

    @v_args(meta=True)
    def expr_or_assign(self, meta: Any, items: list[Any]) -> ASTNode:
        lhs = items[0]
        if len(items) == 1:
            return lhs
        rhs = items[1]
        span = _meta_span(meta)
        if isinstance(rhs, _BindRHS):
            if not isinstance(lhs, VarRef) or lhs.version is not None:
                raise _SemanticSyntaxError(
                    reason="Invalid_Bind_Target",
                    detail="`:=` requires a bare identifier on the left-hand side.",
                    span=span,
                )
            return BindStmt(name=lhs.name, value=rhs.value, span=span)
        if isinstance(rhs, _AssignRHS):
            if not isinstance(lhs, (VarRef, AttrAccess, IndexAccess)):
                raise _SemanticSyntaxError(
                    reason="Invalid_Assignment_Target",
                    detail="`=` requires a variable, field access, or index target on the left-hand side.",
                    span=span,
                )
            return AssignStmt(target=lhs, value=rhs.value, span=span)
        return lhs

    # --- Control Flow ---

    def elif_branch(self, items: list[Any]) -> _ElseTail:
        cond = items[0]
        blk = items[1]
        if len(items) > 2 and isinstance(items[2], _ElseTail):
            tail = items[2]
            return _ElseTail(elifs=((cond, blk), *tail.elifs), else_block=tail.else_block)
        return _ElseTail(elifs=((cond, blk),), else_block=None)

    def else_branch(self, items: list[Block]) -> _ElseTail:
        return _ElseTail(elifs=(), else_block=items[0])

    @v_args(meta=True)
    def if_expr(self, meta: Any, items: list[Any]) -> IfExpr:
        branches: list[tuple[ASTNode, Block]] = [(items[0], items[1])]
        else_blk: Block | None = None
        if len(items) > 2 and isinstance(items[2], _ElseTail):
            branches.extend(items[2].elifs)
            else_blk = items[2].else_block
        return IfExpr(branches=tuple(branches), else_block=else_blk, span=_meta_span(meta))

    @v_args(meta=True)
    def pat_string(self, meta: Any, items: list[Token]) -> WhenPatternAtom:
        return WhenPatternAtom("string", _unescape_string(str(items[0])), span=_meta_span(meta))

    @v_args(meta=True)
    def pat_number(self, meta: Any, items: list[Token]) -> WhenPatternAtom:
        # Use raw source slice to preserve optional leading `-` sign
        raw = self.source[meta.start_pos : meta.end_pos].strip()
        val = _parse_number(raw) if raw else _parse_number(str(items[0]))
        return WhenPatternAtom("number", val, span=_meta_span(meta))

    @v_args(meta=True)
    def pat_range(self, meta: Any, items: list[Token]) -> WhenPatternAtom:
        raw = self.source[meta.start_pos : meta.end_pos].strip()
        if ".." in raw:
            lo_s, hi_s = raw.split("..", 1)
            val = (_parse_number(lo_s.strip()), _parse_number(hi_s.strip()))
        else:
            val = (_parse_number(str(items[0])), _parse_number(str(items[1])))
        return WhenPatternAtom("range", val, span=_meta_span(meta))

    @v_args(meta=True)
    def pat_true(self, meta: Any, _items: list[Any]) -> WhenPatternAtom:
        return WhenPatternAtom("bool", True, span=_meta_span(meta))

    @v_args(meta=True)
    def pat_false(self, meta: Any, _items: list[Any]) -> WhenPatternAtom:
        return WhenPatternAtom("bool", False, span=_meta_span(meta))

    @v_args(meta=True)
    def pat_null(self, meta: Any, _items: list[Any]) -> WhenPatternAtom:
        return WhenPatternAtom("null", None, span=_meta_span(meta))

    @v_args(meta=True)
    def pat_ident(self, meta: Any, items: list[Token]) -> WhenPatternAtom:
        return WhenPatternAtom("ident", str(items[0]), span=_meta_span(meta))

    def when_pattern(self, items: list[WhenPatternAtom]) -> tuple[WhenPatternAtom, ...]:
        return tuple(items)

    @v_args(meta=True)
    def when_case(self, meta: Any, items: list[Any]) -> WhenArm:
        return WhenArm(patterns=items[0], body=items[1], is_else=False, span=_meta_span(meta))

    @v_args(meta=True)
    def when_else(self, meta: Any, items: list[Any]) -> WhenArm:
        return WhenArm(patterns=(), body=items[0], is_else=True, span=_meta_span(meta))

    @v_args(meta=True)
    def when_expr(self, meta: Any, items: list[Any]) -> WhenExpr:
        subject = items[0]
        arms = tuple(items[1]) if len(items) > 1 else ()
        return WhenExpr(subject=subject, arms=arms, span=_meta_span(meta))

    @v_args(meta=True)
    def while_expr(self, meta: Any, items: list[Any]) -> WhileExpr:
        return WhileExpr(condition=items[0], body=items[1], span=_meta_span(meta))

    @v_args(meta=True)
    def try_expr(self, meta: Any, items: list[Any]) -> TryExpr:
        if len(items) == 3:
            return TryExpr(
                try_block=items[0],
                catch_var=str(items[1]),
                on_stall_block=items[2],
                span=_meta_span(meta),
            )
        return TryExpr(
            try_block=items[0],
            catch_var=None,
            on_stall_block=items[1],
            span=_meta_span(meta),
        )

    @v_args(meta=True)
    def tx_expr(self, meta: Any, items: list[Block]) -> TransactionExpr:
        return TransactionExpr(body=items[0], span=_meta_span(meta))

    # --- Operators & Imprecision ---

    @v_args(meta=True)
    def or_op(self, meta: Any, items: list[ASTNode]) -> BinaryOp:
        return BinaryOp("or", items[0], items[1], span=_meta_span(meta))

    @v_args(meta=True)
    def and_op(self, meta: Any, items: list[ASTNode]) -> BinaryOp:
        return BinaryOp("and", items[0], items[1], span=_meta_span(meta))

    @v_args(meta=True)
    def not_op(self, meta: Any, items: list[ASTNode]) -> UnaryOp:
        return UnaryOp("not", items[0], span=_meta_span(meta))

    @v_args(meta=True)
    def cmp_op(self, meta: Any, items: list[Any]) -> BinaryOp:
        return BinaryOp(str(items[1]), items[0], items[2], span=_meta_span(meta))

    @v_args(meta=True)
    def range_op(self, meta: Any, items: list[ASTNode]) -> RangeExpr:
        return RangeExpr(low=items[0], high=items[1], span=_meta_span(meta))

    @v_args(meta=True)
    def spread_op(self, meta: Any, items: list[ASTNode]) -> SpreadExpr:
        return SpreadExpr(center=items[0], spread=items[1], span=_meta_span(meta))

    @v_args(meta=True)
    def add_op(self, meta: Any, items: list[Any]) -> BinaryOp:
        return BinaryOp(str(items[1]), items[0], items[2], span=_meta_span(meta))

    @v_args(meta=True)
    def mul_op(self, meta: Any, items: list[Any]) -> BinaryOp:
        return BinaryOp(str(items[1]), items[0], items[2], span=_meta_span(meta))

    @v_args(meta=True)
    def neg_op(self, meta: Any, items: list[ASTNode]) -> UnaryOp:
        return UnaryOp("-", items[-1], span=_meta_span(meta))

    @v_args(meta=True)
    def approx_op(self, meta: Any, items: list[ASTNode]) -> ASTNode:
        operand = items[0]
        span = _meta_span(meta)
        # Lift `~(Key = Val, ...)` into first-class SketchLit
        if isinstance(operand, RecordLit):
            return SketchLit(fields=operand.fields, span=span)
        return ApproxExpr(value=operand, span=span)

    @v_args(meta=True)
    def ref_expr(self, meta: Any, items: list[tuple[str, ...]]) -> RefExpr:
        return RefExpr(target_path=items[0], span=_meta_span(meta))

    @v_args(meta=True)
    def ref_call(self, meta: Any, items: list[Any]) -> RefExpr:
        args = tuple(items[1]) if len(items) > 1 else ()
        return RefExpr(target_path=items[0], call_args=args, span=_meta_span(meta))

    # --- Postfix & Calls ---

    @v_args(meta=True)
    def attr_access(self, meta: Any, items: list[Any]) -> AttrAccess:
        return AttrAccess(target=items[0], attr=str(items[1]), span=_meta_span(meta))

    @v_args(meta=True)
    def call_expr(self, meta: Any, items: list[Any]) -> CallExpr:
        callee = items[0]
        args = tuple(items[1]) if len(items) > 1 else ()
        return CallExpr(callee=callee, args=args, span=_meta_span(meta))

    @v_args(meta=True)
    def index_access(self, meta: Any, items: list[ASTNode]) -> IndexAccess:
        return IndexAccess(target=items[0], index=items[1], span=_meta_span(meta))

    @v_args(meta=True)
    def trailing_block(self, meta: Any, items: list[Any]) -> TrailingBlockExpr:
        return TrailingBlockExpr(target=items[0], body=items[1], span=_meta_span(meta))

    @v_args(meta=True)
    def named_arg(self, meta: Any, items: list[Any]) -> CallArg:
        return CallArg(kind="named", name=str(items[0]), value=items[1], span=_meta_span(meta))

    @v_args(meta=True)
    def lambda_arg(self, meta: Any, items: list[Any]) -> CallArg:
        return CallArg(kind="lambda", name=str(items[0]), value=items[1], span=_meta_span(meta))

    @v_args(meta=True)
    def pos_arg(self, meta: Any, items: list[ASTNode]) -> CallArg:
        return CallArg(kind="pos", value=items[0], span=_meta_span(meta))

    # --- Atoms & Literals ---

    @v_args(meta=True)
    def number_lit(self, meta: Any, items: list[Token]) -> NumberLit:
        return NumberLit(_parse_number(str(items[0])), span=_meta_span(meta))

    @v_args(meta=True)
    def string_lit(self, meta: Any, items: list[Token]) -> StringLit:
        return StringLit(_unescape_string(str(items[0])), span=_meta_span(meta))

    @v_args(meta=True)
    def true_lit(self, meta: Any, _items: list[Any]) -> BoolLit:
        return BoolLit(True, span=_meta_span(meta))

    @v_args(meta=True)
    def false_lit(self, meta: Any, _items: list[Any]) -> BoolLit:
        return BoolLit(False, span=_meta_span(meta))

    @v_args(meta=True)
    def null_lit(self, meta: Any, _items: list[Any]) -> NullLit:
        return NullLit(span=_meta_span(meta))

    @v_args(meta=True)
    def var_ref(self, meta: Any, items: list[Any]) -> VarRef:
        name = str(items[0])
        ver = str(items[1]) if len(items) > 1 else None
        return VarRef(name=name, version=ver, span=_meta_span(meta))

    @v_args(meta=True)
    def sketch_ref(self, meta: Any, _items: list[Any]) -> VarRef:
        return VarRef(name="Sketch", span=_meta_span(meta))

    @v_args(meta=True)
    def empty_list(self, meta: Any, _items: list[Any]) -> ListLit:
        return ListLit(items=(), span=_meta_span(meta))

    @v_args(meta=True)
    def list_lit(self, meta: Any, items: list[Any]) -> ListLit:
        return ListLit(items=tuple(items[0]), span=_meta_span(meta))

    @v_args(meta=True)
    def empty_record(self, meta: Any, _items: list[Any]) -> RecordLit:
        return RecordLit(fields=(), span=_meta_span(meta))

    def record_field(self, items: list[Any]) -> tuple[str, ASTNode]:
        return (str(items[0]), items[1])

    @v_args(meta=True)
    def record_lit(self, meta: Any, items: list[Any]) -> RecordLit:
        return RecordLit(fields=tuple(items[0]), span=_meta_span(meta))

    def paren_expr(self, items: list[ASTNode]) -> ASTNode:
        return items[0]


# ----------------------------------------------------------------------
# Deterministic Precise English (CNL) & Loose Sketch Pre-Compilers
# ----------------------------------------------------------------------


_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
_PATH = r"[A-Za-z_][A-Za-z0-9_.]*"
_NUM = r"-?\d+(?:\.\d+)?"
_KNOWN_LITERAL_TOKENS = frozenset({"True", "False", "Null"})


def _normalize_loose_value(raw: str) -> str:
    """Turn a loose RHS token (e.g. `flat`, `~5`, `3..7`, `4`) into valid v6.1."""
    val = raw.strip()
    if not val:
        return "Null"
    if (
        val in _KNOWN_LITERAL_TOKENS
        or val.startswith(('"', "[", "(", "~", "->"))
        or re.fullmatch(r"-?\d+(?:\.\d+)?(?:\.\.-?\d+(?:\.\d+)?)?", val)
    ):
        return val
    # Quote bare lowercase/text words like `flat` -> `"flat"`
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_\s-]*", val) and not val[0].isupper():
        return json.dumps(val)
    return val


def try_compile_loose_sketch(text: str) -> str | None:
    """Deterministically lift casual shorthand into valid v6.1 `Sketch` syntax.

    Handles the exact Tick 20 friction forms in Guided/Open modes:
      - `Structure Table : legs=4, top=flat` -> `Sketch Table : legs = 4, top = "flat"`
      - `Structure Table : legs:4, top:flat` -> `Sketch Table : legs = 4, top = "flat"`
      - `Structure Table : legs, top`        -> `Sketch Table : legs = Null, top = Null`
      - `Table : legs=4, top=flat`           -> `Sketch Table : legs = 4, top = "flat"`
    """
    stripped = text.strip().rstrip(".")
    if not stripped or "\n" in stripped or "{" in stripped:
        return None

    m = re.match(rf"^(?:Structure|Sketch)\s+({_IDENT})\s*:\s*(.+)$", stripped)
    if not m:
        # Also allow bare `Table : legs=4, top=flat` only when at least one `=` or `:` pair is present
        m = re.match(rf"^({_IDENT})\s*:\s*(.+[=:].+)$", stripped)
        if not m:
            return None

    name, rhs = m.group(1), m.group(2).strip()
    # Ignore valid v6 Structure header modifiers like `Structure Foo : Extensible`
    if stripped.startswith("Structure") and re.fullmatch(
        r"(?:Extensible|Read_Only|Abstract|Strict|Guided|Open)(?:\s*,\s*(?:Extensible|Read_Only|Abstract|Strict|Guided|Open))*",
        rhs,
    ):
        return None

    parts = [p.strip() for p in rhs.split(",") if p.strip()]
    if not parts:
        return None

    compiled_pairs: list[str] = []
    for part in parts:
        kv = re.match(rf"^({_IDENT})\s*(?:=|:)\s*(.+)$", part)
        if kv:
            k = kv.group(1)
            v = _normalize_loose_value(kv.group(2))
            compiled_pairs.append(f"{k} = {v}")
        elif re.fullmatch(_IDENT, part):
            compiled_pairs.append(f"{part} = Null")
        else:
            # Handle casual `<Number> <word>` like `4 legs` -> `legs = 4`
            num_word = re.match(rf"^({_NUM})\s+({_IDENT})$", part)
            if num_word:
                compiled_pairs.append(f"{num_word.group(2)} = {num_word.group(1)}")
            else:
                return None

    if not compiled_pairs:
        return None
    return f"Sketch {name} : " + ", ".join(compiled_pairs)


def try_compile_cnl(text: str) -> str | None:
    """Compile deterministic Precise English into v6.1."""
    s = text.strip()
    if not s or "\n" in s:
        return None
    body = s[:-1].strip() if s.endswith((".", "?")) else s

    # Legacy controlled English. Each result is parsed again in strict mode.
    if re.fullmatch(r"(?:Inspect|Show)\s+Workspace\s+Stalls", body, re.IGNORECASE):
        return "Workspace.Stalls()"
    m = re.fullmatch(rf"Set\s+({_IDENT})\s+of\s+({_PATH})\s+to\s+(.+)", body, re.IGNORECASE)
    if m:
        return f"{m[2]}.{m[1]} = {m[3]}"
    m = re.fullmatch(rf"Set\s+({_PATH})'s\s+({_IDENT})\s+to\s+(.+)", body, re.IGNORECASE)
    if m:
        return f"{m[1]}.{m[2]} = {m[3]}"
    m = re.fullmatch(r"Require\s+that\s+(.+?)(?:,?\s+otherwise\s+(.+))?", body, re.IGNORECASE)
    if m:
        return f"Must {m[1]}" + (f" Else {m[2]}" if m[2] else "")
    m = re.fullmatch(rf"(?:Save\s+)?Snapshot\s+(?:of\s+)?({_PATH})(?:\s+as\s+({_IDENT}))?", body, re.IGNORECASE)
    if m:
        return (f"{m[2]} := " if m[2] else "") + f"{m[1]}.Snapshot()"
    m = re.fullmatch(rf"(Don|Doff|Accept|Reject)\s+({_PATH})", body, re.IGNORECASE)
    if m:
        return f"{m[2]}.{m[1].capitalize()}()"

    # --- Core & CLI Shortcuts ---
    m = re.match(rf"^(?:Save|Bind)\s+({_IDENT})\s*=\s*(.+)$", body, re.IGNORECASE)
    if m:
        return f"{m.group(1)} := {m.group(2).strip()}"

    m = re.match(rf"^Set\s+({_PATH})\s+to\s+(.+)$", body, re.IGNORECASE)
    if m:
        return f"{m.group(1)} = {m.group(2).strip()}"

    m = re.match(rf"^What\s+is\s+({_PATH})$", body, re.IGNORECASE)
    if m:
        return m.group(1)

    m = re.match(rf"^Increase\s+({_PATH})\s+by\s+(.+)$", body, re.IGNORECASE)
    if m:
        return f"{m.group(1)} = {m.group(1)} + {m.group(2).strip()}"

    m = re.match(rf"^Decrease\s+({_PATH})\s+by\s+(.+)$", body, re.IGNORECASE)
    if m:
        return f"{m.group(1)} = {m.group(1)} - {m.group(2).strip()}"

    m = re.match(rf"^(?:Inspect|Show)\s+({_PATH})$", body, re.IGNORECASE)
    if m:
        return f"{m.group(1)}.Inspect()"

    m = re.match(
        rf'^Snapshot\s+({_PATH})\s+as\s+({_IDENT})(?:\s+labeled\s+"([^"]*)")?$',
        body,
        re.IGNORECASE,
    )
    if m:
        label = m.group(3)
        if label is not None:
            return f"{m.group(2)} := {m.group(1)}.Snapshot(Label = {json.dumps(label)})"
        return f"{m.group(2)} := {m.group(1)}.Snapshot()"

    m = re.match(rf"^Restore\s+({_PATH})\s+from\s+({_PATH})$", body, re.IGNORECASE)
    if m:
        return f"{m.group(1)}.Restore({m.group(2)})"

    m = re.match(rf"^Compare\s+({_PATH})\s+against\s+({_PATH})$", body, re.IGNORECASE)
    if m:
        return f"{m.group(1)}.Diff({m.group(2)})"

    m = re.match(
        rf"^Create\s+({_IDENT})\s+as\s+a\s+new\s+({_PATH})(?:\s+with\s+(.+))?$",
        body,
        re.IGNORECASE,
    )
    if m:
        var, struct_name, fields_raw = m.group(1), m.group(2), m.group(3)
        if not fields_raw:
            return f"{var} := {struct_name}.New()"
        args: list[str] = []
        for chunk in fields_raw.split(","):
            c = chunk.strip()
            kv = re.match(rf"^({_IDENT})\s*(?:=|\s+)\s*(.+)$", c)
            if not kv:
                return None
            args.append(f"{kv.group(1)} = {kv.group(2).strip()}")
        return f"{var} := {struct_name}.New({', '.join(args)})"

    return None


# ----------------------------------------------------------------------
# Public Parser Engine
# ----------------------------------------------------------------------


def extract_file_kind(source: str) -> str:
    match = HEADER_KIND_RE.search(source[:512])
    return match.group(1).lower() if match else "module"


def extract_markdown_uypo_blocks(markdown_text: str) -> str:
    """Legacy helper for migrating fenced ```uypocode blocks from .md specs."""
    blocks = MD_UYPO_BLOCK_RE.findall(markdown_text)
    return "\n\n".join(b.strip() for b in blocks if b.strip())


class UypoParser:
    """Lark LALR(1) Uypocode v6.1 parser with optional Guided/Open ingress."""

    def __init__(self, grammar_path: str | Path | None = None) -> None:
        self.grammar_path = Path(grammar_path) if grammar_path else DEFAULT_GRAMMAR_PATH
        if not self.grammar_path.is_file():
            raise FileNotFoundError(f"Uypocode grammar not found: {self.grammar_path}")
        self._lark = Lark(
            self.grammar_path.read_text(encoding="utf-8"),
            parser="lalr",
            lexer="basic",
            postlex=UypoPostLex(),
            propagate_positions=True,
            maybe_placeholders=False,
        )

    def parse_strict(
        self,
        source: str,
        *,
        source_name: str = "<input>",
        surface: str = "Canonical",
    ) -> ParseResult:
        """Strictly parse canonical Uypocode v6.1 source into a frozen Program AST."""
        file_kind = extract_file_kind(source)
        try:
            tree = self._lark.parse(source)
            transformer = UypoTransformer(
                source=source, source_name=source_name, file_kind=file_kind
            )
            try:
                program = transformer.transform(tree)
            except VisitError as wrapped:
                if isinstance(wrapped.orig_exc, _SemanticSyntaxError):
                    raise wrapped.orig_exc from wrapped
                raise
            return ParseResult(
                ok=True,
                program=program,
                surface=surface,
                compiled_source=source,
            )
        except _SemanticSyntaxError as exc:
            return ParseResult(
                ok=False,
                stall=ParseStall(
                    reason=exc.reason,
                    detail=exc.detail,
                    span=exc.span,
                ),
                surface=surface,
                compiled_source=source,
            )
        except UnexpectedInput as exc:
            line = int(getattr(exc, "line", 1))
            col = int(getattr(exc, "column", 1))
            expected = tuple(sorted(getattr(exc, "expected", ()) or ()))
            try:
                snippet = exc.get_context(source, span=40).rstrip()
            except Exception:
                snippet = ""
            detail = str(exc).splitlines()[0] if str(exc) else "Unexpected syntax token."
            return ParseResult(
                ok=False,
                stall=ParseStall(
                    reason="Syntax_Error",
                    detail=detail,
                    snippet=snippet,
                    span=SourceSpan(line=line, col=col, end_line=line, end_col=col),
                    expected=expected,
                ),
                surface=surface,
                compiled_source=source,
            )

    def parse(
        self,
        source: str,
        *,
        mode: str = "Guided",
        source_name: str = "<input>",
    ) -> ParseResult:
        """Parse input according to active Mode (`Strict`, `Guided`, or `Open`).

        - `Strict`: canonical v6.1 `.uypo` only.
        - `Guided` / `Open`: tries Canonical -> Precise English CNL -> Loose Sketch.
        """
        strict_res = self.parse_strict(source, source_name=source_name, surface="Canonical")
        if strict_res.ok or mode == "Strict":
            return strict_res

        # Tier 2: Deterministic Precise English (CNL)
        cnl_code = try_compile_cnl(source)
        if cnl_code is not None:
            cnl_res = self.parse_strict(
                cnl_code, source_name=source_name, surface="Precise_English"
            )
            if cnl_res.ok:
                return cnl_res

        # Tier 3: Deterministic Loose Sketch shorthand (imprecision ingress)
        sketch_code = try_compile_loose_sketch(source)
        if sketch_code is not None:
            sketch_res = self.parse_strict(
                sketch_code, source_name=source_name, surface="Loose_Sketch"
            )
            if sketch_res.ok:
                return sketch_res

        return strict_res

    def parse_file(self, path: str | Path, *, mode: str = "Strict") -> ParseResult:
        """Read and parse a native `.uypo` file (or extract blocks from legacy `.md`)."""
        file_path = Path(path)
        raw = file_path.read_text(encoding="utf-8")
        if file_path.suffix.lower() == ".md":
            raw = extract_markdown_uypo_blocks(raw)
        return self.parse(raw, mode=mode, source_name=str(file_path))

    def classify_route(self, text: str, *, mode: str = "Guided") -> RouteDecision:
        """Decide whether an input runs deterministically (0 LLM tokens) or needs `read_intent`."""
        res = self.parse(text, mode=mode)
        if res.ok:
            return RouteDecision(
                route="deterministic_local",
                surface=res.surface,
                confidence=1.0,
                parse_result=res,
                reason=f"Parsed deterministically as {res.surface}.",
            )
        if mode == "Strict":
            return RouteDecision(
                route="deterministic_local",
                surface="Canonical",
                confidence=0.0,
                parse_result=res,
                reason="Strict mode parse stall; semantic fallback disabled.",
            )
        return RouteDecision(
            route="llm_semantic",
            surface="Natural_Prose",
            confidence=0.0,
            parse_result=res,
            reason="Input requires semantic intent reading via read_intent prompt.",
        )


# ----------------------------------------------------------------------
# Standalone Self-Test & CLI
# ----------------------------------------------------------------------


def _run_selftest() -> int:
    parser = UypoParser()
    samples: list[tuple[str, str, str, bool]] = [
        (
            "canonical_dict",
            "Strict",
            """// @uypo-kind: dictionary
Import Emotions@"1.0.0"

Dictionary Mini_Lab {
    "Test dictionary"
    Version = "1.0.0"
    Mode    = Guided
    Boundary {
        Models = "Mini test"
        Does_Not_Grant = ["Exterior_Exit_Erasure"]
    }
    Structure Room : Guided {
        Room_ID : Text
        Heat    : Number = 1
    }
    Relation Room.Warm(Delta: Number) -> Room : Write {
        If Delta > 0 {
            Self.Heat = Self.Heat + Delta
        }
        Else {
            Self.Heat = Self.Heat
        }
        Self
    }
}
""",
            True,
        ),
        (
            "v61_imprecision",
            "Strict",
            """// @uypo-kind: sketch
Sketch Table : Legs = 4, Top = "flat", Height = ~30
Draft_Desk := ~(Width = 24..36, Tone = Band("Dim", Low = 0.1, High = 0.35), Weight = 12 +- 1.5)
""",
            True,
        ),
        (
            "when_with_else_arm",
            "Strict",
            """When Score {
    -5..-1 => "cold"
    0 | 1  => "warm"
    Else   => "hot"
}
""",
            True,
        ),
        (
            "tick20_loose_shorthand",
            "Guided",
            "Structure Table : legs=4, top=flat",
            True,
        ),
        (
            "cnl_increase",
            "Guided",
            "Increase Tank.Level by 3.",
            True,
        ),
        (
            "natural_prose_routes_llm",
            "Guided",
            "I run my hand along the unprimed linen wall near the reading table.",
            False,
        ),
    ]

    failures = 0
    for name, mode, code, expect_ok in samples:
        res = parser.parse(code, mode=mode, source_name=name)
        ok = res.ok == expect_ok
        status = "PASS" if ok else "FAIL"
        if not ok:
            failures += 1
        detail = (
            f"surface={res.surface}, stmts={len(res.program.statements)}"
            if res.ok and res.program
            else f"stall={res.stall.reason if res.stall else 'none'}"
        )
        print(f"[{status}] {name:<26} mode={mode:<6} {detail}")
        if not ok and res.stall:
            print(f"       detail -> {res.stall.detail}")
            if res.stall.snippet:
                print(f"       snippet -> {res.stall.snippet}")

    print(f"\nParser selftest: {len(samples) - failures}/{len(samples)} passed.")
    return 0 if failures == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Uypocessor native .uypo v6.1 parser CLI.")
    ap.add_argument("file", nargs="?", help="Path to a .uypo (or .md) file to parse.")
    ap.add_argument("--mode", default="Strict", choices=("Strict", "Guided", "Open"))
    ap.add_argument("--ast", action="store_true", help="Print AST as JSON.")
    ap.add_argument("--route", action="store_true", help="Print routing classification.")
    ap.add_argument("--selftest", action="store_true", help="Run built-in grammar & ingress tests.")
    args = ap.parse_args()

    if args.selftest:
        return _run_selftest()

    if not args.file:
        ap.print_help()
        return 2

    parser = UypoParser()
    path = Path(args.file)
    if args.route:
        decision = parser.classify_route(path.read_text(encoding="utf-8"), mode=args.mode)
        print(
            json.dumps(
                {
                    "route": decision.route,
                    "surface": decision.surface,
                    "confidence": decision.confidence,
                    "reason": decision.reason,
                },
                indent=2,
            )
        )
        return 0

    res = parser.parse_file(path, mode=args.mode)
    if not res.ok:
        print(json.dumps(res.stall.to_uypo_dict() if res.stall else {}, indent=2))
        return 1

    if args.ast and res.program:
        print(json.dumps(ast_to_dict(res.program), indent=2))
    else:
        count = len(res.program.statements) if res.program else 0
        print(f"OK ({res.surface}): {count} top-level statement(s) parsed from {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())