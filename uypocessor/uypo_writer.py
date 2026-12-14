"""Canonical .uypo serializer, domain object writer, schema projector, and
parse-verified atomic file writer for Uypocessor (Uypocode v6.1).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

# Support running directly as `python uypocessor/uypo_writer.py --selftest`
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from uypocessor.uypo_parser import (
    ASTNode,
    ApproxExpr,
    AssignStmt,
    AttrAccess,
    BinaryOp,
    BindStmt,
    Block,
    BoolLit,
    BoundaryBlock,
    BreakStmt,
    CallArg,
    CallExpr,
    DictionaryDecl,
    FieldDecl,
    FunctionDecl,
    IfExpr,
    ImportStmt,
    IndexAccess,
    ListLit,
    Modifier,
    MustStmt,
    NullLit,
    NumberLit,
    Param,
    ParseStall,
    Program,
    RangeExpr,
    RecordLit,
    RefExpr,
    RelationDecl,
    ReturnStmt,
    SketchDecl,
    SketchLit,
    SkipStmt,
    SpreadExpr,
    StringLit,
    StructureDecl,
    TrailingBlockExpr,
    TransactionExpr,
    TryExpr,
    TypeAtom,
    TypeExpr,
    UnaryOp,
    UypoParser,
    VarRef,
    WhenArm,
    WhenExpr,
    WhenPatternAtom,
    WhileExpr,
)

INDENT = "    "

VALID_UYPO_KINDS: frozenset[str] = frozenset(
    {"dictionary", "world", "catalog", "sketch", "test", "module"}
)


@dataclass(frozen=True)
class WriteReceipt:
    """Auditable receipt returned after a parse-verified atomic `.uypo` write."""

    ok: bool
    path: str
    file_kind: str
    sha256: str = ""
    bytes_written: int = 0
    statement_count: int = 0
    stall: ParseStall | None = None


class UypoWriteError(ValueError):
    """Raised when a `.uypo` write fails path containment or strict parse verification."""


# ----------------------------------------------------------------------
# AST -> Canonical `.uypo` Formatter
# ----------------------------------------------------------------------


def _ind(level: int) -> str:
    return INDENT * level


def _quote(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)


def _format_type_atom(atom: TypeAtom) -> str:
    out = atom.name
    if atom.type_args:
        inner = ", ".join(_format_type_expr(arg) for arg in atom.type_args)
        out = f"{out}<{inner}>"
    if atom.nullable:
        out += "?"
    return out


def _format_type_expr(texpr: TypeExpr) -> str:
    return " | ".join(_format_type_atom(opt) for opt in texpr.options)


def _format_modifier(mod: Modifier) -> str:
    if not mod.args:
        return mod.name
    args_str = ", ".join(_format_call_arg(a, 0) for a in mod.args)
    return f"{mod.name}({args_str})"


def _format_modifiers(mods: Sequence[Modifier]) -> str:
    if not mods:
        return ""
    return " : " + ", ".join(_format_modifier(m) for m in mods)


def _format_param(p: Param) -> str:
    out = p.name
    if p.type_expr is not None:
        out += f": {_format_type_expr(p.type_expr)}"
    if p.default is not None:
        out += f" = {format_node(p.default, 0)}"
    return out


def _format_call_arg(arg: CallArg, level: int) -> str:
    val = format_node(arg.value, level)
    if arg.kind == "named":
        return f"{arg.name} = {val}"
    if arg.kind == "lambda":
        return f"{arg.name} => {val}"
    return val


def _format_when_atom(atom: WhenPatternAtom) -> str:
    if atom.kind == "string":
        return _quote(str(atom.value))
    if atom.kind == "range":
        lo, hi = atom.value
        return f"{lo}..{hi}"
    if atom.kind == "bool":
        return "True" if atom.value else "False"
    if atom.kind == "null":
        return "Null"
    return str(atom.value)


def _expr_precedence(node: ASTNode) -> int:
    """Grammar precedence level (higher binds tighter) matching uypo_grammar.lark."""
    if isinstance(node, (IfExpr, WhenExpr, WhileExpr, TryExpr, TransactionExpr)):
        return 10
    if isinstance(node, BinaryOp):
        if node.op == "or":
            return 20
        if node.op == "and":
            return 30
        if node.op in ("==", "!=", "<", "<=", ">", ">="):
            return 50
        if node.op in ("+", "-"):
            return 70
        if node.op in ("*", "/", "%"):
            return 80
        return 20
    if isinstance(node, UnaryOp):
        return 40 if node.op == "not" else 90
    if isinstance(node, (RangeExpr, SpreadExpr)):
        return 60
    if isinstance(node, (ApproxExpr, RefExpr)):
        return 90
    if isinstance(node, (AttrAccess, CallExpr, IndexAccess, TrailingBlockExpr)):
        return 100
    return 110


def _format_child(node: ASTNode, level: int, min_prec: int) -> str:
    rendered = format_node(node, level)
    if _expr_precedence(node) < min_prec:
        return f"({rendered})"
    return rendered


def _format_cond(node: ASTNode, level: int) -> str:
    rendered = format_node(node, level)
    if isinstance(node, (IfExpr, WhenExpr, WhileExpr, TryExpr, TransactionExpr, TrailingBlockExpr, Block)):
        return f"({rendered})"
    return rendered


def _format_block(blk: Block, level: int) -> str:
    if not blk.statements:
        return "{}"
    lines = ["{"]
    for stmt in blk.statements:
        lines.append(f"{_ind(level + 1)}{format_node(stmt, level + 1)}")
    lines.append(f"{_ind(level)}}}")
    return "\n".join(lines)


def format_node(node: ASTNode, level: int = 0) -> str:
    """Format a single ASTNode into canonical Uypocode v6.1 syntax."""
    if isinstance(node, Program):
        return format_program(node)

    if isinstance(node, ImportStmt):
        out = "Import " + ".".join(node.module_path)
        if node.version is not None:
            out += f"@{_quote(node.version)}"
        if node.selective:
            out += ".{" + ", ".join(node.selective) + "}"
        if node.alias:
            out += f" as {node.alias}"
        return out

    if isinstance(node, BoundaryBlock):
        lines = ["Boundary {"]
        for k, v in node.attrs:
            lines.append(f"{_ind(level + 1)}{k} = {format_node(v, level + 1)}")
        lines.append(f"{_ind(level)}}}")
        return "\n".join(lines)

    if isinstance(node, DictionaryDecl):
        lines = [f"Dictionary {node.name} {{"]
        if node.docstring is not None:
            lines.append(f"{_ind(level + 1)}{_quote(node.docstring)}")
        for k, v in node.attrs:
            lines.append(f"{_ind(level + 1)}{k} = {format_node(v, level + 1)}")
        if node.boundary is not None:
            lines.append("")
            lines.append(f"{_ind(level + 1)}{format_node(node.boundary, level + 1)}")
        for item in node.items:
            lines.append("")
            lines.append(f"{_ind(level + 1)}{format_node(item, level + 1)}")
        lines.append(f"{_ind(level)}}}")
        return "\n".join(lines)

    if isinstance(node, FieldDecl):
        out = f"{node.name} : {_format_type_expr(node.type_expr)}"
        if node.default is not None:
            out += f" = {format_node(node.default, level)}"
        return out

    if isinstance(node, StructureDecl):
        header = f"Structure {node.name}"
        if node.parent:
            header += f" extends {node.parent}"
        header += _format_modifiers(node.modifiers)
        lines = [f"{header} {{"]
        if node.docstring is not None:
            lines.append(f"{_ind(level + 1)}{_quote(node.docstring)}")
        for f in node.fields:
            lines.append(f"{_ind(level + 1)}{format_node(f, level + 1)}")
        lines.append(f"{_ind(level)}}}")
        return "\n".join(lines)

    if isinstance(node, RelationDecl):
        params = ", ".join(_format_param(p) for p in node.params)
        sig = f"Relation {'.'.join(node.target_path)}({params})"
        if node.return_type is not None:
            sig += f" -> {_format_type_expr(node.return_type)}"
        sig += _format_modifiers(node.modifiers)
        return f"{sig} {_format_block(node.body, level)}"

    if isinstance(node, FunctionDecl):
        params = ", ".join(_format_param(p) for p in node.params)
        sig = f"Function {node.name}({params})"
        if node.return_type is not None:
            sig += f" -> {_format_type_expr(node.return_type)}"
        sig += _format_modifiers(node.modifiers)
        return f"{sig} {_format_block(node.body, level)}"

    if isinstance(node, SketchDecl):
        if not node.docstring and len(node.fields) <= 3:
            inline = ", ".join(f"{k} = {format_node(v, level)}" for k, v in node.fields)
            if len(inline) <= 72 and "\n" not in inline:
                return f"Sketch {node.name} : {inline}"
        lines = [f"Sketch {node.name} {{"]
        if node.docstring is not None:
            lines.append(f"{_ind(level + 1)}{_quote(node.docstring)}")
        for k, v in node.fields:
            lines.append(f"{_ind(level + 1)}{k} = {format_node(v, level + 1)}")
        lines.append(f"{_ind(level)}}}")
        return "\n".join(lines)

    if isinstance(node, BindStmt):
        return f"{node.name} := {format_node(node.value, level)}"

    if isinstance(node, AssignStmt):
        return f"{format_node(node.target, level)} = {format_node(node.value, level)}"

    if isinstance(node, MustStmt):
        out = f"Must {_format_cond(node.condition, level)}"
        if node.else_expr is not None:
            out += f" Else {format_node(node.else_expr, level)}"
        return out

    if isinstance(node, ReturnStmt):
        if node.value is None:
            return "Return"
        return f"Return {format_node(node.value, level)}"

    if isinstance(node, BreakStmt):
        if node.value is None:
            return "Break"
        return f"Break {format_node(node.value, level)}"

    if isinstance(node, SkipStmt):
        return "Skip"

    if isinstance(node, Block):
        return _format_block(node, level)

    if isinstance(node, IfExpr):
        parts: list[str] = []
        for idx, (cond, blk) in enumerate(node.branches):
            prefix = "If" if idx == 0 else "Else If"
            parts.append(f"{prefix} {_format_cond(cond, level)} {_format_block(blk, level)}")
        if node.else_block is not None:
            parts.append(f"Else {_format_block(node.else_block, level)}")
        return " ".join(parts)

    if isinstance(node, WhenExpr):
        lines = [f"When {_format_cond(node.subject, level)} {{"]
        for arm in node.arms:
            if arm.is_else:
                lhs = "Else"
            else:
                lhs = " | ".join(_format_when_atom(a) for a in arm.patterns)
            lines.append(f"{_ind(level + 1)}{lhs} => {format_node(arm.body, level + 1)}")
        lines.append(f"{_ind(level)}}}")
        return "\n".join(lines)

    if isinstance(node, WhileExpr):
        return f"While {_format_cond(node.condition, level)} {_format_block(node.body, level)}"

    if isinstance(node, TryExpr):
        catch_part = f"({node.catch_var})" if node.catch_var else ""
        return (
            f"Try {_format_block(node.try_block, level)} "
            f"On_Stall{catch_part} {_format_block(node.on_stall_block, level)}"
        )

    if isinstance(node, TransactionExpr):
        return f"Transaction {_format_block(node.body, level)}"

    if isinstance(node, UnaryOp):
        if node.op == "not":
            return f"not {_format_child(node.operand, level, 40)}"
        operand = _format_child(node.operand, level, 90)
        if isinstance(node.operand, UnaryOp) and node.operand.op == "-":
            operand = f"({operand})"
        return f"{node.op}{operand}"

    if isinstance(node, BinaryOp):
        prec = _expr_precedence(node)
        left = _format_child(node.left, level, prec)
        right = _format_child(node.right, level, prec + 1)
        return f"{left} {node.op} {right}"

    if isinstance(node, ApproxExpr):
        return f"~{_format_child(node.value, level, 90)}"

    if isinstance(node, RangeExpr):
        return f"{_format_child(node.low, level, 70)}..{_format_child(node.high, level, 70)}"

    if isinstance(node, SpreadExpr):
        return f"{_format_child(node.center, level, 70)} +- {_format_child(node.spread, level, 70)}"

    if isinstance(node, SketchLit):
        if not node.fields:
            return "~()"
        inline = ", ".join(f"{k} = {format_node(v, level)}" for k, v in node.fields)
        if len(inline) <= 76 and "\n" not in inline:
            return f"~({inline})"
        lines = ["~("]
        for idx, (k, v) in enumerate(node.fields):
            comma = "," if idx < len(node.fields) - 1 else ""
            lines.append(f"{_ind(level + 1)}{k} = {format_node(v, level + 1)}{comma}")
        lines.append(f"{_ind(level)})")
        return "\n".join(lines)

    if isinstance(node, RefExpr):
        target = "->" + ".".join(node.target_path)
        if node.call_args is not None:
            target += "(" + ", ".join(_format_call_arg(a, level) for a in node.call_args) + ")"
        return target

    if isinstance(node, AttrAccess):
        return f"{_format_child(node.target, level, 100)}.{node.attr}"

    if isinstance(node, CallExpr):
        callee = _format_child(node.callee, level, 100)
        if not node.args:
            return f"{callee}()"
        inline_args = ", ".join(_format_call_arg(a, level) for a in node.args)
        named_count = sum(1 for a in node.args if a.kind == "named")
        if len(callee) + len(inline_args) + 2 <= 88 and named_count < 3 and "\n" not in inline_args:
            return f"{callee}({inline_args})"
        lines = [f"{callee}("]
        for idx, arg in enumerate(node.args):
            comma = "," if idx < len(node.args) - 1 else ""
            lines.append(f"{_ind(level + 1)}{_format_call_arg(arg, level + 1)}{comma}")
        lines.append(f"{_ind(level)})")
        return "\n".join(lines)

    if isinstance(node, IndexAccess):
        return f"{_format_child(node.target, level, 100)}[{format_node(node.index, level)}]"

    if isinstance(node, TrailingBlockExpr):
        return f"{_format_child(node.target, level, 100)} {_format_block(node.body, level)}"

    if isinstance(node, NumberLit):
        return str(node.value)

    if isinstance(node, StringLit):
        return _quote(node.value)

    if isinstance(node, BoolLit):
        return "True" if node.value else "False"

    if isinstance(node, NullLit):
        return "Null"

    if isinstance(node, VarRef):
        if node.version is not None:
            return f"{node.name}@{_quote(node.version)}"
        return node.name

    if isinstance(node, ListLit):
        if not node.items:
            return "[]"
        inline = ", ".join(format_node(i, level) for i in node.items)
        if len(inline) <= 76 and "\n" not in inline:
            return f"[{inline}]"
        lines = ["["]
        for idx, item in enumerate(node.items):
            comma = "," if idx < len(node.items) - 1 else ""
            lines.append(f"{_ind(level + 1)}{format_node(item, level + 1)}{comma}")
        lines.append(f"{_ind(level)}]")
        return "\n".join(lines)

    if isinstance(node, RecordLit):
        if not node.fields:
            return "()"
        inline = ", ".join(f"{k} = {format_node(v, level)}" for k, v in node.fields)
        if len(inline) <= 76 and "\n" not in inline:
            return f"({inline})"
        lines = ["("]
        for idx, (k, v) in enumerate(node.fields):
            comma = "," if idx < len(node.fields) - 1 else ""
            lines.append(f"{_ind(level + 1)}{k} = {format_node(v, level + 1)}{comma}")
        lines.append(f"{_ind(level)})")
        return "\n".join(lines)

    raise TypeError(f"Unsupported AST node for formatting: {type(node).__name__}")


def format_program(program: Program, *, include_header: bool = True) -> str:
    """Render a full Program AST into canonical `.uypo` file text."""
    blocks: list[str] = []
    if include_header and program.file_kind in VALID_UYPO_KINDS and program.file_kind != "module":
        blocks.append(f"// @uypo-kind: {program.file_kind}")

    for idx, stmt in enumerate(program.statements):
        rendered = format_node(stmt, 0)
        if idx > 0 and isinstance(
            stmt, (DictionaryDecl, StructureDecl, RelationDecl, FunctionDecl, SketchDecl)
        ):
            blocks.append("")
        blocks.append(rendered)

    return "\n".join(blocks).rstrip() + "\n"


# ----------------------------------------------------------------------
# Compact Schema Projection (For ContextPacker & Local 9B Prompts)
# ----------------------------------------------------------------------


def project_module_schemas(program: Program, *, max_chars: int = 2400) -> str:
    """Strip Relation/Function bodies while keeping Boundary, Structures, and signatures."""
    lines: list[str] = []

    def _emit_item(node: ASTNode, indent: str = "") -> None:
        if isinstance(node, DictionaryDecl):
            lines.append(f"{indent}Dictionary {node.name} {{")
            if node.docstring:
                lines.append(f"{indent}{INDENT}{_quote(node.docstring)}")
            for k, v in node.attrs:
                if k in ("Version", "Language", "Mode", "Depends", "Requires", "Exports"):
                    lines.append(f"{indent}{INDENT}{k} = {format_node(v, 1)}")
            if node.boundary is not None:
                lines.append(f"{indent}{INDENT}{format_node(node.boundary, 1)}")
            for child in node.items:
                _emit_item(child, indent + INDENT)
            lines.append(f"{indent}}}")
        elif isinstance(node, StructureDecl):
            lines.append(f"{indent}{format_node(node, len(indent) // 4)}")
        elif isinstance(node, RelationDecl):
            params = ", ".join(_format_param(p) for p in node.params)
            ret = f" -> {_format_type_expr(node.return_type)}" if node.return_type else ""
            mods = _format_modifiers(node.modifiers)
            lines.append(f"{indent}Relation {'.'.join(node.target_path)}({params}){ret}{mods} {{ ... }}")
        elif isinstance(node, FunctionDecl):
            params = ", ".join(_format_param(p) for p in node.params)
            ret = f" -> {_format_type_expr(node.return_type)}" if node.return_type else ""
            mods = _format_modifiers(node.modifiers)
            lines.append(f"{indent}Function {node.name}({params}){ret}{mods} {{ ... }}")
        elif isinstance(node, SketchDecl):
            lines.append(f"{indent}{format_node(node, len(indent) // 4)}")

    for stmt in program.statements:
        _emit_item(stmt)

    text = "\n".join(lines)
    if len(text) > max_chars:
        return text[: max_chars - 16].rstrip() + "\n// ...[truncated]"
    return text


# ----------------------------------------------------------------------
# Live Python / Workspace Value -> Canonical `.uypo` Serialization
# ----------------------------------------------------------------------


def format_value(value: Any, level: int = 0) -> str:
    """Serialize a Python value or Uypocode runtime envelope into `.uypo` syntax."""
    if value is None:
        return "Null"
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return _quote(value)
    if isinstance(value, (list, tuple)):
        if not value:
            return "[]"
        rendered = [format_value(v, level + 1) for v in value]
        inline = ", ".join(rendered)
        if len(inline) <= 72 and "\n" not in inline:
            return f"[{inline}]"
        lines = ["["]
        for idx, item in enumerate(rendered):
            comma = "," if idx < len(rendered) - 1 else ""
            lines.append(f"{_ind(level + 1)}{item}{comma}")
        lines.append(f"{_ind(level)}]")
        return "\n".join(lines)

    if isinstance(value, Mapping):
        tag = value.get("__uypo__")
        if tag == "Approx":
            if "spread" in value:
                return f"{value['center']} +- {value['spread']}"
            if "low" in value and "high" in value:
                return f"{value['low']}..{value['high']}"
            return f"~{value.get('value', 0)}"
        if tag == "Band":
            return (
                f"Band({_quote(str(value.get('label', '')))}, "
                f"Low = {value.get('low', 0.0)}, High = {value.get('high', 1.0)})"
            )
        if tag == "Sketch":
            fields = value.get("fields", {})
            return format_sketch_literal(fields, level)
        if tag == "Productive_Stall":
            return (
                f"Productive_Stall(Reason = {_quote(str(value.get('Reason', '')))}, "
                f"Yield = {_quote(str(value.get('Yield', '')))})"
            )
        if tag == "Instance" and "structure_name" in value and isinstance(value.get("fields"), Mapping):
            return format_struct_new(str(value["structure_name"]), value["fields"], level)

        if not value:
            return "()"
        entries = [(str(k), format_value(v, level + 1)) for k, v in value.items()]
        inline = ", ".join(f"{k} = {v}" for k, v in entries)
        if len(inline) <= 72 and "\n" not in inline:
            return f"({inline})"
        lines = ["("]
        for idx, (k, v) in enumerate(entries):
            comma = "," if idx < len(entries) - 1 else ""
            lines.append(f"{_ind(level + 1)}{k} = {v}{comma}")
        lines.append(f"{_ind(level)})")
        return "\n".join(lines)

    raise TypeError(f"Cannot serialize {type(value).__name__} to Uypocode")


def format_struct_new(struct_name: str, fields: Mapping[str, Any], level: int = 0) -> str:
    """Render `<Struct>.New(...)` with readable multiline indentation."""
    if not fields:
        return f"{struct_name}.New()"
    items = [(str(k), format_value(v, level + 1)) for k, v in fields.items()]
    inline = ", ".join(f"{k} = {v}" for k, v in items)
    if len(struct_name) + len(inline) + 6 <= 84 and len(items) < 3 and "\n" not in inline:
        return f"{struct_name}.New({inline})"
    lines = [f"{struct_name}.New("]
    for idx, (k, v) in enumerate(items):
        comma = "," if idx < len(items) - 1 else ""
        lines.append(f"{_ind(level + 1)}{k} = {v}{comma}")
    lines.append(f"{_ind(level)})")
    return "\n".join(lines)


def format_sketch_literal(fields: Mapping[str, Any], level: int = 0) -> str:
    if not fields:
        return "~()"
    items = [(str(k), format_value(v, level + 1)) for k, v in fields.items()]
    inline = ", ".join(f"{k} = {v}" for k, v in items)
    if len(inline) <= 72 and "\n" not in inline:
        return f"~({inline})"
    lines = ["~("]
    for idx, (k, v) in enumerate(items):
        comma = "," if idx < len(items) - 1 else ""
        lines.append(f"{_ind(level + 1)}{k} = {v}{comma}")
    lines.append(f"{_ind(level)})")
    return "\n".join(lines)


# ----------------------------------------------------------------------
# Deferred sketches

def render_sketch_uypo(
    name: str,
    fields: Mapping[str, Any],
    *,
    docstring: str | None = None,
    include_header: bool = True,
) -> str:
    """Serialize a live deferred Sketch into a native `.uypo` file."""
    lines: list[str] = []
    if include_header:
        lines.append("// @uypo-kind: sketch")
    lines.append(f"Sketch {name} {{")
    if docstring:
        lines.append(f"{INDENT}{_quote(docstring)}")
    for k, v in fields.items():
        lines.append(f"{INDENT}{k} = {format_value(v, level=1)}")
    lines.append("}")
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------
# Parse-Verified Atomic `.uypo` File Writer
# ----------------------------------------------------------------------


class UypoWriter:
    """Writes canonical `.uypo` files only after strict LALR(1) verification."""

    def __init__(
        self,
        parser: UypoParser | None = None,
        *,
        sandbox_root: str | Path | None = None,
    ) -> None:
        self.parser = parser or UypoParser()
        self.sandbox_root = Path(sandbox_root).resolve() if sandbox_root else None

    def _validate_target_path(self, target: str | Path) -> Path:
        resolved = Path(target).resolve()
        if resolved.suffix.lower() != ".uypo":
            raise UypoWriteError(
                f"UypoWriter only writes native '.uypo' files; got {resolved.name!r}"
            )
        if self.sandbox_root is not None:
            try:
                resolved.relative_to(self.sandbox_root)
            except ValueError as exc:
                raise UypoWriteError(
                    f"Path {resolved} escapes sandbox root {self.sandbox_root}"
                ) from exc
        return resolved

    def verify_and_format(self, source: str, *, file_kind: str | None = None) -> tuple[str, Program]:
        """Parse source strictly and re-emit canonical formatted `.uypo`."""
        res = self.parser.parse_strict(source)
        if not res.ok or res.program is None:
            detail = res.stall.detail if res.stall else "Unknown parse failure"
            raise UypoWriteError(f"Refused to write invalid .uypo source: {detail}")
        prog = res.program
        if file_kind is not None:
            if file_kind not in VALID_UYPO_KINDS:
                raise UypoWriteError(f"Invalid @uypo-kind {file_kind!r}")
            prog = Program(
                statements=prog.statements,
                file_kind=file_kind,
                source_name=prog.source_name,
                span=prog.span,
            )
        formatted = format_program(prog, include_header=True)
        # Re-verify formatted output to guarantee clean round-trip
        recheck = self.parser.parse_strict(formatted)
        if not recheck.ok or recheck.program is None:
            detail = recheck.stall.detail if recheck.stall else "Round-trip verify failed"
            raise UypoWriteError(f"Formatted .uypo failed round-trip check: {detail}")
        return formatted, recheck.program

    def write_uypo_file(
        self,
        target_path: str | Path,
        content: str | Program,
        *,
        file_kind: str | None = None,
        canonicalize: bool = True,
        overwrite: bool = True,
    ) -> WriteReceipt:
        """Atomically write a verified `.uypo` file; fails closed on any syntax error."""
        dest = self._validate_target_path(target_path)
        if dest.exists() and not overwrite:
            return WriteReceipt(
                ok=False,
                path=str(dest),
                file_kind=file_kind or "module",
                stall=ParseStall(reason="File_Exists", detail=f"{dest} already exists."),
            )

        raw_text = (
            format_program(content, include_header=True)
            if isinstance(content, Program)
            else content
        )

        parse_res = self.parser.parse_strict(raw_text, source_name=str(dest))
        if not parse_res.ok or parse_res.program is None:
            return WriteReceipt(
                ok=False,
                path=str(dest),
                file_kind=file_kind or "module",
                stall=parse_res.stall,
            )

        final_text = raw_text
        final_prog = parse_res.program
        if canonicalize:
            final_text, final_prog = self.verify_and_format(raw_text, file_kind=file_kind)

        dest.parent.mkdir(parents=True, exist_ok=True)
        encoded = final_text.encode("utf-8")
        digest = hashlib.sha256(encoded).hexdigest()

        # Atomic temp-file write + os.replace
        fd, tmp_name = tempfile.mkstemp(prefix=".uypo_tmp_", suffix=".uypo", dir=str(dest.parent))
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(encoded)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, dest)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        return WriteReceipt(
            ok=True,
            path=str(dest),
            file_kind=final_prog.file_kind,
            sha256=digest,
            bytes_written=len(encoded),
            statement_count=len(final_prog.statements),
        )


# ----------------------------------------------------------------------
# Round-Trip Self-Test & CLI
# ----------------------------------------------------------------------


def _run_selftest() -> int:
    parser = UypoParser()
    writer = UypoWriter(parser=parser)

    record_src = 'Readings := [1, 2, 3]\n'
    structure_src = 'Structure Gauge { Level: Number = 0 }\n'
    sketch_src = render_sketch_uypo(
        "Table",
        {
            "Legs": 4,
            "Top": "flat",
            "Lighting": {"__uypo__": "Band", "label": "Dim", "low": 0.1, "high": 0.35},
            "Width": {"__uypo__": "Approx", "low": 24, "high": 36},
        },
        docstring="Deferred furniture sketch",
    )

    checks = [
        ("record", record_src),
        ("structure", structure_src),
        ("render_sketch_uypo", sketch_src),
    ]

    failures = 0
    for label, src in checks:
        try:
            formatted, prog = writer.verify_and_format(src)
            print(f"[PASS] {label:<22} stmts={len(prog.statements)}, chars={len(formatted)}")
        except Exception as exc:
            failures += 1
            print(f"[FAIL] {label:<22} -> {exc}")

    # 2. Verify bad syntax is rejected fail-closed before writing to disk
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_writer = UypoWriter(parser=parser, sandbox_root=tmpdir)
        bad_receipt = tmp_writer.write_uypo_file(Path(tmpdir) / "bad.uypo", "Structure Broken : ???")
        good_receipt = tmp_writer.write_uypo_file(Path(tmpdir) / "readings.uypo", record_src)

        if bad_receipt.ok or (Path(tmpdir) / "bad.uypo").exists():
            failures += 1
            print("[FAIL] fail_closed_write      bad syntax was not blocked")
        else:
            print(f"[PASS] {'fail_closed_write':<22} blocked invalid syntax ({bad_receipt.stall.reason if bad_receipt.stall else ''})")

        if not good_receipt.ok or not (Path(tmpdir) / "readings.uypo").exists():
            failures += 1
            print("[FAIL] atomic_verified_write  valid file failed to commit")
        else:
            print(
                f"[PASS] {'atomic_verified_write':<22} {good_receipt.bytes_written}B "
                f"sha256={good_receipt.sha256[:12]}..."
            )

    print(f"\nWriter selftest: {5 - failures}/5 passed.")
    return 0 if failures == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="Uypocessor canonical .uypo formatter & writer CLI.")
    ap.add_argument("file", nargs="?", help="Path to a .uypo file to format or project.")
    ap.add_argument("--project", action="store_true", help="Print compact LLM schema projection.")
    ap.add_argument("--max-chars", type=int, default=2400, help="Max chars for --project.")
    ap.add_argument("--in-place", action="store_true", help="Format the .uypo file in place.")
    ap.add_argument("--selftest", action="store_true", help="Run round-trip writer self-tests.")
    args = ap.parse_args()

    if args.selftest:
        return _run_selftest()

    if not args.file:
        ap.print_help()
        return 2

    parser = UypoParser()
    writer = UypoWriter(parser=parser)
    path = Path(args.file)
    res = parser.parse_file(path, mode="Strict")
    if not res.ok or res.program is None:
        print(json.dumps(res.stall.to_uypo_dict() if res.stall else {}, indent=2))
        return 1

    if args.project:
        print(project_module_schemas(res.program, max_chars=args.max_chars))
        return 0

    if args.in_place:
        receipt = writer.write_uypo_file(path, res.program, canonicalize=True)
        print(f"Formatted {receipt.path} ({receipt.bytes_written}B, sha256={receipt.sha256[:12]})")
        return 0

    print(format_program(res.program, include_header=True), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())