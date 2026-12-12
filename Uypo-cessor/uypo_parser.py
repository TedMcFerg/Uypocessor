#!/usr/bin/env python3
"""
uypo_parser.py — Standalone Lark-based Parser & LLM Accelerator for Uypocode v6.

Zero runtime dependencies beyond `lark` (`pip install lark`).

Core capabilities:
  1. Strict, conflict-free LALR(1) Lark parser for Canonical Uypocode v6
     (with a bracket-aware PostLex filter for newline/pipeline/block folding).
  2. Starter fail-closed Precise English (CNL) fast-path compiler for common
     deterministic commands (compiled into Canonical v6 and re-parsed by Lark).
  3. Frozen, span-annotated, JSON-serializable Python AST dataclasses.
  4. AST-driven LLM acceleration helpers for local FastAPI + Ollama setups:
       - `classify_route()`  : bypasses the LLM on deterministic turns.
       - `project_for_llm()` : distills parsed ASTs into compact, budget-capped
                               schema + contract + Boundary slices.
       - `render_canonical()`: deterministic AST -> Canonical v6 pretty-printer.
  5. Optional `SemanticProvider` protocol (plus stdlib `OllamaSemanticProvider`)
     for Guided-mode fail-closed repair with mandatory Lark loopback re-parsing.

Usage:
  python uypo_parser.py --selftest
  python uypo_parser.py path/to/file.uypo --ast
  python uypo_parser.py path/to/file.uypo --project --max-chars 2400
  python uypo_parser.py --dump-grammar > uypocode_v6.lark
"""

from __future__ import annotations

import argparse
import dataclasses
from dataclasses import dataclass, field
from enum import Enum
import json
import re
import sys
from typing import Any, Iterator, Protocol, Sequence
import urllib.error
import urllib.request

try:
    from lark import Lark, Token, Transformer, UnexpectedInput, v_args
    from lark.lark import PostLex
except ImportError as exc:  # pragma: no cover - handled cleanly if lark is missing
    Lark = None  # type: ignore[assignment]
    Token = Any  # type: ignore[assignment,misc]
    Transformer = object  # type: ignore[assignment,misc]
    UnexpectedInput = Exception  # type: ignore[assignment,misc]
    PostLex = object  # type: ignore[assignment,misc]

    def v_args(*_a: Any, **_kw: Any):  # type: ignore[misc]
        def _deco(fn: Any) -> Any:
            return fn
        return _deco

    _LARK_IMPORT_ERROR: ImportError | None = exc
else:
    _LARK_IMPORT_ERROR = None


# =============================================================================
# 1. EMBEDDED LARK GRAMMAR (Verified LALR(1) — 0 S/R, 0 R/R conflicts)
# =============================================================================

UYPOCODE_V6_GRAMMAR = r"""
%declare SEP

start: item_list?

item_list: item (SEP item)*

?item: import_decl
     | dict_decl
     | struct_decl
     | relation_decl
     | function_decl
     | stmt

// ---------------------------------------------------------------------------
// Imports (factored cleanly on DOT to remain strictly LALR(1))
// ---------------------------------------------------------------------------
import_decl: KW_IMPORT IDENT import_rest

import_rest:                                                  -> import_end
           | DOT IDENT import_rest                            -> import_dot_ident
           | DOT LBRACE ident_csv opt_comma RBRACE            -> import_selective
           | AT STRING import_ver_tail                        -> import_version
           | KW_AS IDENT                                      -> import_alias

import_ver_tail:                                              -> import_end
               | DOT LBRACE ident_csv opt_comma RBRACE        -> import_selective
               | KW_AS IDENT                                  -> import_alias

dotted_ident: IDENT (DOT IDENT)*
ident_csv: IDENT (COMMA IDENT)*
opt_comma: COMMA?

// ---------------------------------------------------------------------------
// Dictionary & Epistemic Boundary
// ---------------------------------------------------------------------------
dict_decl: KW_DICTIONARY IDENT LBRACE dict_items RBRACE
dict_items: (dict_item | SEP)*

dict_item: STRING                                             -> dict_doc
         | IDENT EQ expr                                      -> dict_prop
         | boundary_decl                                      -> dict_boundary
         | struct_decl                                        -> dict_nested_decl
         | relation_decl                                      -> dict_nested_decl
         | function_decl                                      -> dict_nested_decl

boundary_decl: KW_BOUNDARY LBRACE boundary_items RBRACE
boundary_items: (boundary_item | SEP)*
boundary_item: IDENT EQ expr

// ---------------------------------------------------------------------------
// Structure & Fields
// ---------------------------------------------------------------------------
struct_decl: KW_STRUCTURE IDENT opt_extends opt_modifiers LBRACE struct_items RBRACE
opt_extends: (KW_EXTENDS dotted_ident)?
opt_modifiers: (COLON modifier_list)?

modifier_list: modifier (COMMA modifier)*
modifier: IDENT                                               -> mod_flag
        | IDENT LPAR opt_arg_list RPAR                        -> mod_call

struct_items: struct_item_seq?
struct_item_seq: struct_item (SEP struct_item)*

struct_item: STRING                                           -> struct_doc
           | field_decl                                       -> struct_field

field_name: IDENT | KW_BOUNDARY

field_decl: field_name COLON type_expr EQ expr                -> field_typed_default
          | field_name COLON type_expr                        -> field_typed
          | field_name EQ expr                                -> field_default
          | field_name                                        -> field_bare

// ---------------------------------------------------------------------------
// Type Expressions (Simple, Qualified, Generic, Nullable)
// ---------------------------------------------------------------------------
type_expr: dotted_ident opt_type_args opt_qmark               -> type_named
         | KW_NULL opt_qmark                                  -> type_null
opt_type_args: (LT type_csv GT)?
type_csv: type_expr (COMMA type_expr)*
opt_qmark: QMARK?

// ---------------------------------------------------------------------------
// Relation & Function Declarations
// ---------------------------------------------------------------------------
relation_decl: KW_RELATION dotted_ident LPAR opt_param_list RPAR opt_ret_type opt_modifiers block
function_decl: KW_FUNCTION IDENT LPAR opt_param_list RPAR opt_ret_type opt_modifiers block
opt_ret_type: (ARROW type_expr)?

opt_param_list: (param_csv opt_comma)?
param_csv: param (COMMA param)*
param: IDENT opt_param_type opt_param_default
opt_param_type: (COLON type_expr)?
opt_param_default: (EQ expr)?

// ---------------------------------------------------------------------------
// Blocks & Statements
// ---------------------------------------------------------------------------
block: LBRACE opt_stmt_list RBRACE
opt_stmt_list: stmt_list?
stmt_list: stmt (SEP stmt)*

?stmt: return_stmt
     | must_stmt
     | expr_or_assign

return_stmt: KW_RETURN                                        -> return_empty
           | KW_RETURN expr                                   -> return_value

must_stmt: KW_MUST header_expr                                -> must_plain
         | KW_MUST header_expr KW_ELSE expr                   -> must_with_else

expr_or_assign: expr                                          -> expr_stmt
              | expr COLONEQ expr                             -> bind_stmt
              | expr EQ expr                                  -> assign_stmt

// ---------------------------------------------------------------------------
// Expressions (Full: allows trailing { ... } blocks on postfix expressions)
// ---------------------------------------------------------------------------
?expr: or_expr

or_expr: and_expr                                             -> pass_one
       | or_expr KW_OR and_expr                               -> bin_or

and_expr: not_expr                                            -> pass_one
        | and_expr KW_AND not_expr                            -> bin_and

not_expr: KW_NOT not_expr                                     -> unary_not
        | cmp_expr                                            -> pass_one

cmp_expr: add_expr                                            -> pass_one
        | add_expr cmp_op add_expr                            -> bin_cmp

cmp_op: EQEQ | NEQ | LT | LTE | GT | GTE

add_expr: mul_expr                                            -> pass_one
        | add_expr PLUS mul_expr                              -> bin_add
        | add_expr MINUS mul_expr                             -> bin_sub

mul_expr: unary_expr                                          -> pass_one
        | mul_expr STAR unary_expr                            -> bin_mul
        | mul_expr SLASH unary_expr                           -> bin_div
        | mul_expr PERCENT unary_expr                         -> bin_mod

unary_expr: MINUS unary_expr                                  -> unary_neg
          | ARROW unary_expr                                  -> unary_ref
          | postfix                                           -> pass_one

postfix: primary                                              -> pass_one
       | postfix DOT attr_name                                -> attr_access
       | postfix LPAR opt_arg_list RPAR                       -> call_expr
       | postfix AT STRING                                    -> versioned_ref
       | postfix block                                        -> trailing_block

// ---------------------------------------------------------------------------
// Header Expressions (Used in If/While/When/Must headers — no trailing block)
// ---------------------------------------------------------------------------
?header_expr: h_or_expr

h_or_expr: h_and_expr                                         -> pass_one
         | h_or_expr KW_OR h_and_expr                         -> bin_or

h_and_expr: h_not_expr                                        -> pass_one
          | h_and_expr KW_AND h_not_expr                      -> bin_and

h_not_expr: KW_NOT h_not_expr                                 -> unary_not
          | h_cmp_expr                                        -> pass_one

h_cmp_expr: h_add_expr                                        -> pass_one
          | h_add_expr cmp_op h_add_expr                      -> bin_cmp

h_add_expr: h_mul_expr                                        -> pass_one
          | h_add_expr PLUS h_mul_expr                        -> bin_add
          | h_add_expr MINUS h_mul_expr                       -> bin_sub

h_mul_expr: h_unary_expr                                      -> pass_one
          | h_mul_expr STAR h_unary_expr                      -> bin_mul
          | h_mul_expr SLASH h_unary_expr                     -> bin_div
          | h_mul_expr PERCENT h_unary_expr                   -> bin_mod

h_unary_expr: MINUS h_unary_expr                              -> unary_neg
            | ARROW h_unary_expr                              -> unary_ref
            | h_postfix                                       -> pass_one

h_postfix: h_primary                                          -> pass_one
         | h_postfix DOT attr_name                            -> attr_access
         | h_postfix LPAR opt_arg_list RPAR                   -> call_expr
         | h_postfix AT STRING                                -> versioned_ref

// Soft keywords allowed as member names after `.` (e.g., `.Try(0)`, `.Must(...)`)
attr_name: IDENT
         | KW_TRY | KW_MUST | KW_RETURN | KW_WHEN | KW_WHILE
         | KW_TRANSACTION | KW_BOUNDARY | KW_IMPORT
         | KW_DICTIONARY | KW_STRUCTURE | KW_RELATION | KW_FUNCTION

// ---------------------------------------------------------------------------
// Primary Expressions & Literals
// ---------------------------------------------------------------------------
?primary: h_primary
        | if_expr
        | when_expr
        | while_expr
        | try_expr
        | transaction_expr
        | block                                               -> logic_literal

?h_primary: NUMBER                                            -> number_lit
          | STRING                                            -> string_lit
          | KW_TRUE                                           -> true_lit
          | KW_FALSE                                          -> false_lit
          | KW_NULL                                           -> null_lit
          | IDENT                                             -> var_ref
          | list_lit
          | paren_or_record

list_lit: LSQB opt_expr_csv RSQB
opt_expr_csv: (expr_csv opt_comma)?
expr_csv: expr (COMMA expr)*

paren_or_record: LPAR RPAR                                    -> record_empty
               | LPAR expr RPAR                               -> grouped_expr
               | LPAR rec_fields opt_comma RPAR               -> record_lit

rec_fields: rec_field (COMMA rec_field)*
rec_field: IDENT EQ expr

opt_arg_list: (arg_csv opt_comma)?
arg_csv: arg (COMMA arg)*
arg: IDENT EQ expr                                            -> named_arg
   | expr                                                     -> pos_arg

// ---------------------------------------------------------------------------
// Control Flow Expressions
// ---------------------------------------------------------------------------
if_expr: KW_IF header_expr block opt_else_tail
opt_else_tail:                                                -> else_none
             | KW_ELSE if_expr                                -> else_if
             | KW_ELSE block                                  -> else_block

while_expr: KW_WHILE header_expr block
try_expr: KW_TRY block KW_ON_STALL block
transaction_expr: KW_TRANSACTION block

when_expr: KW_WHEN header_expr LBRACE opt_when_arms RBRACE
opt_when_arms: when_arms?
when_arms: when_arm (SEP when_arm)*
when_arm: KW_ELSE FATARROW expr                               -> when_else
        | expr_csv FATARROW expr                              -> when_patterns

// ---------------------------------------------------------------------------
// Terminals (Explicit word boundaries & priorities for lexer="basic")
// ---------------------------------------------------------------------------
BLOCK_COMMENT: /\/\*[\s\S]*?\*\//
LINE_COMMENT:  /\/\/[^\n]*/
WS_INLINE:     /[ \t]+/
NL:            /\r?\n/

STRING.2:      /"(?:[^"\\]|\\.)*"/
NUMBER.2:      /\d+(?:\.\d+)?/

KW_DICTIONARY.2:  /\bDictionary\b/
KW_IMPORT.2:      /\bImport\b/
KW_STRUCTURE.2:   /\bStructure\b/
KW_RELATION.2:    /\bRelation\b/
KW_FUNCTION.2:    /\bFunction\b/
KW_BOUNDARY.2:    /\bBoundary\b/
KW_EXTENDS.2:     /\bextends\b/
KW_AS.2:          /\bas\b/
KW_IF.2:          /\bIf\b/
KW_ELSE.2:        /\bElse\b/
KW_WHEN.2:        /\bWhen\b/
KW_WHILE.2:       /\bWhile\b/
KW_RETURN.2:      /\bReturn\b/
KW_TRY.2:         /\bTry\b/
KW_ON_STALL.2:    /\bOn_Stall\b/
KW_MUST.2:        /\bMust\b/
KW_TRANSACTION.2: /\bTransaction\b/
KW_AND.2:         /\band\b/
KW_OR.2:          /\bor\b/
KW_NOT.2:         /\bnot\b/
KW_TRUE.2:        /\bTrue\b/
KW_FALSE.2:       /\bFalse\b/
KW_NULL.2:        /\bNull\b/

IDENT.1:          /[A-Za-z_][A-Za-z0-9_]*/

COLONEQ.2:  ":="
ARROW.2:    "->"
FATARROW.2: "=>"
EQEQ.2:     "=="
NEQ.2:      "!="
LTE.2:      "<="
GTE.2:      ">="

LPAR:    "("
RPAR:    ")"
LSQB:    "["
RSQB:    "]"
LBRACE:  "{"
RBRACE:  "}"
COMMA:   ","
DOT:     "."
COLON:   ":"
SEMI:    ";"
AT:      "@"
QMARK:   "?"
EQ:      "="
LT:      "<"
GT:      ">"
PLUS:    "+"
MINUS:   "-"
STAR:    "*"
SLASH:   "/"
PERCENT: "%"

%ignore WS_INLINE
%ignore LINE_COMMENT
%ignore BLOCK_COMMENT
"""


