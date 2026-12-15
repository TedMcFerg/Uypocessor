"""Find existing vocabulary for a missing instance call (v7, section 6, step 1).

Operate on syntax and registry metadata in the caller's lexical scope. Suggestions
are reviewable expressions, never calls, permissions or proofs of equivalence.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from difflib import SequenceMatcher

from .evaluator import Env, FunctionDef, StructureDef, UypoEvaluator, UypoInstance, UypoModule
from .relation_resolver import Resolution
from .uypo_parser import (
    ASTNode, ApproxExpr, AttrAccess, BinaryOp, BindStmt, BoolLit, CallArg, CallExpr, MustStmt,
    NullLit, NumberLit, RangeExpr, SpreadExpr, StringLit, UnaryOp, VarRef,
)
from .uypo_writer import format_node


@dataclass(frozen=True)
class Suggestion:
    kind: str
    expression: str
    origin: str
    version: str
    effect: str
    reason: str


@dataclass(frozen=True)
class DictionaryCandidate:
    """Read-only unloaded dictionary match discovered before proposing a new relation."""

    name: str
    version: str
    symbol: str
    kind: str
    signature: str
    import_statement: str
    requires: tuple[str, ...] = ()
    score: float = 0.0
    reason: str = ""


@dataclass(frozen=True)
class Discovery:
    status: str
    suggestions: tuple[Suggestion, ...] = ()
    dictionary_candidates: tuple[DictionaryCandidate, ...] = ()


def visible_functions(env):
    """Use only directly visible names, respecting shadowing and selective imports."""
    hidden = set()
    while env is not None:
        for alias, value in env.bindings.items():
            if alias in hidden:
                continue
            hidden.add(alias)
            if isinstance(value, UypoModule):
                for name in value.exports:
                    fn = value.env.bindings.get(name)
                    if isinstance(fn, FunctionDef) and fn.module_name == value.name:
                        yield AttrAccess(VarRef(alias), name), fn
            elif isinstance(value, FunctionDef):
                yield VarRef(alias), value
        env = env.parent


def _alias_order(node):
    source = format_node(node)
    return len(source), source


def _name_rank(wanted: str, available: str) -> int | None:
    left, right = wanted.casefold(), available.casefold()
    if left == right:
        return 0
    a, b = set(left.split("_")), set(right.split("_"))
    if a <= b or b <= a:
        return 2
    if max(len(left), len(right)) <= 100 and SequenceMatcher(None, left, right).ratio() >= 0.8:
        return 3
    return None


def bind_arguments(params, args):
    """Match the interpreter's positional-then-named binding without running defaults."""
    pos = [a for a in args if a.kind == "pos"]
    if len(pos) > len(params):
        return None
    bound = {p.name: a.value for p, a in zip(params, pos)}
    names = {p.name for p in params}
    for arg in args:
        if arg.kind == "named":
            if arg.name not in names or arg.name in bound:
                return None
            bound[arg.name] = arg.value
        elif arg.kind != "pos":
            return None
    for p in params:
        if p.name not in bound and p.default is None:
            if not p.type_expr or not any(t.nullable for t in p.type_expr.options):
                return None
    return bound


