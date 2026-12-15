"""Native .uypo LALR(1) parser, post-lexer, Sketch/CNL ingress, and AST model."""

from __future__ import annotations

import dataclasses
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

from lark import Discard, Lark, Token, Transformer, UnexpectedInput, v_args
from lark.exceptions import VisitError
from lark.lark import PostLex

DEFAULT_GRAMMAR_PATH = Path(__file__).resolve().parent / "grammar.lark"

HEADER_KIND_RE = re.compile(
    r"^\s*//\s*@uypo-kind\s*:\s*([A-Za-z0-9_-]+)",
    re.MULTILINE,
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


@dataclass(frozen=True)
class Program(ASTNode):
    statements: tuple[ASTNode, ...]
    file_kind: str = "module"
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
    name: str
    fields: tuple[tuple[str, ASTNode], ...]
    docstring: str | None = None


@dataclass(frozen=True)
class BindStmt(ASTNode):
    name: str
    value: ASTNode


@dataclass(frozen=True)
class AssignStmt(ASTNode):
    target: ASTNode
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


@dataclass(frozen=True)
class IfExpr(ASTNode):
    branches: tuple[tuple[ASTNode, Block], ...]
    else_block: Block | None = None


@dataclass(frozen=True)
class WhenPatternAtom(ASTNode):
    kind: str
    value: Any


@dataclass(frozen=True)
class WhenArm(ASTNode):
    patterns: tuple[WhenPatternAtom, ...]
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


@dataclass(frozen=True)
class UnaryOp(ASTNode):
    op: str
    operand: ASTNode


@dataclass(frozen=True)
class BinaryOp(ASTNode):
    op: str
    left: ASTNode
    right: ASTNode


@dataclass(frozen=True)
class ApproxExpr(ASTNode):
    value: ASTNode


@dataclass(frozen=True)
class RangeExpr(ASTNode):
    low: ASTNode
    high: ASTNode


@dataclass(frozen=True)
class SpreadExpr(ASTNode):
    center: ASTNode
    spread: ASTNode


@dataclass(frozen=True)
class SketchLit(ASTNode):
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
    kind: str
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


@dataclass(frozen=True)
class ParseStall:
    """First-class Uypocode Stall envelope for parse/syntax failures."""

    reason: str
    detail: str
    snippet: str = ""
    span: SourceSpan = field(default_factory=SourceSpan)
    expected: tuple[str, ...] = ()
    resume_hint: str = (
        "Check Uypocode syntax (braces, := vs =, or use Sketch Name : Key = Val)."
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
    surface: str = "Canonical"
    compiled_source: str = ""


@dataclass(frozen=True)
class RouteDecision:
    route: str
    surface: str
    confidence: float
    parse_result: ParseResult | None = None
    reason: str = ""


def ast_to_dict(node: Any) -> Any:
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

_CONTINUATION_PREV_VALUES: frozenset[str] = frozenset(
    {
        ",", ".", "(", "[", "+", "-", "*", "/", "%",
        "==", "!=", "<=", ">=", "<", ">", "and", "or", "not",
        "..", "+-", ":=", "=", "=>", "->", "|",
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

            j = i
            while j < n and tokens[j].type == "NEWLINE":
                j += 1

            if last_emitted is None or j >= n:
                i = j
                continue

            next_tok = tokens[j]
            next_next_tok = tokens[j + 1] if (j + 1) < n else None

            if delim_stack and delim_stack[-1] in ("(", "["):
                i = j
                continue
            if next_tok.value == ".":
                i = j
                continue
            if next_tok.value == "Else" and (
                next_next_tok is None or next_next_tok.value != "=>"
            ):
                i = j
                continue
            if next_tok.value == "On_Stall":
                i = j
                continue
            if last_emitted.value in _CONTINUATION_PREV_VALUES:
                i = j
                continue
            if last_emitted.value in ("{", ";") or next_tok.value == "}":
                i = j
                continue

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
    return float(raw) if "." in raw else int(raw)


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
    """Transforms Lark parse trees into frozen Uypocode AST nodes."""

    def NEWLINE(self, _tok: Token) -> Any:
        return Discard

    def SEMI(self, _tok: Token) -> Any:
        return Discard

    def __init__(self, source: str, source_name: str = "<input>", file_kind: str = "module") -> None:
        super().__init__()
        self.source = source
        self.source_name = source_name
        self.file_kind = file_kind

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

    @v_args(meta=True)
    def start(self, meta: Any, items: list[Any]) -> Program:
        return Program(
            statements=tuple(_flatten_seq(items)),
            file_kind=self.file_kind,
            source_name=self.source_name,
            span=_meta_span(meta),
        )

    def import_subpath(self, items: list[Any]) -> _ImportRest:
        head = str(items[0])
        if len(items) > 1 and isinstance(items[1], _ImportRest):
            rest = items[1]
            return _ImportRest(subpath=(head, *rest.subpath), version=rest.version, selective=rest.selective)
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

    def boundary_attr(self, items: list[Any]) -> tuple[str, ASTNode]:
        return (str(items[0]), items[1])

    @v_args(meta=True)
    def boundary_block(self, meta: Any, items: list[Any]) -> BoundaryBlock:
        return BoundaryBlock(attrs=tuple(items[0]) if items else (), span=_meta_span(meta))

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

    def type_name(self, items: list[Any]) -> str:
        first = items[0]
        return ".".join(first) if isinstance(first, tuple) else str(first)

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
        return Block(statements=tuple(_flatten_seq(items)), span=_meta_span(meta))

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
        return SketchDecl(name=str(items[1]), fields=tuple(items[2]), span=_meta_span(meta))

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

    @v_args(meta=True)
    def must_stmt(self, meta: Any, items: list[Any]) -> MustStmt:
        return MustStmt(condition=items[0], else_expr=items[1] if len(items) > 1 else None, span=_meta_span(meta))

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

    def elif_branch(self, items: list[Any]) -> _ElseTail:
        cond, blk = items[0], items[1]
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

    def signed_number(self, items: list[Token]) -> int | float:
        if len(items) == 2:
            return -_parse_number(str(items[1]))
        return _parse_number(str(items[0]))

    @v_args(meta=True)
    def pat_number(self, meta: Any, items: list[Any]) -> WhenPatternAtom:
        return WhenPatternAtom("number", items[0], span=_meta_span(meta))

    @v_args(meta=True)
    def pat_range(self, meta: Any, items: list[Any]) -> WhenPatternAtom:
        return WhenPatternAtom("range", (items[0], items[1]), span=_meta_span(meta))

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
        return WhenExpr(subject=items[0], arms=tuple(items[1]) if len(items) > 1 else (), span=_meta_span(meta))

    @v_args(meta=True)
    def while_expr(self, meta: Any, items: list[Any]) -> WhileExpr:
        return WhileExpr(condition=items[0], body=items[1], span=_meta_span(meta))

    @v_args(meta=True)
    def try_expr(self, meta: Any, items: list[Any]) -> TryExpr:
        if len(items) == 3:
            return TryExpr(try_block=items[0], catch_var=str(items[1]), on_stall_block=items[2], span=_meta_span(meta))
        return TryExpr(try_block=items[0], catch_var=None, on_stall_block=items[1], span=_meta_span(meta))

    @v_args(meta=True)
    def tx_expr(self, meta: Any, items: list[Block]) -> TransactionExpr:
        return TransactionExpr(body=items[0], span=_meta_span(meta))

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

    @v_args(meta=True)
    def attr_access(self, meta: Any, items: list[Any]) -> AttrAccess:
        return AttrAccess(target=items[0], attr=str(items[1]), span=_meta_span(meta))

    @v_args(meta=True)
    def call_expr(self, meta: Any, items: list[Any]) -> CallExpr:
        args = tuple(items[1]) if len(items) > 1 else ()
        return CallExpr(callee=items[0], args=args, span=_meta_span(meta))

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
        return VarRef(name=str(items[0]), version=str(items[1]) if len(items) > 1 else None, span=_meta_span(meta))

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
# Deterministic Loose Sketch & Minimal Controlled-English Ingress
# ----------------------------------------------------------------------

_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
_PATH = r"[A-Za-z_][A-Za-z0-9_.]*"
_NUM = r"-?\d+(?:\.\d+)?"
_KNOWN_LITERAL_TOKENS = frozenset({"True", "False", "Null"})


def _normalize_loose_value(raw: str) -> str:
    val = raw.strip()
    if not val:
        return "Null"
    if (
        val in _KNOWN_LITERAL_TOKENS
        or val.startswith(('"', "[", "(", "~", "->"))
        or re.fullmatch(r"-?\d+(?:\.\d+)?(?:\.\.-?\d+(?:\.\d+)?)?", val)
    ):
        return val
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_\s-]*", val) and not val[0].isupper():
        return json.dumps(val)
    return val


def try_compile_loose_sketch(text: str) -> str | None:
    """Lift casual sketch shorthand into valid `Sketch` syntax."""
    stripped = text.strip().rstrip(".")
    if not stripped or "\n" in stripped or "{" in stripped:
        return None
    m = re.match(rf"^(?:Structure|Sketch)\s+({_IDENT})\s*:\s*(.+)$", stripped)
    if not m:
        m = re.match(rf"^({_IDENT})\s*:\s*(.+[=:].+)$", stripped)
        if not m:
            return None
    name, rhs = m.group(1), m.group(2).strip()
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
            compiled_pairs.append(f"{kv.group(1)} = {_normalize_loose_value(kv.group(2))}")
        elif re.fullmatch(_IDENT, part):
            compiled_pairs.append(f"{part} = Null")
        else:
            num_word = re.match(rf"^({_NUM})\s+({_IDENT})$", part)
            if num_word:
                compiled_pairs.append(f"{num_word.group(2)} = {num_word.group(1)}")
            else:
                return None
    return f"Sketch {name} : " + ", ".join(compiled_pairs) if compiled_pairs else None


def try_compile_cnl(text: str) -> str | None:
    """Compile a small set of unambiguous controlled-English commands."""
    s = text.strip()
    if not s or "\n" in s:
        return None
    body = s[:-1].strip() if s.endswith((".", "?")) else s

    if re.fullmatch(r"(?:Inspect|Show)\s+Workspace\s+Stalls", body, re.IGNORECASE):
        return "Workspace.Stalls()"
    m = re.match(rf"^What\s+is\s+({_PATH})$", body, re.IGNORECASE)
    if m:
        return m.group(1)
    m = re.match(rf"^(?:Inspect|Show)\s+({_PATH})$", body, re.IGNORECASE)
    if m:
        return f"{m.group(1)}.Inspect()"
    m = re.match(rf"^Set\s+({_PATH})\s+to\s+(.+)$", body, re.IGNORECASE)
    if m:
        return f"{m.group(1)} = {m.group(2).strip()}"
    m = re.match(rf"^Increase\s+({_PATH})\s+by\s+(.+)$", body, re.IGNORECASE)
    if m:
        return f"{m.group(1)} = {m.group(1)} + {m.group(2).strip()}"
    m = re.match(rf"^Decrease\s+({_PATH})\s+by\s+(.+)$", body, re.IGNORECASE)
    if m:
        return f"{m.group(1)} = {m.group(1)} - {m.group(2).strip()}"
    return None


def extract_file_kind(source: str) -> str:
    match = HEADER_KIND_RE.search(source[:512])
    return match.group(1).lower() if match else "module"


class UypoParser:
    """Lark LALR(1) Uypocode parser with optional Guided/Open sketch ingress."""

    def __init__(
        self,
        grammar_path: str | Path | None = None,
        *,
        cnl_preprocessors: Sequence[Callable[[str], str | None]] = (),
    ) -> None:
        self.grammar_path = Path(grammar_path) if grammar_path else DEFAULT_GRAMMAR_PATH
        if not self.grammar_path.is_file():
            raise FileNotFoundError(f"Uypocode grammar not found: {self.grammar_path}")
        self.cnl_preprocessors: tuple[Callable[[str], str | None], ...] = tuple(cnl_preprocessors)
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
        file_kind = extract_file_kind(source)
        try:
            tree = self._lark.parse(source)
            transformer = UypoTransformer(source=source, source_name=source_name, file_kind=file_kind)
            try:
                program = transformer.transform(tree)
            except VisitError as wrapped:
                if isinstance(wrapped.orig_exc, _SemanticSyntaxError):
                    raise wrapped.orig_exc from wrapped
                raise
            return ParseResult(ok=True, program=program, surface=surface, compiled_source=source)
        except _SemanticSyntaxError as exc:
            return ParseResult(
                ok=False,
                stall=ParseStall(reason=exc.reason, detail=exc.detail, span=exc.span),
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
        mode: str = "Open",
        source_name: str = "<input>",
    ) -> ParseResult:
        strict_res = self.parse_strict(source, source_name=source_name, surface="Canonical")
        if strict_res.ok or mode == "Strict":
            return strict_res

        cnl_code: str | None = None
        for pre in self.cnl_preprocessors:
            cnl_code = pre(source)
            if cnl_code is not None:
                break
        if cnl_code is None:
            cnl_code = try_compile_cnl(source)
        if cnl_code is not None:
            cnl_res = self.parse_strict(cnl_code, source_name=source_name, surface="Precise_English")
            if cnl_res.ok:
                return cnl_res

        sketch_code = try_compile_loose_sketch(source)
        if sketch_code is not None:
            sketch_res = self.parse_strict(sketch_code, source_name=source_name, surface="Loose_Sketch")
            if sketch_res.ok:
                return sketch_res

        return strict_res

    def parse_file(self, path: str | Path, *, mode: str = "Strict") -> ParseResult:
        file_path = Path(path)
        raw = file_path.read_text(encoding="utf-8-sig")
        return self.parse(raw, mode=mode, source_name=str(file_path))

    def classify_route(self, text: str, *, mode: str = "Open") -> RouteDecision:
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
                reason="Strict mode parse stall.",
            )
        return RouteDecision(
            route="llm_semantic",
            surface="Natural_Prose",
            confidence=0.0,
            parse_result=res,
            reason="Input is natural language; hand off to LLM agent.",
        )