# =============================================================================
# 2. POST-LEXER (Newline / Semicolon Normalization & Multiline Pipeline Folding)
# =============================================================================

_SUPPRESS_NL_AFTER = frozenset({
    "LBRACE", "SEMI", "EQ", "COLONEQ", "COMMA", "FATARROW", "ARROW",
    "PLUS", "MINUS", "STAR", "SLASH", "PERCENT",
    "EQEQ", "NEQ", "LT", "LTE", "GT", "GTE", "KW_AND", "KW_OR", "KW_NOT",
})
_SUPPRESS_NL_BEFORE = frozenset({
    "DOT", "RBRACE", "KW_ELSE", "KW_ON_STALL", "KW_AND", "KW_OR", "FATARROW",
})


class UypoPostLex(PostLex):
    """
    Normalizes NL and `;` into canonical `SEP` tokens while preserving Uypocode
    v6 ergonomics:
      - Suppresses newlines inside `(...)` and `[...]` (respecting nested `{}`).
      - Folds leading-dot multiline pipelines (`Pulse\\n  .Propagate(...)`).
      - Folds multiline `If ... { ... }\\nElse ...` and `Try { ... }\\nOn_Stall { ... }`,
        while keeping `SEP` before `Else =>` arms inside `When { ... }`.
      - Strips leading/trailing/duplicate `SEP` tokens around `{`, `}`, BOF, EOF.
    """

    @property
    def always_accept(self) -> tuple[str, ...]:
        return ("NL", "SEMI")

    def process(self, stream: Iterator[Token]) -> Iterator[Token]:
        raw = list(stream)
        out: list[Token] = []
        bracket_stack: list[str] = []
        n = len(raw)

        for i, tok in enumerate(raw):
            t = tok.type
            if t in ("LPAR", "LSQB", "LBRACE"):
                bracket_stack.append(t)
                out.append(tok)
                continue

            if t in ("RPAR", "RSQB", "RBRACE"):
                if bracket_stack:
                    bracket_stack.pop()
                while out and out[-1].type == "SEP":
                    out.pop()
                out.append(tok)
                continue

            if t in ("NL", "SEMI"):
                # Inside (...) or [...], newlines are formatting only.
                if t == "NL" and bracket_stack and bracket_stack[-1] in ("LPAR", "LSQB"):
                    continue
                if not out:
                    continue
                prev_t = out[-1].type
                if prev_t == "SEP" or prev_t in _SUPPRESS_NL_AFTER:
                    continue

                if t == "NL":
                    j = i + 1
                    while j < n and raw[j].type in ("NL", "SEMI"):
                        j += 1
                    if j >= n:
                        continue
                    next_t = raw[j].type
                    if next_t in _SUPPRESS_NL_BEFORE:
                        # Keep SEP before `Else =>` inside `When` blocks.
                        if next_t == "KW_ELSE":
                            k = j + 1
                            while k < n and raw[k].type in ("NL", "SEMI"):
                                k += 1
                            if k < n and raw[k].type == "FATARROW":
                                out.append(Token.new_borrow_pos("SEP", tok.value, tok))
                                continue
                        continue

                out.append(Token.new_borrow_pos("SEP", tok.value, tok))
                continue

            out.append(tok)

        while out and out[-1].type == "SEP":
            out.pop()
        return iter(out)


# =============================================================================
# 3. FROZEN, SPAN-ANNOTATED AST DATACLASSES
# =============================================================================

@dataclass(frozen=True)
class Span:
    start_line: int = 0
    start_col: int = 0
    end_line: int = 0
    end_col: int = 0

    @classmethod
    def from_meta(cls, meta: Any) -> Span:
        if meta is None or getattr(meta, "empty", True):
            return cls()
        return cls(
            start_line=getattr(meta, "line", 0) or 0,
            start_col=getattr(meta, "column", 0) or 0,
            end_line=getattr(meta, "end_line", 0) or 0,
            end_col=getattr(meta, "end_column", 0) or 0,
        )

    @classmethod
    def from_token(cls, tok: Any) -> Span:
        return cls(
            start_line=getattr(tok, "line", 0) or 0,
            start_col=getattr(tok, "column", 0) or 0,
            end_line=getattr(tok, "end_line", 0) or getattr(tok, "line", 0) or 0,
            end_col=getattr(tok, "end_column", 0) or getattr(tok, "column", 0) or 0,
        )


@dataclass(frozen=True)
class ASTNode:
    span: Span = field(default_factory=Span, kw_only=True)

    def to_dict(self) -> dict[str, Any]:
        return _node_to_dict(self)