class RelationScope:
    """Static lookup rules shared by discovery and candidate preparation."""

    def __init__(self, evaluator: UypoEvaluator, env: Env, receiver: UypoInstance,
                 call: CallExpr, miss: Resolution):
        self.ev = evaluator
        self.ws = evaluator.workspace
        self.env = env
        self.receiver = receiver
        self.call = call
        self.target = call.callee.target
        self.miss = miss
        self.functions: dict[int, tuple[ASTNode, FunctionDef]] = {}
        self.matches: dict[tuple[int, str], Suggestion] = {}

    def _granted(self, operation):
        owner = self.ws.modules.get(operation.module_name)
        return owner is None or set(owner.requires) <= self.ws.host.granted_capabilities

    def allowed(self, operation):
        effects = set(operation.effects)
        if not effects <= {"Pure", "Read"} or operation.external_caps:
            return False
        if self.miss.caller_effect == "Pure" and "Read" in effects:
            return False
        owner = self.ws.modules.get(operation.module_name)
        if not self._granted(operation):
            return False
        if isinstance(operation, FunctionDef) and owner and operation.name not in owner.exports:
            return False
        return True

    def argument_types(self, arg: ASTNode) -> set[str]:
        """Known types of inert arguments. Never inspect by evaluating an expression."""
        literal = {NumberLit: "Number", BoolLit: "Boolean", NullLit: "Null", StringLit: "Text"}
        if type(arg) in literal:
            return {literal[type(arg)]}
        if isinstance(arg, VarRef) and arg.version is None:
            found, value = self.env.lookup(arg.name)
            if not found:
                return set()
            if isinstance(value, UypoInstance):
                if self.ws.instances.get(value.instance_id) is not value:
                    return set()
                names = {"Instance"}
                cur = value.struct_def
                while cur and cur.qualified_name not in names:
                    names.add(cur.qualified_name)
                    cur = self.ws.resolve_structure(cur.parent_name, cur.module_name) if cur.parent_name else None
                return names
            return {self.ev._value_type_name(value)}
        if isinstance(arg, ApproxExpr) and self.argument_types(arg.value) == {"Number"}:
            return {"Approx"}
        if isinstance(arg, RangeExpr) and self.argument_types(arg.low) == self.argument_types(arg.high) == {"Number"}:
            return {"Approx"}
        if isinstance(arg, SpreadExpr) and self.argument_types(arg.center) == self.argument_types(arg.spread) == {"Number"}:
            return {"Approx"}
        if isinstance(arg, UnaryOp) and arg.op == "-" and self.argument_types(arg.operand) == {"Number"}:
            return {"Number"}
        if isinstance(arg, BinaryOp) and arg.op in ("+", "-", "*", "/", "%"):
            if self.argument_types(arg.left) == self.argument_types(arg.right) == {"Number"}:
                return {"Number"}
        return set()

    def _structure(self, op, name):
        # Resolve annotations where the operation was defined, including an
        # alias (Inventory.Stock) or a directly imported structure (Stock).
        prefix, dot, symbol = name.partition(".")
        _, binding = op.env.lookup(prefix)
        if not dot and isinstance(binding, StructureDef):
            return binding
        if dot and isinstance(binding, UypoModule):
            return binding.structures.get(symbol) if symbol in binding.exports else None
        return self.ws.resolve_structure(name, op.module_name)

    def match_arguments(self, op, args, *, receiver_first=False):
        params = op.decl.params
        bound = bind_arguments(params, args)
        if bound is None or (receiver_first and (not params or not params[0].type_expr)):
            return None
        for i, param in enumerate(params):
            if param.name not in bound or not param.type_expr:
                continue
            actual = self.argument_types(bound[param.name])
            for option in param.type_expr.options:
                declared = self._structure(op, option.name)
                if declared and declared.qualified_name in actual:
                    break
                if receiver_first and i == 0:
                    continue  # Never guess that an untyped or Any slot denotes Self.
                if option.name in actual or option.name == "Any" or (option.nullable and "Null" in actual):
                    break
            else:
                return None
        return bound

    def _add(self, rank, kind, expr, origin, module, effect, reason):
        owner = self.ws.modules.get(module)
        version = owner.version if owner else "0.0.0-draft"
        source = format_node(expr)
        suggestion = Suggestion(kind, source, origin, version, effect, reason)
        self.matches[(rank, source)] = suggestion

    def _guard(self, relation, bound):
        """Extract a leading field comparison from Can_X -> X, never run X.

        Recognize Must Self.Field >= Param and a single local binding to a
        visible helper. Decline branches, writes, hidden helpers and free names.
        """
        if self.miss.caller_effect == "Pure" or not self._granted(relation):
            return
        statements = relation.decl.body.statements
        if not statements:
            return
        local_name = None
        if isinstance(statements[0], BindStmt):
            local, *statements = statements
            local_name = local.name
            call = local.value
            if not isinstance(call, CallExpr) or not isinstance(call.callee, VarRef):
                return
            if any(p.name == call.callee.name for p in relation.decl.params):
                return
            _, fn = relation.env.lookup(call.callee.name)
            if id(fn) not in self.functions:
                return
            visible, helper = self.functions[id(fn)]
            if any(not isinstance(a.value, VarRef) or a.value.name not in bound for a in call.args):
                return
            args = tuple(replace(a, value=bound[a.value.name]) for a in call.args)
            if self.match_arguments(helper, args) is None:
                return
            bound = {**bound, local.name: CallExpr(visible, args)}
        if not statements or not isinstance(statements[0], MustStmt):
            return
        cond = statements[0].condition
        if not isinstance(cond, BinaryOp) or cond.op not in ("<", "<=", ">", ">=", "==", "!="):
            return
        lhs, rhs = cond.left, cond.right
        if not (isinstance(lhs, AttrAccess) and isinstance(lhs.target, VarRef)
                and lhs.target.name == "Self" and lhs.attr in self.receiver.fields
                and isinstance(rhs, VarRef) and rhs.name in bound):
            return
        if local_name and rhs.name != local_name:
            return
        expr = BinaryOp(cond.op, AttrAccess(self.target, lhs.attr), bound[rhs.name])
        origin = f"{relation.target_type}.{relation.name}"
        self._add(1, "Precondition", expr, origin, relation.module_name, "Read",
                  "Checks the first requirement only. Later steps can still fail.")

    def run(self) -> Discovery:
        if (not isinstance(self.target, VarRef) or self.target.version is not None
                or self.env.lookup(self.target.name)[1] is not self.receiver):
            return Discovery("Needs_Context")
        if any(a.kind not in ("pos", "named") or not self.argument_types(a.value) for a in self.call.args):
            return Discovery("Needs_Context")

        self._find_functions(self.miss.member)
        self._find_members(self.miss.member)
        hits = tuple(self.matches[key] for key in sorted(self.matches)[:5])
        return Discovery("Review_Suggestions" if hits else "No_Match", hits)

    def _find_functions(self, wanted):
        for visible, fn in visible_functions(self.env):
            if not self.allowed(fn):
                continue
            old = self.functions.get(id(fn))
            if old is None or _alias_order(visible) < _alias_order(old[0]):
                self.functions[id(fn)] = (visible, fn)

        args = (CallArg("pos", self.target), *self.call.args)
        for visible, fn in self.functions.values():
            if self.match_arguments(fn, args, receiver_first=True) is None:
                continue
            rank = _name_rank(wanted, fn.name)
            kind = "Function"
            reason = "Visible function accepts the receiver as its first argument."
            if rank is None:
                returns = fn.decl.return_type
                if not (wanted.startswith("Can_") and returns and
                        any(t.name in ("Boolean", "Record") for t in returns.options)):
                    continue
                rank, kind = 4, "Related"
                reason = "Compatible inputs only. Check the meaning and return value."
            self._add(rank, kind, CallExpr(visible, args), fn.qualified_name, fn.module_name,
                      "Read" if "Read" in fn.effects else "Pure", reason)

    def _find_members(self, wanted):
        structure = self.receiver.struct_def
        if not self.call.args and self.miss.caller_effect != "Pure" and self._granted(structure):
            for field in self.receiver.fields:
                if wanted.casefold() == "get_" + field.casefold():
                    self._add(0, "Field", AttrAccess(self.target, field), f"{structure.qualified_name}.{field}",
                              structure.module_name, "Read", "The receiver already exposes this field.")

        # Delegate dispatch to the evaluator so inherited overrides and installed
        # project relations follow the same lookup order as a real call.
        for name in {name for _, name in self.ws.relations} - self.receiver.fields.keys():
            op = self.ws.resolve_relation(structure, name)
            if op is None:
                continue
            rank = _name_rank(wanted, name)
            guard = wanted == "Can_" + name
            if rank is None and not guard:
                continue
            bound = self.match_arguments(op, self.call.args)
            if bound is None:
                continue
            if guard and set(op.effects) == {"Write"} and not op.external_caps:
                self._guard(op, bound)
            if rank is not None and self.allowed(op):
                self._add(rank, "Relation", replace(self.call, callee=AttrAccess(self.target, name)),
                          f"{op.target_type}.{name}", op.module_name, "Read" if "Read" in op.effects else "Pure",
                          "Similar name and compatible parameters on this receiver.")