def _node_to_dict(obj: Any) -> Any:
    if isinstance(obj, ASTNode):
        data = {"node": type(obj).__name__}
        for f in dataclasses.fields(obj):
            val = getattr(obj, f.name)
            data[f.name] = _node_to_dict(val)
        return data
    if isinstance(obj, Span):
        return [obj.start_line, obj.start_col, obj.end_line, obj.end_col]
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (list, tuple)):
        return [_node_to_dict(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _node_to_dict(v) for k, v in obj.items()}
    return obj


# --- Types & Modifiers ---

@dataclass(frozen=True)
class TypeExpr(ASTNode):
    name: str
    type_args: tuple[TypeExpr, ...] = ()
    nullable: bool = False


@dataclass(frozen=True)
class ArgNode(ASTNode):
    value: ExprNode
    name: str | None = None


@dataclass(frozen=True)
class ModifierNode(ASTNode):
    name: str
    args: tuple[ArgNode, ...] = ()


@dataclass(frozen=True)
class ParamNode(ASTNode):
    name: str
    type_expr: TypeExpr | None = None
    default: ExprNode | None = None


# --- Module & Declarations ---

@dataclass(frozen=True)
class ModuleNode(ASTNode):
    items: tuple[ASTNode, ...] = ()


@dataclass(frozen=True)
class ImportDecl(ASTNode):
    path: tuple[str, ...]
    version: str | None = None
    alias: str | None = None
    selective: tuple[str, ...] = ()


@dataclass(frozen=True)
class BoundaryDecl(ASTNode):
    models: ExprNode | None = None
    does_not_grant: ExprNode | None = None
    extras: tuple[tuple[str, ExprNode], ...] = ()


@dataclass(frozen=True)
class DictionaryDecl(ASTNode):
    name: str
    doc: str | None = None
    properties: tuple[tuple[str, ExprNode], ...] = ()
    boundary: BoundaryDecl | None = None
    declarations: tuple[ASTNode, ...] = ()


@dataclass(frozen=True)
class FieldDecl(ASTNode):
    name: str
    type_expr: TypeExpr | None = None
    default: ExprNode | None = None


@dataclass(frozen=True)
class StructureDecl(ASTNode):
    name: str
    extends: str | None = None
    modifiers: tuple[ModifierNode, ...] = ()
    doc: str | None = None
    fields: tuple[FieldDecl, ...] = ()


@dataclass(frozen=True)
class RelationDecl(ASTNode):
    subject_path: tuple[str, ...]
    name: str
    params: tuple[ParamNode, ...] = ()
    return_type: TypeExpr | None = None
    modifiers: tuple[ModifierNode, ...] = ()
    doc: str | None = None
    contracts: ExprNode | None = None
    body: tuple[StmtNode, ...] = ()


@dataclass(frozen=True)
class FunctionDecl(ASTNode):
    name: str
    params: tuple[ParamNode, ...] = ()
    return_type: TypeExpr | None = None
    modifiers: tuple[ModifierNode, ...] = ()
    doc: str | None = None
    contracts: ExprNode | None = None
    body: tuple[StmtNode, ...] = ()


# --- Statements ---

class StmtNode(ASTNode):
    pass


@dataclass(frozen=True)
class ExprStmt(StmtNode):
    expr: ExprNode


@dataclass(frozen=True)
class BindStmt(StmtNode):
    name: str
    value: ExprNode


@dataclass(frozen=True)
class AssignStmt(StmtNode):
    target: ExprNode
    value: ExprNode


@dataclass(frozen=True)
class ReturnStmt(StmtNode):
    value: ExprNode | None = None


@dataclass(frozen=True)
class MustStmt(StmtNode):
    condition: ExprNode
    else_expr: ExprNode | None = None


# --- Expressions ---

class ExprNode(ASTNode):
    pass


@dataclass(frozen=True)
class NumberLiteral(ExprNode):
    value: int | float
    raw: str


@dataclass(frozen=True)
class StringLiteral(ExprNode):
    value: str


@dataclass(frozen=True)
class BoolLiteral(ExprNode):
    value: bool


@dataclass(frozen=True)
class NullLiteral(ExprNode):
    pass


@dataclass(frozen=True)
class VarRef(ExprNode):
    name: str


@dataclass(frozen=True)
class ListLiteral(ExprNode):
    elements: tuple[ExprNode, ...] = ()


@dataclass(frozen=True)
class RecordField(ASTNode):
    name: str
    value: ExprNode


@dataclass(frozen=True)
class RecordLiteral(ExprNode):
    fields: tuple[RecordField, ...] = ()


@dataclass(frozen=True)
class LogicLiteral(ExprNode):
    statements: tuple[StmtNode, ...] = ()


@dataclass(frozen=True)
class UnaryOp(ExprNode):
    op: str  # "-", "not", "->"
    operand: ExprNode


@dataclass(frozen=True)
class BinaryOp(ExprNode):
    op: str
    left: ExprNode
    right: ExprNode


@dataclass(frozen=True)
class FieldAccess(ExprNode):
    target: ExprNode
    attr: str


@dataclass(frozen=True)
class CallExpr(ExprNode):
    callee: ExprNode
    args: tuple[ArgNode, ...] = ()


@dataclass(frozen=True)
class VersionedRef(ExprNode):
    target: ExprNode
    version: str


@dataclass(frozen=True)
class TrailingBlockExpr(ExprNode):
    target: ExprNode
    body: tuple[StmtNode, ...] = ()


@dataclass(frozen=True)
class IfExpr(ExprNode):
    condition: ExprNode
    then_body: tuple[StmtNode, ...]
    else_branch: IfExpr | tuple[StmtNode, ...] | None = None


@dataclass(frozen=True)
class WhileExpr(ExprNode):
    condition: ExprNode
    body: tuple[StmtNode, ...]


@dataclass(frozen=True)
class TryExpr(ExprNode):
    try_body: tuple[StmtNode, ...]
    on_stall_body: tuple[StmtNode, ...]


@dataclass(frozen=True)
class TransactionExpr(ExprNode):
    body: tuple[StmtNode, ...]


@dataclass(frozen=True)
class WhenArm(ASTNode):
    patterns: tuple[ExprNode, ...]  # empty tuple indicates Else arm
    body: ExprNode
    is_else: bool = False


@dataclass(frozen=True)
class WhenExpr(ExprNode):
    subject: ExprNode
    arms: tuple[WhenArm, ...] = ()


# --- Epistemic / Diagnostic / Proposal Wrapper Nodes ---

@dataclass(frozen=True)
class ParseDiagnostic:
    code: str
    message: str
    span: Span
    snippet: str = ""
    expected: tuple[str, ...] = ()
    resume_hint: str = ""

    def to_stall_dict(self) -> dict[str, Any]:
        return {
            "__uypo__": "Stall",
            "reason": self.code,
            "detail": self.message,
            "span": [
                self.span.start_line,
                self.span.start_col,
                self.span.end_line,
                self.span.end_col,
            ],
            "snippet": self.snippet,
            "expected": list(self.expected),
            "resume_hint": self.resume_hint,
        }


@dataclass(frozen=True)
class SemanticProposalAST:
    source_text: str
    proposed_canonical: str
    candidate_ast: ModuleNode
    confidence: str = "Medium"
    provider_name: str = "unknown"

    def to_proposal_dict(self) -> dict[str, Any]:
        return {
            "__uypo__": "Semantic_Proposal",
            "source_text": self.source_text,
            "proposed_canonical": self.proposed_canonical,
            "confidence": self.confidence,
            "provider": self.provider_name,
            "candidate_ast": self.candidate_ast.to_dict(),
        }


@dataclass(frozen=True)
class ParseResult:
    ok: bool
    surface: str  # "canonical" | "cnl" | "guided_proposal" | "failed"
    ast: ModuleNode | None = None
    canonical_source: str | None = None
    diagnostics: tuple[ParseDiagnostic, ...] = ()
    proposal: SemanticProposalAST | None = None


class SemanticSyntaxError(Exception):
    """Raised inside AST transformation for structural syntax violations."""

    def __init__(self, code: str, message: str, span: Span, resume_hint: str = ""):
        super().__init__(message)
        self.diagnostic = ParseDiagnostic(
            code=code,
            message=message,
            span=span,
            resume_hint=resume_hint,
        )


# =============================================================================
# 4. LARK PARSE-TREE -> FROZEN AST TRANSFORMER
# =============================================================================

def _unquote(raw: str) -> str:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw[1:-1]


def _extract_doc_and_contracts(
    stmts: tuple[StmtNode, ...],
) -> tuple[str | None, ExprNode | None, tuple[StmtNode, ...]]:
    """
    Extracts optional leading docstring (only when followed by >=1 statement,
    so single-statement `Function F() { "hello" }` returns `"hello"`) and
    leading `Contract = [...]` metadata assignment.
    """
    idx = 0
    doc: str | None = None
    contracts: ExprNode | None = None

    if (
        len(stmts) >= 2
        and isinstance(stmts[0], ExprStmt)
        and isinstance(stmts[0].expr, StringLiteral)
    ):
        doc = stmts[0].expr.value
        idx = 1

    if (
        idx < len(stmts)
        and isinstance(stmts[idx], AssignStmt)
        and isinstance(stmts[idx].target, VarRef)
        and stmts[idx].target.name == "Contract"
    ):
        contracts = stmts[idx].value
        idx += 1

    return doc, contracts, stmts[idx:]


class UypoTransformer(Transformer):
    """Converts a Lark ParseTree directly into immutable, span-annotated ASTNodes."""

    @v_args(meta=True)
    def start(self, meta: Any, children: list[Any]) -> ModuleNode:
        items = tuple(children[0]) if children else ()
        return ModuleNode(items=items, span=Span.from_meta(meta))

    def item_list(self, children: list[Any]) -> tuple[ASTNode, ...]:
        return tuple(c for c in children if not isinstance(c, Token))

    def pass_one(self, children: list[Any]) -> Any:
        return children[0]

    def dotted_ident(self, children: list[Any]) -> tuple[str, ...]:
        return tuple(str(c) for c in children if isinstance(c, Token) and c.type == "IDENT")

    def ident_csv(self, children: list[Any]) -> tuple[str, ...]:
        return tuple(str(c) for c in children if isinstance(c, Token) and c.type == "IDENT")

    def opt_comma(self, _children: list[Any]) -> None:
        return None

    # --- Imports ---

    def import_end(self, _children: list[Any]) -> dict[str, Any]:
        return {"tail_path": (), "version": None, "alias": None, "selective": ()}

    def import_dot_ident(self, children: list[Any]) -> dict[str, Any]:
        ident = str(children[1])
        rest = children[2]
        return {
            "tail_path": (ident,) + rest["tail_path"],
            "version": rest["version"],
            "alias": rest["alias"],
            "selective": rest["selective"],
        }

    def import_selective(self, children: list[Any]) -> dict[str, Any]:
        return {"tail_path": (), "version": None, "alias": None, "selective": children[2]}

    def import_version(self, children: list[Any]) -> dict[str, Any]:
        ver = _unquote(str(children[1]))
        tail = children[2]
        return {
            "tail_path": (),
            "version": ver,
            "alias": tail["alias"],
            "selective": tail["selective"],
        }

    def import_alias(self, children: list[Any]) -> dict[str, Any]:
        return {"tail_path": (), "version": None, "alias": str(children[1]), "selective": ()}

    @v_args(meta=True)
    def import_decl(self, meta: Any, children: list[Any]) -> ImportDecl:
        head = str(children[1])
        rest = children[2]
        return ImportDecl(
            path=(head,) + rest["tail_path"],
            version=rest["version"],
            alias=rest["alias"],
            selective=rest["selective"],
            span=Span.from_meta(meta),
        )

    # --- Dictionary & Boundary ---

    def boundary_item(self, children: list[Any]) -> tuple[str, ExprNode]:
        return (str(children[0]), children[2])

    def boundary_items(self, children: list[Any]) -> list[tuple[str, ExprNode]]:
        return [c for c in children if isinstance(c, tuple)]

    @v_args(meta=True)
    def boundary_decl(self, meta: Any, children: list[Any]) -> BoundaryDecl:
        entries: list[tuple[str, ExprNode]] = children[2]
        models: ExprNode | None = None
        does_not_grant: ExprNode | None = None
        extras: list[tuple[str, ExprNode]] = []
        for k, v in entries:
            if k == "Models":
                models = v
            elif k == "Does_Not_Grant":
                does_not_grant = v
            else:
                extras.append((k, v))
        return BoundaryDecl(
            models=models,
            does_not_grant=does_not_grant,
            extras=tuple(extras),
            span=Span.from_meta(meta),
        )

    def dict_doc(self, children: list[Any]) -> tuple[str, Any]:
        return ("doc", _unquote(str(children[0])))

    def dict_prop(self, children: list[Any]) -> tuple[str, Any]:
        return ("prop", (str(children[0]), children[2]))

    def dict_boundary(self, children: list[Any]) -> tuple[str, Any]:
        return ("boundary", children[0])

    def dict_nested_decl(self, children: list[Any]) -> tuple[str, Any]:
        return ("decl", children[0])

    def dict_items(self, children: list[Any]) -> list[tuple[str, Any]]:
        return [c for c in children if isinstance(c, tuple)]

    @v_args(meta=True)
    def dict_decl(self, meta: Any, children: list[Any]) -> DictionaryDecl:
        name = str(children[1])
        entries: list[tuple[str, Any]] = children[3]
        doc: str | None = None
        props: list[tuple[str, ExprNode]] = []
        boundary: BoundaryDecl | None = None
        decls: list[ASTNode] = []
        for kind, payload in entries:
            if kind == "doc" and doc is None:
                doc = payload
            elif kind == "prop":
                props.append(payload)
            elif kind == "boundary":
                boundary = payload
            elif kind == "decl":
                decls.append(payload)
        return DictionaryDecl(
            name=name,
            doc=doc,
            properties=tuple(props),
            boundary=boundary,
            declarations=tuple(decls),
            span=Span.from_meta(meta),
        )

    # --- Structures & Fields ---

    def opt_extends(self, children: list[Any]) -> str | None:
        if not children:
            return None
        return ".".join(children[1])

    def opt_modifiers(self, children: list[Any]) -> tuple[ModifierNode, ...]:
        if not children:
            return ()
        return tuple(children[1])

    def modifier_list(self, children: list[Any]) -> list[ModifierNode]:
        return [c for c in children if isinstance(c, ModifierNode)]

    @v_args(meta=True)
    def mod_flag(self, meta: Any, children: list[Any]) -> ModifierNode:
        return ModifierNode(name=str(children[0]), args=(), span=Span.from_meta(meta))

    @v_args(meta=True)
    def mod_call(self, meta: Any, children: list[Any]) -> ModifierNode:
        return ModifierNode(
            name=str(children[0]),
            args=tuple(children[2]),
            span=Span.from_meta(meta),
        )

    def field_name(self, children: list[Any]) -> str:
        return str(children[0])

    @v_args(meta=True)
    def field_typed_default(self, meta: Any, children: list[Any]) -> FieldDecl:
        return FieldDecl(name=children[0], type_expr=children[2], default=children[4], span=Span.from_meta(meta))

    @v_args(meta=True)
    def field_typed(self, meta: Any, children: list[Any]) -> FieldDecl:
        return FieldDecl(name=children[0], type_expr=children[2], default=None, span=Span.from_meta(meta))

    @v_args(meta=True)
    def field_default(self, meta: Any, children: list[Any]) -> FieldDecl:
        return FieldDecl(name=children[0], type_expr=None, default=children[2], span=Span.from_meta(meta))

    @v_args(meta=True)
    def field_bare(self, meta: Any, children: list[Any]) -> FieldDecl:
        return FieldDecl(name=children[0], type_expr=None, default=None, span=Span.from_meta(meta))

    def struct_doc(self, children: list[Any]) -> tuple[str, Any]:
        return ("doc", _unquote(str(children[0])))

    def struct_field(self, children: list[Any]) -> tuple[str, Any]:
        return ("field", children[0])

    def struct_item_seq(self, children: list[Any]) -> list[tuple[str, Any]]:
        return [c for c in children if isinstance(c, tuple)]

    def struct_items(self, children: list[Any]) -> list[tuple[str, Any]]:
        return children[0] if children else []

    @v_args(meta=True)
    def struct_decl(self, meta: Any, children: list[Any]) -> StructureDecl:
        name = str(children[1])
        extends = children[2]
        modifiers = children[3]
        entries: list[tuple[str, Any]] = children[5]
        doc: str | None = None
        fields: list[FieldDecl] = []
        for kind, payload in entries:
            if kind == "doc" and doc is None:
                doc = payload
            elif kind == "field":
                fields.append(payload)
        return StructureDecl(
            name=name,
            extends=extends,
            modifiers=modifiers,
            doc=doc,
            fields=tuple(fields),
            span=Span.from_meta(meta),
        )

    # --- Types ---

    def opt_type_args(self, children: list[Any]) -> tuple[TypeExpr, ...]:
        if not children:
            return ()
        return tuple(children[1])

    def type_csv(self, children: list[Any]) -> list[TypeExpr]:
        return [c for c in children if isinstance(c, TypeExpr)]

    def opt_qmark(self, children: list[Any]) -> bool:
        return bool(children)

    @v_args(meta=True)
    def type_named(self, meta: Any, children: list[Any]) -> TypeExpr:
        return TypeExpr(
            name=".".join(children[0]),
            type_args=children[1],
            nullable=children[2],
            span=Span.from_meta(meta),
        )

    @v_args(meta=True)
    def type_null(self, meta: Any, children: list[Any]) -> TypeExpr:
        return TypeExpr(name="Null", type_args=(), nullable=children[1], span=Span.from_meta(meta))

    # --- Relation & Function ---

    def opt_ret_type(self, children: list[Any]) -> TypeExpr | None:
        return children[1] if children else None

    def opt_param_list(self, children: list[Any]) -> tuple[ParamNode, ...]:
        return tuple(children[0]) if children else ()

    def param_csv(self, children: list[Any]) -> list[ParamNode]:
        return [c for c in children if isinstance(c, ParamNode)]

    def opt_param_type(self, children: list[Any]) -> TypeExpr | None:
        return children[1] if children else None

    def opt_param_default(self, children: list[Any]) -> ExprNode | None:
        return children[1] if children else None

    @v_args(meta=True)
    def param(self, meta: Any, children: list[Any]) -> ParamNode:
        return ParamNode(
            name=str(children[0]),
            type_expr=children[1],
            default=children[2],
            span=Span.from_meta(meta),
        )

    @v_args(meta=True)
    def relation_decl(self, meta: Any, children: list[Any]) -> RelationDecl:
        full_path: tuple[str, ...] = children[1]
        if len(full_path) < 2:
            raise SemanticSyntaxError(
                code="Invalid_Relation_Header",
                message=f"Relation '{full_path[0]}' must specify Subject.Name (e.g., Plant.Emit_Signal).",
                span=Span.from_meta(meta),
                resume_hint="Prefix the relation name with its Subject Structure, e.g., `Relation Subject.Name(...)`.",
            )
        doc, contracts, body = _extract_doc_and_contracts(children[7])
        return RelationDecl(
            subject_path=full_path[:-1],
            name=full_path[-1],
            params=children[3],
            return_type=children[5],
            modifiers=children[6],
            doc=doc,
            contracts=contracts,
            body=body,
            span=Span.from_meta(meta),
        )

    @v_args(meta=True)
    def function_decl(self, meta: Any, children: list[Any]) -> FunctionDecl:
        doc, contracts, body = _extract_doc_and_contracts(children[7])
        return FunctionDecl(
            name=str(children[1]),
            params=children[3],
            return_type=children[5],
            modifiers=children[6],
            doc=doc,
            contracts=contracts,
            body=body,
            span=Span.from_meta(meta),
        )

    # --- Blocks & Statements ---

    def stmt_list(self, children: list[Any]) -> tuple[StmtNode, ...]:
        return tuple(c for c in children if not isinstance(c, Token))

    def opt_stmt_list(self, children: list[Any]) -> tuple[StmtNode, ...]:
        return children[0] if children else ()

    def block(self, children: list[Any]) -> tuple[StmtNode, ...]:
        return children[1]

    @v_args(meta=True)
    def return_empty(self, meta: Any, _children: list[Any]) -> ReturnStmt:
        return ReturnStmt(value=None, span=Span.from_meta(meta))

    @v_args(meta=True)
    def return_value(self, meta: Any, children: list[Any]) -> ReturnStmt:
        return ReturnStmt(value=children[1], span=Span.from_meta(meta))

    @v_args(meta=True)
    def must_plain(self, meta: Any, children: list[Any]) -> MustStmt:
        return MustStmt(condition=children[1], else_expr=None, span=Span.from_meta(meta))

    @v_args(meta=True)
    def must_with_else(self, meta: Any, children: list[Any]) -> MustStmt:
        return MustStmt(condition=children[1], else_expr=children[3], span=Span.from_meta(meta))

    @v_args(meta=True)
    def expr_stmt(self, meta: Any, children: list[Any]) -> ExprStmt:
        return ExprStmt(expr=children[0], span=Span.from_meta(meta))

    @v_args(meta=True)
    def bind_stmt(self, meta: Any, children: list[Any]) -> BindStmt:
        lhs, _op, rhs = children
        if not isinstance(lhs, VarRef):
            raise SemanticSyntaxError(
                code="Invalid_Bind_Target",
                message="Immutable binding `:=` requires a bare identifier on the left-hand side.",
                span=Span.from_meta(meta),
                resume_hint="Use `Name := Expr` for new bindings, or `Target.Field = Expr` for field mutation.",
            )
        return BindStmt(name=lhs.name, value=rhs, span=Span.from_meta(meta))

    @v_args(meta=True)
    def assign_stmt(self, meta: Any, children: list[Any]) -> AssignStmt:
        lhs, _op, rhs = children
        if not isinstance(lhs, (VarRef, FieldAccess)):
            raise SemanticSyntaxError(
                code="Invalid_Assign_Target",
                message="Assignment `=` target must be an identifier or field path (e.g., `Self.Level = 1`).",
                span=Span.from_meta(meta),
                resume_hint="Check whether you meant comparison `==` instead of assignment `=`.",
            )
        return AssignStmt(target=lhs, value=rhs, span=Span.from_meta(meta))

    # --- Expressions ---

    @v_args(meta=True)
    def bin_or(self, meta: Any, children: list[Any]) -> BinaryOp:
        return BinaryOp(op="or", left=children[0], right=children[2], span=Span.from_meta(meta))

    @v_args(meta=True)
    def bin_and(self, meta: Any, children: list[Any]) -> BinaryOp:
        return BinaryOp(op="and", left=children[0], right=children[2], span=Span.from_meta(meta))

    @v_args(meta=True)
    def unary_not(self, meta: Any, children: list[Any]) -> UnaryOp:
        return UnaryOp(op="not", operand=children[1], span=Span.from_meta(meta))

    def cmp_op(self, children: list[Any]) -> str:
        return str(children[0])

    @v_args(meta=True)
    def bin_cmp(self, meta: Any, children: list[Any]) -> BinaryOp:
        return BinaryOp(op=children[1], left=children[0], right=children[2], span=Span.from_meta(meta))

    @v_args(meta=True)
    def bin_add(self, meta: Any, children: list[Any]) -> BinaryOp:
        return BinaryOp(op="+", left=children[0], right=children[2], span=Span.from_meta(meta))

    @v_args(meta=True)
    def bin_sub(self, meta: Any, children: list[Any]) -> BinaryOp:
        return BinaryOp(op="-", left=children[0], right=children[2], span=Span.from_meta(meta))

    @v_args(meta=True)
    def bin_mul(self, meta: Any, children: list[Any]) -> BinaryOp:
        return BinaryOp(op="*", left=children[0], right=children[2], span=Span.from_meta(meta))

    @v_args(meta=True)
    def bin_div(self, meta: Any, children: list[Any]) -> BinaryOp:
        return BinaryOp(op="/", left=children[0], right=children[2], span=Span.from_meta(meta))

    @v_args(meta=True)
    def bin_mod(self, meta: Any, children: list[Any]) -> BinaryOp:
        return BinaryOp(op="%", left=children[0], right=children[2], span=Span.from_meta(meta))

    @v_args(meta=True)
    def unary_neg(self, meta: Any, children: list[Any]) -> UnaryOp:
        return UnaryOp(op="-", operand=children[1], span=Span.from_meta(meta))

    @v_args(meta=True)
    def unary_ref(self, meta: Any, children: list[Any]) -> UnaryOp:
        return UnaryOp(op="->", operand=children[1], span=Span.from_meta(meta))

    def attr_name(self, children: list[Any]) -> str:
        return str(children[0])

    @v_args(meta=True)
    def attr_access(self, meta: Any, children: list[Any]) -> FieldAccess:
        return FieldAccess(target=children[0], attr=children[2], span=Span.from_meta(meta))

    @v_args(meta=True)
    def call_expr(self, meta: Any, children: list[Any]) -> CallExpr:
        return CallExpr(callee=children[0], args=tuple(children[2]), span=Span.from_meta(meta))

    @v_args(meta=True)
    def versioned_ref(self, meta: Any, children: list[Any]) -> VersionedRef:
        return VersionedRef(
            target=children[0],
            version=_unquote(str(children[2])),
            span=Span.from_meta(meta),
        )

    @v_args(meta=True)
    def trailing_block(self, meta: Any, children: list[Any]) -> TrailingBlockExpr:
        return TrailingBlockExpr(target=children[0], body=children[1], span=Span.from_meta(meta))

    # --- Literals & Arguments ---

    @v_args(meta=True)
    def number_lit(self, meta: Any, children: list[Any]) -> NumberLiteral:
        raw = str(children[0])
        val: int | float = float(raw) if "." in raw else int(raw)
        return NumberLiteral(value=val, raw=raw, span=Span.from_meta(meta))

    @v_args(meta=True)
    def string_lit(self, meta: Any, children: list[Any]) -> StringLiteral:
        return StringLiteral(value=_unquote(str(children[0])), span=Span.from_meta(meta))

    @v_args(meta=True)
    def true_lit(self, meta: Any, _children: list[Any]) -> BoolLiteral:
        return BoolLiteral(value=True, span=Span.from_meta(meta))

    @v_args(meta=True)
    def false_lit(self, meta: Any, _children: list[Any]) -> BoolLiteral:
        return BoolLiteral(value=False, span=Span.from_meta(meta))

    @v_args(meta=True)
    def null_lit(self, meta: Any, _children: list[Any]) -> NullLiteral:
        return NullLiteral(span=Span.from_meta(meta))

    @v_args(meta=True)
    def var_ref(self, meta: Any, children: list[Any]) -> VarRef:
        return VarRef(name=str(children[0]), span=Span.from_meta(meta))

    @v_args(meta=True)
    def logic_literal(self, meta: Any, children: list[Any]) -> LogicLiteral:
        return LogicLiteral(statements=children[0], span=Span.from_meta(meta))

    def expr_csv(self, children: list[Any]) -> list[ExprNode]:
        return [c for c in children if not isinstance(c, Token)]

    def opt_expr_csv(self, children: list[Any]) -> tuple[ExprNode, ...]:
        return tuple(children[0]) if children else ()

    @v_args(meta=True)
    def list_lit(self, meta: Any, children: list[Any]) -> ListLiteral:
        return ListLiteral(elements=children[1], span=Span.from_meta(meta))

    @v_args(meta=True)
    def record_empty(self, meta: Any, _children: list[Any]) -> RecordLiteral:
        return RecordLiteral(fields=(), span=Span.from_meta(meta))

    def grouped_expr(self, children: list[Any]) -> ExprNode:
        return children[1]

    @v_args(meta=True)
    def rec_field(self, meta: Any, children: list[Any]) -> RecordField:
        return RecordField(name=str(children[0]), value=children[2], span=Span.from_meta(meta))

    def rec_fields(self, children: list[Any]) -> list[RecordField]:
        return [c for c in children if isinstance(c, RecordField)]

    @v_args(meta=True)
    def record_lit(self, meta: Any, children: list[Any]) -> RecordLiteral:
        return RecordLiteral(fields=tuple(children[1]), span=Span.from_meta(meta))

    def opt_arg_list(self, children: list[Any]) -> list[ArgNode]:
        return children[0] if children else []

    def arg_csv(self, children: list[Any]) -> list[ArgNode]:
        return [c for c in children if isinstance(c, ArgNode)]

    @v_args(meta=True)
    def named_arg(self, meta: Any, children: list[Any]) -> ArgNode:
        return ArgNode(name=str(children[0]), value=children[2], span=Span.from_meta(meta))

    @v_args(meta=True)
    def pos_arg(self, meta: Any, children: list[Any]) -> ArgNode:
        return ArgNode(name=None, value=children[0], span=Span.from_meta(meta))

    # --- Control Flow ---

    def else_none(self, _children: list[Any]) -> None:
        return None

    def else_if(self, children: list[Any]) -> IfExpr:
        return children[1]

    def else_block(self, children: list[Any]) -> tuple[StmtNode, ...]:
        return children[1]

    @v_args(meta=True)
    def if_expr(self, meta: Any, children: list[Any]) -> IfExpr:
        return IfExpr(
            condition=children[1],
            then_body=children[2],
            else_branch=children[3],
            span=Span.from_meta(meta),
        )

    @v_args(meta=True)
    def while_expr(self, meta: Any, children: list[Any]) -> WhileExpr:
        return WhileExpr(condition=children[1], body=children[2], span=Span.from_meta(meta))

    @v_args(meta=True)
    def try_expr(self, meta: Any, children: list[Any]) -> TryExpr:
        return TryExpr(try_body=children[1], on_stall_body=children[3], span=Span.from_meta(meta))

    @v_args(meta=True)
    def transaction_expr(self, meta: Any, children: list[Any]) -> TransactionExpr:
        return TransactionExpr(body=children[1], span=Span.from_meta(meta))

    def opt_when_arms(self, children: list[Any]) -> tuple[WhenArm, ...]:
        return tuple(children[0]) if children else ()

    def when_arms(self, children: list[Any]) -> list[WhenArm]:
        return [c for c in children if isinstance(c, WhenArm)]

    @v_args(meta=True)
    def when_else(self, meta: Any, children: list[Any]) -> WhenArm:
        return WhenArm(patterns=(), body=children[2], is_else=True, span=Span.from_meta(meta))

    @v_args(meta=True)
    def when_patterns(self, meta: Any, children: list[Any]) -> WhenArm:
        return WhenArm(patterns=tuple(children[0]), body=children[2], is_else=False, span=Span.from_meta(meta))

    @v_args(meta=True)
    def when_expr(self, meta: Any, children: list[Any]) -> WhenExpr:
        return WhenExpr(subject=children[1], arms=children[3], span=Span.from_meta(meta))


# =============================================================================
# 5. DETERMINISTIC PRECISE ENGLISH (CNL) FAST-PATH COMPILER
# =============================================================================

_IDENT_RE = r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*"
_CNL_NOTE_RE = re.compile(r"(?:\(\s*Note:[^)]*\)|^\s*Note:[^\n]*$)", re.IGNORECASE | re.MULTILINE)

_CNL_PATTERNS: list[tuple[re.Pattern[str], Any]] = [
    (
        re.compile(r"^\s*(?:inspect|show)\s+workspace\s+stalls\s*\.?\s*$", re.IGNORECASE),
        lambda _m: "Workspace.Stalls()",
    ),
    (
        re.compile(rf"^\s*(?:inspect|show)\s+`?({_IDENT_RE})`?\s*\.?\s*$", re.IGNORECASE),
        lambda m: f"{m.group(1)}.Inspect()",
    ),
    (
        re.compile(rf"^\s*(doff|don)\s+`?({_IDENT_RE})`?\s*\.?\s*$", re.IGNORECASE),
        lambda m: f"{m.group(2)}.{m.group(1).capitalize()}()",
    ),
    (
        re.compile(rf"^\s*(accept|reject)\s+`?({_IDENT_RE})`?\s*\.?\s*$", re.IGNORECASE),
        lambda m: f"{m.group(2)}.{m.group(1).capitalize()}()",
    ),
    (
        re.compile(
            rf"^\s*(?:save\s+)?snapshot\s+(?:of\s+)?`?({_IDENT_RE})`?\s+as\s+`?([A-Za-z_][A-Za-z0-9_]*)`?\s*\.?\s*$",
            re.IGNORECASE,
        ),
        lambda m: f"{m.group(2)} := {m.group(1)}.Snapshot()",
    ),
    (
        re.compile(rf"^\s*snapshot\s+`?({_IDENT_RE})`?\s*\.?\s*$", re.IGNORECASE),
        lambda m: f"{m.group(1)}.Snapshot()",
    ),
    (
        re.compile(
            rf"^\s*restore\s+`?({_IDENT_RE})`?\s+from\s+`?({_IDENT_RE})`?\s*\.?\s*$",
            re.IGNORECASE,
        ),
        lambda m: f"{m.group(1)}.Restore({m.group(2)})",
    ),
    (
        re.compile(
            rf"^\s*set\s+`?([A-Za-z_][A-Za-z0-9_]*)`?\s+of\s+`?({_IDENT_RE})`?\s+to\s+(.+?)\s*\.?\s*$",
            re.IGNORECASE,
        ),
        lambda m: f"{m.group(2)}.{m.group(1)} = {m.group(3).strip()}",
    ),
    (
        re.compile(
            rf"^\s*set\s+`?({_IDENT_RE})`?'s\s+`?([A-Za-z_][A-Za-z0-9_]*)`?\s+to\s+(.+?)\s*\.?\s*$",
            re.IGNORECASE,
        ),
        lambda m: f"{m.group(1)}.{m.group(2)} = {m.group(3).strip()}",
    ),
    (
        re.compile(
            rf"^\s*create\s+`?([A-Za-z_][A-Za-z0-9_]*)`?\s+as\s+a\s+new\s+`?({_IDENT_RE})`?(?:\s+with\s+(.+?))?\s*\.?\s*$",
            re.IGNORECASE,
        ),
        lambda m: (
            f"{m.group(1)} := {m.group(2)}.New({m.group(3).strip()})"
            if m.group(3)
            else f"{m.group(1)} := {m.group(2)}.New()"
        ),
    ),
    (
        re.compile(
            r"^\s*require\s+that\s+(.+?)(?:,?\s+otherwise\s+(.+?))?\s*\.?\s*$",
            re.IGNORECASE,
        ),
        lambda m: (
            f"Must {m.group(1).strip()} Else {m.group(2).strip()}"
            if m.group(2)
            else f"Must {m.group(1).strip()}"
        ),
    ),
]


def compile_cnl_fast_path(source: str) -> str | None:
    """
    Deterministically translates single or multi-clause Precise English (CNL)
    commands into Canonical v6 source text. Returns None if any clause falls
    outside the deterministic subset (fail-closed: never guesses).
    """
    cleaned = _CNL_NOTE_RE.sub("", source).strip()
    if not cleaned:
        return None

    clauses = [c.strip() for c in re.split(r"[\r\n;]+", cleaned) if c.strip()]
    compiled: list[str] = []
    for clause in clauses:
        matched = False
        for pattern, emitter in _CNL_PATTERNS:
            m = pattern.match(clause)
            if m:
                compiled.append(emitter(m))
                matched = True
                break
        if not matched:
            return None
    return "\n".join(compiled)


# =============================================================================
# 6. CANONICAL PRETTY-PRINTER (Deterministic AST -> Canonical v6)
# =============================================================================

def render_canonical(node: ASTNode, indent: int = 0) -> str:
    """Deterministically renders any ASTNode back into Canonical Uypocode v6."""
    pad = "    " * indent

    if isinstance(node, ModuleNode):
        return "\n".join(render_canonical(item, indent) for item in node.items)

    if isinstance(node, ImportDecl):
        out = f"{pad}Import {'.'.join(node.path)}"
        if node.version:
            out += f'@"{node.version}"'
        if node.selective:
            out += ".{" + ", ".join(node.selective) + "}"
        elif node.alias:
            out += f" as {node.alias}"
        return out

    if isinstance(node, BoundaryDecl):
        lines = [f"{pad}Boundary {{"]
        if node.models is not None:
            lines.append(f"{pad}    Models = {render_canonical(node.models, indent + 1)}")
        if node.does_not_grant is not None:
            lines.append(f"{pad}    Does_Not_Grant = {render_canonical(node.does_not_grant, indent + 1)}")
        for k, v in node.extras:
            lines.append(f"{pad}    {k} = {render_canonical(v, indent + 1)}")
        lines.append(f"{pad}}}")
        return "\n".join(lines)

    if isinstance(node, DictionaryDecl):
        lines = [f"{pad}Dictionary {node.name} {{"]
        if node.doc is not None:
            lines.append(f"{pad}    {json.dumps(node.doc)}")
        for k, v in node.properties:
            lines.append(f"{pad}    {k} = {render_canonical(v, indent + 1)}")
        if node.boundary is not None:
            lines.append(render_canonical(node.boundary, indent + 1))
        for decl in node.declarations:
            lines.append(render_canonical(decl, indent + 1))
        lines.append(f"{pad}}}")
        return "\n".join(lines)

    if isinstance(node, TypeExpr):
        s = node.name
        if node.type_args:
            s += "<" + ", ".join(render_canonical(t) for t in node.type_args) + ">"
        if node.nullable:
            s += "?"
        return s

    if isinstance(node, ModifierNode):
        if node.args:
            args_s = ", ".join(render_canonical(a) for a in node.args)
            return f"{node.name}({args_s})"
        return node.name

    if isinstance(node, ArgNode):
        val_s = render_canonical(node.value)
        return f"{node.name} = {val_s}" if node.name else val_s

    if isinstance(node, ParamNode):
        s = node.name
        if node.type_expr:
            s += f": {render_canonical(node.type_expr)}"
        if node.default:
            s += f" = {render_canonical(node.default)}"
        return s

    if isinstance(node, FieldDecl):
        s = f"{pad}{node.name}"
        if node.type_expr:
            s += f": {render_canonical(node.type_expr)}"
        if node.default:
            s += f" = {render_canonical(node.default, indent)}"
        return s

    if isinstance(node, StructureDecl):
        head = f"{pad}Structure {node.name}"
        if node.extends:
            head += f" extends {node.extends}"
        if node.modifiers:
            head += " : " + ", ".join(render_canonical(m) for m in node.modifiers)
        lines = [head + " {"]
        if node.doc is not None:
            lines.append(f"{pad}    {json.dumps(node.doc)}")
        for f in node.fields:
            lines.append(render_canonical(f, indent + 1))
        lines.append(f"{pad}}}")
        return "\n".join(lines)

    if isinstance(node, (RelationDecl, FunctionDecl)):
        if isinstance(node, RelationDecl):
            head = f"{pad}Relation {'.'.join(node.subject_path)}.{node.name}"
        else:
            head = f"{pad}Function {node.name}"
        head += "(" + ", ".join(render_canonical(p) for p in node.params) + ")"
        if node.return_type:
            head += f" -> {render_canonical(node.return_type)}"
        if node.modifiers:
            head += " : " + ", ".join(render_canonical(m) for m in node.modifiers)
        lines = [head + " {"]
        if node.doc is not None:
            lines.append(f"{pad}    {json.dumps(node.doc)}")
        if node.contracts is not None:
            lines.append(f"{pad}    Contract = {render_canonical(node.contracts, indent + 1)}")
        for s in node.body:
            lines.append(render_canonical(s, indent + 1))
        lines.append(f"{pad}}}")
        return "\n".join(lines)

    if isinstance(node, ExprStmt):
        return f"{pad}{render_canonical(node.expr, indent)}"
    if isinstance(node, BindStmt):
        return f"{pad}{node.name} := {render_canonical(node.value, indent)}"
    if isinstance(node, AssignStmt):
        return f"{pad}{render_canonical(node.target, indent)} = {render_canonical(node.value, indent)}"
    if isinstance(node, ReturnStmt):
        return f"{pad}Return {render_canonical(node.value, indent)}" if node.value else f"{pad}Return"
    if isinstance(node, MustStmt):
        s = f"{pad}Must {render_canonical(node.condition, indent)}"
        if node.else_expr is not None:
            s += f" Else {render_canonical(node.else_expr, indent)}"
        return s

    if isinstance(node, NumberLiteral):
        return node.raw
    if isinstance(node, StringLiteral):
        return json.dumps(node.value)
    if isinstance(node, BoolLiteral):
        return "True" if node.value else "False"
    if isinstance(node, NullLiteral):
        return "Null"
    if isinstance(node, VarRef):
        return node.name
    if isinstance(node, ListLiteral):
        return "[" + ", ".join(render_canonical(e, indent) for e in node.elements) + "]"
    if isinstance(node, RecordLiteral):
        return "(" + ", ".join(f"{f.name} = {render_canonical(f.value, indent)}" for f in node.fields) + ")"
    if isinstance(node, LogicLiteral):
        inner = "; ".join(render_canonical(s, 0) for s in node.statements)
        return "{ " + inner + " }" if inner else "{}"
    if isinstance(node, UnaryOp):
        sep = " " if node.op in ("not", "->") else ""
        return f"{node.op}{sep}{render_canonical(node.operand, indent)}"
    if isinstance(node, BinaryOp):
        return f"({render_canonical(node.left, indent)} {node.op} {render_canonical(node.right, indent)})"
    if isinstance(node, FieldAccess):
        return f"{render_canonical(node.target, indent)}.{node.attr}"
    if isinstance(node, CallExpr):
        args_s = ", ".join(render_canonical(a, indent) for a in node.args)
        return f"{render_canonical(node.callee, indent)}({args_s})"
    if isinstance(node, VersionedRef):
        return f'{render_canonical(node.target, indent)}@"{node.version}"'
    if isinstance(node, TrailingBlockExpr):
        body_s = "\n".join(render_canonical(s, indent + 1) for s in node.body)
        return f"{render_canonical(node.target, indent)} {{\n{body_s}\n{pad}}}"
    if isinstance(node, IfExpr):
        body_s = "\n".join(render_canonical(s, indent + 1) for s in node.then_body)
        out = f"If {render_canonical(node.condition, indent)} {{\n{body_s}\n{pad}}}"
        if isinstance(node.else_branch, IfExpr):
            out += f" Else {render_canonical(node.else_branch, indent)}"
        elif isinstance(node.else_branch, tuple):
            eb = "\n".join(render_canonical(s, indent + 1) for s in node.else_branch)
            out += f" Else {{\n{eb}\n{pad}}}"
        return out
    if isinstance(node, WhileExpr):
        body_s = "\n".join(render_canonical(s, indent + 1) for s in node.body)
        return f"While {render_canonical(node.condition, indent)} {{\n{body_s}\n{pad}}}"
    if isinstance(node, TryExpr):
        tb = "\n".join(render_canonical(s, indent + 1) for s in node.try_body)
        ob = "\n".join(render_canonical(s, indent + 1) for s in node.on_stall_body)
        return f"Try {{\n{tb}\n{pad}}} On_Stall {{\n{ob}\n{pad}}}"
    if isinstance(node, TransactionExpr):
        tb = "\n".join(render_canonical(s, indent + 1) for s in node.body)
        return f"Transaction {{\n{tb}\n{pad}}}"
    if isinstance(node, WhenExpr):
        arms_lines = []
        for arm in node.arms:
            lhs = "Else" if arm.is_else else ", ".join(render_canonical(p, indent + 1) for p in arm.patterns)
            arms_lines.append(f"{pad}    {lhs} => {render_canonical(arm.body, indent + 1)}")
        return f"When {render_canonical(node.subject, indent)} {{\n" + "\n".join(arms_lines) + f"\n{pad}}}"

    return str(node)


# =============================================================================
# 7. LLM ACCELERATION LAYER (Fast Command Router + Compact Prompt Projector)
# =============================================================================

class ExecutionRoute(str, Enum):
    DETERMINISTIC_LOCAL = "deterministic_local"  # 0 LLM tokens: run in Python/SQLite
    GUIDED_PROPOSAL = "guided_proposal"          # Lightweight LLM / human approval gate
    LLM_SEMANTIC = "llm_semantic"                # Full Semantic_Provider inference


@dataclass(frozen=True)
class RouteDecision:
    route: ExecutionRoute
    reason: str
    touched_symbols: tuple[str, ...] = ()
    requires_capabilities: tuple[str, ...] = ()


def _walk_ast(node: Any) -> Iterator[ASTNode]:
    if isinstance(node, ASTNode):
        yield node
        for f in dataclasses.fields(node):
            yield from _walk_ast(getattr(node, f.name))
    elif isinstance(node, (tuple, list)):
        for x in node:
            yield from _walk_ast(x)


def classify_route(result: ParseResult) -> RouteDecision:
    """
    Inspects a ParseResult to decide whether the FastAPI runtime can execute it
    locally in milliseconds (0 LLM tokens) or must wake up Ollama/Semantic_Provider.
    """
    if result.proposal is not None:
        return RouteDecision(
            route=ExecutionRoute.GUIDED_PROPOSAL,
            reason="Verified Semantic_Proposal awaiting user/Proposal_Queue confirmation.",
        )

    if not result.ok or result.ast is None:
        return RouteDecision(
            route=ExecutionRoute.LLM_SEMANTIC,
            reason="Input failed deterministic Canonical/CNL parsing; route to Semantic_Provider or return Stall.",
        )

    symbols: set[str] = set()
    caps: set[str] = set()
    has_guided = False
    has_open = False

    for n in _walk_ast(result.ast):
        if isinstance(n, DictionaryDecl):
            symbols.add(n.name)
            for k, v in n.properties:
                if k == "Mode" and isinstance(v, VarRef):
                    if v.name == "Guided":
                        has_guided = True
                    elif v.name == "Open":
                        has_open = True
                if k == "Requires" and isinstance(v, ListLiteral):
                    for el in v.elements:
                        if isinstance(el, StringLiteral):
                            caps.add(el.value)
        elif isinstance(n, StructureDecl):
            symbols.add(n.name)
            for m in n.modifiers:
                if m.name == "Guided":
                    has_guided = True
                elif m.name == "Open":
                    has_open = True
        elif isinstance(n, (RelationDecl, FunctionDecl)):
            symbols.add(n.name)
            for m in n.modifiers:
                if m.name == "Guided":
                    has_guided = True
                elif m.name == "Open":
                    has_open = True
                elif m.name == "External":
                    for a in m.args:
                        if isinstance(a.value, StringLiteral):
                            caps.add(a.value.value)
        elif isinstance(n, VarRef):
            symbols.add(n.name)

    if "Semantic_Provider" in caps or has_open:
        return RouteDecision(
            route=ExecutionRoute.LLM_SEMANTIC,
            reason="AST explicitly invokes Open mode or Semantic_Provider capability.",
            touched_symbols=tuple(sorted(symbols)),
            requires_capabilities=tuple(sorted(caps)),
        )

    if has_guided:
        return RouteDecision(
            route=ExecutionRoute.GUIDED_PROPOSAL,
            reason="AST contains Guided-mode declarations requiring bounded semantic assistance.",
            touched_symbols=tuple(sorted(symbols)),
            requires_capabilities=tuple(sorted(caps)),
        )

    return RouteDecision(
        route=ExecutionRoute.DETERMINISTIC_LOCAL,
        reason=f"Valid Strict {result.surface} AST; execute locally in Python/SQLite (0 LLM tokens).",
        touched_symbols=tuple(sorted(symbols)),
        requires_capabilities=tuple(sorted(caps)),
    )


def project_for_llm(
    modules: Sequence[ModuleNode],
    *,
    focus_symbols: set[str] | None = None,
    max_chars: int = 4000,
) -> str:
    """
    Distills parsed Uypocode ASTs into a razor-lean prompt slice for Ollama:
      - Always preserves Dictionary headers and Boundary.Does_Not_Grant prohibitions.
      - Includes compact Structure field schemas and Productive_Stall markers.
      - Includes Relation/Function signatures and Contract clauses while stripping
        implementation bodies to save prompt-prefill tokens.
      - Optionally filters Structures/Relations/Functions to `focus_symbols`.
    """
    sections: list[str] = []
    boundary_guardrails: list[str] = []

    def _wanted(name: str) -> bool:
        return focus_symbols is None or name in focus_symbols

    def _collect_decl(decl: ASTNode) -> None:
        if isinstance(decl, DictionaryDecl):
            meta_bits = []
            for k, v in decl.properties:
                if k in ("Version", "Mode", "Requires"):
                    meta_bits.append(f"{k}={render_canonical(v)}")
            header = f"DICT {decl.name}" + (f" ({', '.join(meta_bits)})" if meta_bits else "")
            if decl.doc:
                header += f" — {decl.doc}"
            sections.append(header)
            if decl.boundary is not None:
                if decl.boundary.does_not_grant is not None:
                    dng = render_canonical(decl.boundary.does_not_grant)
                    boundary_guardrails.append(f"DOES_NOT_GRANT[{decl.name}]: {dng}")
                if decl.boundary.models is not None:
                    sections.append(f"  MODELS: {render_canonical(decl.boundary.models)}")
            for nested in decl.declarations:
                _collect_decl(nested)

        elif isinstance(decl, StructureDecl):
            if not _wanted(decl.name):
                return
            mods = f" [{', '.join(render_canonical(m) for m in decl.modifiers)}]" if decl.modifiers else ""
            ext = f" < {decl.extends}" if decl.extends else ""
            field_strs = []
            stalls = []
            for f in decl.fields:
                t = f":{render_canonical(f.type_expr)}" if f.type_expr else ""
                field_strs.append(f"{f.name}{t}")
                if isinstance(f.default, CallExpr) and isinstance(f.default.callee, VarRef):
                    if f.default.callee.name == "Productive_Stall":
                        stalls.append(f"{f.name}={render_canonical(f.default)}")
            line = f"STRUCT {decl.name}{ext}{mods} {{ {', '.join(field_strs)} }}"
            if stalls:
                line += f"  /* STALLS: {'; '.join(stalls)} */"
            sections.append(line)

        elif isinstance(decl, (RelationDecl, FunctionDecl)):
            full_name = (
                f"{'.'.join(decl.subject_path)}.{decl.name}"
                if isinstance(decl, RelationDecl)
                else decl.name
            )
            if not (_wanted(decl.name) or _wanted(full_name)):
                return
            kind = "REL" if isinstance(decl, RelationDecl) else "FN"
            params_s = ", ".join(render_canonical(p) for p in decl.params)
            ret_s = f" -> {render_canonical(decl.return_type)}" if decl.return_type else ""
            mods_s = f" : {', '.join(render_canonical(m) for m in decl.modifiers)}" if decl.modifiers else ""
            line = f"{kind} {full_name}({params_s}){ret_s}{mods_s}"
            if decl.contracts is not None:
                line += f"  CONTRACTS={render_canonical(decl.contracts)}"
            sections.append(line)

    for mod in modules:
        for item in mod.items:
            _collect_decl(item)

    ordered = boundary_guardrails + sections
    out_lines: list[str] = []
    used = 0
    for line in ordered:
        extra = len(line) + 1
        if used + extra > max_chars:
            out_lines.append("# [TRUNCATED TO PROMPT BUDGET]")
            break
        out_lines.append(line)
        used += extra
    return "\n".join(out_lines)


# =============================================================================
# 8. OPTIONAL SEMANTIC PROVIDER PROTOCOL & OLLAMA ADAPTER (Guided Mode)
# =============================================================================

class SemanticProvider(Protocol):
    name: str

    def propose_canonical(
        self,
        source_snippet: str,
        diagnostic: ParseDiagnostic,
        context_slice: str,
    ) -> str:
        """Return a candidate Canonical Uypocode v6 snippet for Lark verification."""
        ...


class OllamaSemanticProvider:
    """
    Zero-dependency local Ollama adapter implementing SemanticProvider.
    Translates a single failing natural-language / ambiguous snippet into
    Canonical Uypocode v6, which UypoParser immediately re-parses to verify.
    """

    def __init__(
        self,
        model: str = "qwen2.5-coder:7b",
        base_url: str = "http://localhost:11434",
        timeout_sec: float = 30.0,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec
        self.name = f"ollama:{model}"

    def propose_canonical(
        self,
        source_snippet: str,
        diagnostic: ParseDiagnostic,
        context_slice: str,
    ) -> str:
        prompt = (
            "Translate the user's snippet into valid Canonical Uypocode v6.\n"
            "Output ONLY raw Uypocode v6 code (no markdown fences, no prose).\n"
            "Rules: `Name := Expr` binds; `Target.Field = Expr` mutates; "
            "`Type.New(K = V)` creates; `Must Cond Else \"Msg\"` asserts; "
            "`If Cond { ... } Else { ... }` branches; `-> Target` references.\n"
        )
        if context_slice:
            prompt += f"\nActive AST Context:\n{context_slice}\n"
        prompt += (
            f"\nParse Diagnostic: {diagnostic.code}: {diagnostic.message}\n"
            f"User Snippet:\n{source_snippet}\n\nCanonical Uypocode v6:\n"
        )

        payload = json.dumps({
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.1, "num_predict": 256},
        }).encode("utf-8")

        req = urllib.request.Request(
            f"{self.base_url}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Ollama SemanticProvider request failed: {exc}") from exc

        text = str(data.get("response", "")).strip()
        fence = re.match(r"^```(?:uypocode|uypo)?\s*\n([\s\S]*?)\n```$", text)
        return fence.group(1).strip() if fence else text


# =============================================================================
# 9. PUBLIC PARSER FACADE
# =============================================================================

class UypoParser:
    """
    Standalone Stage-1 Parser for Uypocode v6.

    - Default (`strict` / `provider=None`): 100% deterministic, offline, atomic.
    - Guided (`parse_with_repair(..., provider=...)`): invokes a SemanticProvider
      ONLY on syntax/CNL failure, then re-parses the LLM candidate through Lark
      before emitting a verified `SemanticProposalAST`.
    """

    def __init__(self) -> None:
        if _LARK_IMPORT_ERROR is not None:
            raise RuntimeError(
                "The `lark` package is required. Install it with: pip install lark"
            ) from _LARK_IMPORT_ERROR

        self._lark = Lark(
            UYPOCODE_V6_GRAMMAR,
            start="start",
            parser="lalr",
            lexer="basic",
            postlex=UypoPostLex(),
            propagate_positions=True,
        )
        self._transformer = UypoTransformer()

    def parse_canonical(self, source: str) -> ParseResult:
        """Parses Canonical Uypocode v6 atomically; returns AST or Stall diagnostic."""
        try:
            tree = self._lark.parse(source)
            ast_node: ModuleNode = self._transformer.transform(tree)
            return ParseResult(
                ok=True,
                surface="canonical",
                ast=ast_node,
                canonical_source=source,
            )
        except SemanticSyntaxError as err:
            return ParseResult(ok=False, surface="failed", diagnostics=(err.diagnostic,))
        except UnexpectedInput as err:
            line = getattr(err, "line", 0) or 0
            col = getattr(err, "column", 0) or 0
            expected = tuple(sorted(getattr(err, "expected", ()) or ()))
            snippet = ""
            if hasattr(err, "get_context"):
                try:
                    snippet = err.get_context(source, span=40).strip()
                except Exception:
                    snippet = ""
            diag = ParseDiagnostic(
                code="Syntax_Error",
                message=str(err).splitlines()[0],
                span=Span(line, col, line, col),
                snippet=snippet,
                expected=expected[:12],
                resume_hint="Check Uypocode v6 syntax (braces, `:=` vs `=`, or valid keyword placement).",
            )
            return ParseResult(ok=False, surface="failed", diagnostics=(diag,))

    def parse(self, source: str, *, surface: str = "auto") -> ParseResult:
        """
        Parses Uypocode v6 (`surface='canonical'`, `'cnl'`, or `'auto'`).
        In `'auto'` mode, checks deterministic CNL fast-path first when applicable,
        otherwise parses as Canonical v6. Always fails closed with zero guessing.
        """
        if surface == "canonical":
            return self.parse_canonical(source)

        if surface == "cnl":
            compiled = compile_cnl_fast_path(source)
            if compiled is None:
                diag = ParseDiagnostic(
                    code="English_Parse_Failed",
                    message="Input did not match the deterministic Precise English (CNL) subset.",
                    span=Span(1, 1, 1, len(source)),
                    snippet=source.strip()[:120],
                    resume_hint="Rephrase using a supported CNL pattern or route to Guided mode.",
                )
                return ParseResult(ok=False, surface="failed", diagnostics=(diag,))
            res = self.parse_canonical(compiled)
            if res.ok:
                return ParseResult(
                    ok=True,
                    surface="cnl",
                    ast=res.ast,
                    canonical_source=compiled,
                )
            return res

        compiled = compile_cnl_fast_path(source)
        if compiled is not None:
            cnl_res = self.parse_canonical(compiled)
            if cnl_res.ok:
                return ParseResult(
                    ok=True,
                    surface="cnl",
                    ast=cnl_res.ast,
                    canonical_source=compiled,
                )
        return self.parse_canonical(source)

    def parse_with_repair(
        self,
        source: str,
        *,
        provider: SemanticProvider | None = None,
        context_modules: Sequence[ModuleNode] = (),
        focus_symbols: set[str] | None = None,
        max_context_chars: int = 2400,
    ) -> ParseResult:
        """
        Fail-closed parse with optional Guided-mode LLM repair + Lark loopback verification.
        Never executes or commits LLM output; wraps verified AST in `SemanticProposalAST`.
        """
        initial = self.parse(source, surface="auto")
        if initial.ok or provider is None:
            return initial

        diag = initial.diagnostics[0]
        ctx_slice = (
            project_for_llm(context_modules, focus_symbols=focus_symbols, max_chars=max_context_chars)
            if context_modules
            else ""
        )

        try:
            proposed_code = provider.propose_canonical(source, diag, ctx_slice)
        except Exception as exc:
            err_diag = ParseDiagnostic(
                code="Semantic_Provider_Failed",
                message=str(exc),
                span=diag.span,
                snippet=source.strip()[:120],
                resume_hint="Verify Ollama/Semantic_Provider availability or retry in Strict mode.",
            )
            return ParseResult(ok=False, surface="failed", diagnostics=(diag, err_diag))

        verified = self.parse_canonical(proposed_code)
        if not verified.ok or verified.ast is None:
            loop_diag = ParseDiagnostic(
                code="Proposal_Syntax_Rejected",
                message="Semantic_Provider produced invalid Canonical Uypocode v6; rejected by Lark loopback.",
                span=diag.span,
                snippet=proposed_code[:160],
                resume_hint="Reject or re-prompt Semantic_Provider with a tighter grammar constraint.",
            )
            return ParseResult(
                ok=False,
                surface="failed",
                diagnostics=(diag, loop_diag) + verified.diagnostics,
            )

        proposal = SemanticProposalAST(
            source_text=source,
            proposed_canonical=render_canonical(verified.ast),
            candidate_ast=verified.ast,
            confidence="Medium",
            provider_name=getattr(provider, "name", type(provider).__name__),
        )
        return ParseResult(
            ok=True,
            surface="guided_proposal",
            ast=verified.ast,
            canonical_source=proposal.proposed_canonical,
            proposal=proposal,
        )


# =============================================================================
# 10. BUILT-IN SELF-TEST SUITE & CLI
# =============================================================================

_SELFTEST_SAMPLES: dict[str, str] = {
    "dictionary_and_imports": r"""
Import Systems@"1.0.0"
Import Plant_Signals as Plants
Import Systems.{Stock, Flow}

Dictionary Emotions {
    "Relational emotional processing submodule for general mind models"
    Version  = "1.0.0"
    Language = "6.0"
    Mode     = Strict
    Depends  = [Systems@"1.0.0"]
    Requires = []
    Exports  = [Core_Affect, Mood, Affective_Core]

    Boundary {
        Models = "Relational emotion processing"
        Does_Not_Grant = ["Phenomenal_Qualia", "Clinical_Diagnosis"]
    }
}

Structure Core_Affect : Read_Only {
    "Low-dimensional raw hedonic and energetic state"
    Valence     : Number = 0.0
    Arousal     : Number = 0.0
    Source_Hint : Text   = "Baseline"
}

Structure Emotion_Episode extends Core_Affect : Extensible {
    Name        : Text
    Components  : List<Emotion_Episode> = []
    Owner_Ref   : Reference? = Null
    Felt_Status : Any = Productive_Stall(
        Reason = "Functional_Vs_Felt",
        Yield  = "Structural emotional state without claiming subjective qualia"
    )
}
""",
    "relations_functions_pipelines": r"""
Relation Mediator_Organism.Relay(Sig: Signal) -> Signal : Write {
    "Transfer an incoming signal while recording mediator provenance"
    Contract = [
        "Mediator state may alter the incoming influence",
        "Output must preserve a provenance link"
    ]
    Sig.Provenance = Sig.Provenance.Append(Self)
    Sig
}

Function Clamp(Val: Number, Min: Number, Max: Number) -> Number {
    "Restrict a number to [Min, Max]"
    If Val < Min { Min }
    Else If Val > Max { Max }
    Else { Val }
}

Relation Plant.Log_State() -> Null : Read, External("Emit", "Clock") {
    Host.Emit(Self.Organ_Type + " @ " + Host.Now())
}

Pulse
    .Propagate(Channel)
    .Attenuate(0.5)
""",
    "control_flow_and_epistemics": r"""
Response := When Stall_Kind {
    "Infinite_Regress"     => Truncate(Loop)
    "Oscillating", "Drift" => Loop.Attenuate(0.5)
    Else                   => "Unhandled"
}

Safe_Val := Risky_Divide(A, B).Try(0)
Must Factor >= 0 and Factor <= 1 Else "Factor must lie in [0, 1]"
Owner := Plant.Parent_Plant.Must("Parent_Plant is required")

Leaf_A.With {
    It.Damage_Level = 3
    It
}

3.Times {
    Host.Emit(Index)
}

Transfer := Try {
    Transaction {
        Must Source.Level >= Amount Else "Insufficient stock"
        Source.Level = Source.Level - Amount
        Target.Level = Target.Level + Amount
        "Transferred"
    }
} On_Stall {
    It.Inspect()
}

Rec_Empty := ()
Rec_Full := (Domain = Domain, Scope = "Local")
Guard := { It.Level <= It.Capacity }
Prop := Semantic_Proposal(
    Source_Text = "dampen the loop slightly",
    Candidate   = -> Loop.Attenuate(0.1),
    Confidence  = "Medium"
)
""",
}


class _MockProvider:
    name = "mock:test"

    def propose_canonical(self, source_snippet: str, diagnostic: ParseDiagnostic, context_slice: str) -> str:
        return "Loop.Attenuate(0.1)"


def run_selftest() -> int:
    parser = UypoParser()
    modules: list[ModuleNode] = []

    for label, src in _SELFTEST_SAMPLES.items():
        res = parser.parse(src)
        assert res.ok and res.ast is not None, f"[{label}] Failed: {res.diagnostics}"
        modules.append(res.ast)
        rendered = render_canonical(res.ast)
        rt = parser.parse_canonical(rendered)
        assert rt.ok, f"[{label}] Round-trip failed: {rt.diagnostics}\n{rendered}"
        print(f"  [PASS] Canonical + round-trip: {label}")

    cnl_cases = [
        ("Inspect Suit.", "Suit.Inspect()"),
        ("Restore Suit from Baseline.", "Suit.Restore(Baseline)"),
        ("Set Level of Tank to 10.", "Tank.Level = 10"),
        ("Create Tank as a new Stock with Level = 5, Capacity = 10.", "Tank := Stock.New(Level = 5, Capacity = 10)"),
        ('Require that Tank.Level >= 0, otherwise "Negative stock".', 'Must Tank.Level >= 0 Else "Negative stock"'),
    ]
    for cnl_in, expected_canon in cnl_cases:
        res = parser.parse(cnl_in, surface="auto")
        assert res.ok and res.surface == "cnl", f"CNL failed: {cnl_in} -> {res.diagnostics}"
        assert res.canonical_source == expected_canon, f"Expected {expected_canon!r}, got {res.canonical_source!r}"
        route = classify_route(res)
        assert route.route == ExecutionRoute.DETERMINISTIC_LOCAL
        print(f"  [PASS] CNL fast-path (0 LLM tokens): {cnl_in!r} -> {res.canonical_source}")

    digest = project_for_llm(modules, max_chars=2000)
    assert "DOES_NOT_GRANT[Emotions]" in digest
    assert "STRUCT Emotion_Episode" in digest
    assert "REL Mediator_Organism.Relay" in digest
    print(f"  [PASS] Compact LLM projection ({len(digest)} chars)")

    prose = "please dampen the loop slightly"
    strict_res = parser.parse(prose)
    assert not strict_res.ok and strict_res.diagnostics[0].code == "Syntax_Error"
    guided_res = parser.parse_with_repair(prose, provider=_MockProvider(), context_modules=modules)
    assert guided_res.ok and guided_res.proposal is not None
    assert classify_route(guided_res).route == ExecutionRoute.GUIDED_PROPOSAL
    print(f"  [PASS] Guided repair + Lark loopback: {guided_res.proposal.proposed_canonical}")

    print("\nAll Uypocode v6 Lark parser self-tests PASSED.")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Standalone Lark Parser & LLM Accelerator for Uypocode v6")
    ap.add_argument("file", nargs="?", help="Path to a .uypo source file (or '-' for stdin)")
    ap.add_argument("--surface", choices=("auto", "canonical", "cnl"), default="auto")
    ap.add_argument("--ast", action="store_true", help="Print JSON AST")
    ap.add_argument("--canonical", action="store_true", help="Print canonical pretty-printed Uypocode v6")
    ap.add_argument("--route", action="store_true", help="Print execution route classification")
    ap.add_argument("--project", action="store_true", help="Print compact LLM prompt projection")
    ap.add_argument("--max-chars", type=int, default=4000, help="Character budget for --project")
    ap.add_argument("--ollama-model", help="Enable Guided repair via local Ollama model (e.g. qwen2.5-coder:7b)")
    ap.add_argument("--dump-grammar", action="store_true", help="Dump embedded Lark grammar to stdout")
    ap.add_argument("--selftest", action="store_true", help="Run built-in parser self-tests")
    args = ap.parse_args(argv)

    if args.dump_grammar:
        print(UYPOCODE_V6_GRAMMAR.strip())
        return 0

    if args.selftest:
        return run_selftest()

    if not args.file:
        ap.print_help()
        return 1

    src = sys.stdin.read() if args.file == "-" else open(args.file, encoding="utf-8").read()
    parser = UypoParser()
    provider = OllamaSemanticProvider(model=args.ollama_model) if args.ollama_model else None

    if provider is not None:
        res = parser.parse_with_repair(src, provider=provider)
    else:
        res = parser.parse(src, surface=args.surface)

    if not res.ok:
        stalls = [d.to_stall_dict() for d in res.diagnostics]
        print(json.dumps(stalls, indent=2), file=sys.stderr)
        return 2

    if args.project and res.ast is not None:
        print(project_for_llm([res.ast], max_chars=args.max_chars))
    elif args.canonical and res.ast is not None:
        print(render_canonical(res.ast))
    elif args.route:
        decision = classify_route(res)
        print(json.dumps(dataclasses.asdict(decision), indent=2))
    elif res.proposal is not None:
        print(json.dumps(res.proposal.to_proposal_dict(), indent=2))
    else:
        assert res.ast is not None
        print(json.dumps(res.ast.to_dict(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