def discover_relations(evaluator: UypoEvaluator, env: Env, receiver: UypoInstance,
                       site: ASTNode, miss: Resolution) -> Discovery | None:
    """Search the live lookup scope before rollback, plus read-only unloaded dictionary discovery.

    Retains only frozen output. Never imports dictionaries, grants capabilities, or runs code.
    """
    if (miss.observation != "Missing_Relation" or miss.mode == "Strict" or
            miss.action not in ("Suggest_Existing_Composition", "Request_Relation_Draft")):
        return None
    if (not isinstance(site, CallExpr) or not isinstance(site.callee, AttrAccess)
            or site.callee.attr != miss.member or receiver.instance_id != miss.receiver_id
            or evaluator.workspace.instances.get(miss.receiver_id) is not receiver):
        return Discovery("Needs_Context")
    scope_result = RelationScope(evaluator, env, receiver, site, miss).run()
    dict_index = getattr(evaluator, "dictionary_index", None)
    if dict_index is None:
        return scope_result
    loaded_names = tuple(evaluator.workspace.modules.keys())
    raw_hits = dict_index.find_candidates_for_missing_relation(
        member=miss.member,
        receiver_type=miss.receiver_type,
        exclude_modules=loaded_names,
        top_k=5,
    )
    if not raw_hits:
        return scope_result
    dict_candidates = tuple(
        DictionaryCandidate(
            name=h["name"],
            version=h["version"],
            symbol=h["symbol"],
            kind=h["kind"],
            signature=h["signature"],
            import_statement=h["import_statement"],
            requires=tuple(h.get("requires") or ()),
            score=float(h.get("score") or 0.0),
            reason=str(h.get("reason") or ""),
        )
        for h in raw_hits
    )
    return Discovery(
        status=scope_result.status,
        suggestions=scope_result.suggestions,
        dictionary_candidates=dict_candidates,
    )
