"""General-purpose invariant, contract, conservation, relational, temporal, and uncertain rule engine.

Integrates directly with Uypocessor's evaluator, transactions, snapshots, and
workspace so world designers can declare fundamental rules once and have them
enforced automatically across every transaction commit, operation, generated
relation, and indirect object reference.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any, Callable, Mapping, Sequence, TYPE_CHECKING

if TYPE_CHECKING:
    from .evaluator import UypoEvaluator, UypoInstance, UypoStall, WorkspaceState

RULE_KINDS = (
    "Invariant",
    "Precondition",
    "Postcondition",
    "Conservation",
    "Relational",
    "Temporal",
    "Uncertain",
)

CONSERVATION_MODES = ("Preserve", "Exact", "At_Most", "At_Least")
UNCERTAIN_MODES = ("Must_Hold", "May_Hold", "Conservative")


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _extract_interval(val: Any) -> tuple[float, float] | None:
    """Extract (low, high) numeric bounds from Number, UypoApprox, UypoBand, or (low, high) pair."""
    if _is_number(val):
        f = float(val)
        return (f, f)
    # Duck-type UypoApprox / UypoBand to avoid circular imports
    if hasattr(val, "low") and hasattr(val, "high") and _is_number(val.low) and _is_number(val.high):
        lo, hi = float(val.low), float(val.high)
        return (min(lo, hi), max(lo, hi))
    if isinstance(val, (tuple, list)) and len(val) == 2 and _is_number(val[0]) and _is_number(val[1]):
        lo, hi = float(val[0]), float(val[1])
        return (min(lo, hi), max(lo, hi))
    if isinstance(val, dict) and "Low" in val and "High" in val:
        lo, hi = float(val["Low"]), float(val["High"])
        return (min(lo, hi), max(lo, hi))
    return None


def evaluate_uncertain_interval(
    left: tuple[float, float],
    operator: str,
    right: tuple[float, float],
    *,
    mode: str = "Must_Hold",
    margin: float = 0.0,
) -> dict[str, Any]:
    """Three-valued interval comparison under Must_Hold, May_Hold, or Conservative semantics."""
    if mode not in UNCERTAIN_MODES:
        raise ValueError(f"Unsupported uncertain mode: {mode!r}")
    l_lo, l_hi = left
    r_lo, r_hi = right
    eff_margin = float(margin) if mode == "Conservative" else float(margin)

    if operator == ">=":
        must_ok = l_lo >= (r_hi + eff_margin)
        may_ok = l_hi >= r_lo
    elif operator == ">":
        must_ok = l_lo > (r_hi + eff_margin)
        may_ok = l_hi > r_lo
    elif operator == "<=":
        must_ok = l_hi <= (r_lo - eff_margin)
        may_ok = l_lo <= r_hi
    elif operator == "<":
        must_ok = l_hi < (r_lo - eff_margin)
        may_ok = l_lo < r_hi
    elif operator == "==":
        must_ok = (l_lo == l_hi == r_lo == r_hi)
        may_ok = not (l_hi < r_lo or r_hi < l_lo)
    elif operator == "in_band":
        must_ok = (r_lo + eff_margin <= l_lo) and (l_hi <= r_hi - eff_margin)
        may_ok = not (l_hi < r_lo or r_hi < l_lo)
    else:
        raise ValueError(f"Unsupported uncertain operator: {operator!r}")

    satisfied = may_ok if mode == "May_Hold" else must_ok
    if must_ok:
        status = "Necessarily_True"
    elif may_ok:
        status = "Uncertain_Possible"
    else:
        status = "Necessarily_False"

    return {
        "satisfied": satisfied,
        "status": status,
        "must_hold": must_ok,
        "may_hold": may_ok,
        "mode": mode,
        "operator": operator,
        "margin": eff_margin,
        "left": {"low": l_lo, "high": l_hi},
        "right": {"low": r_lo, "high": r_hi},
    }


@dataclass(frozen=True)
class InvariantViolation:
    """Structured explanation of a violated invariant, contract, or constraint."""

    rule_name: str
    kind: str
    expected: str
    observed: Any
    relevant_objects: tuple[dict[str, Any], ...] = ()
    operation: str = ""
    message: str = ""
    uncertainty: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rule": self.rule_name,
            "kind": self.kind,
            "expected": self.expected,
            "observed": self.observed,
            "relevant_objects": list(self.relevant_objects),
            "message": self.message or self._default_message(),
        }
        if self.operation:
            out["operation"] = self.operation
        if self.uncertainty is not None:
            out["uncertainty"] = dict(self.uncertainty)
        return out

    def _default_message(self) -> str:
        msg = f"{self.kind} '{self.rule_name}' violated: expected [{self.expected}], observed [{self.observed}]"
        if self.operation:
            msg += f" during {self.operation}"
        return msg


@dataclass
class InvariantRule:
    """Runtime representation of any of the 7 supported rule classes."""

    name: str
    kind: str
    expected: str = ""
    description: str = ""
    protected: bool = True
    enabled: bool = True

    # Predicate-based rules (Invariant, Precondition, Postcondition, Relational, Temporal, Uncertain)
    check: Any = None  # UypoLogic, FunctionDef, or Python callable
    scope_type: str | None = None
    scope_types: tuple[str, ...] = ()
    operation: str | None = None  # For Precondition / Postcondition

    # Conservation rule configuration
    field_name: str | None = None
    measure: Any = None  # Optional custom UypoLogic / FunctionDef / callable
    conservation_mode: str = "Preserve"
    target: float | None = None
    tolerance: float = 0.0
    filter_fn: Any = None

    # Temporal rule configuration
    id_field: str = "Task_ID"
    start_field: str = "Start"
    end_field: str = "End"
    duration_field: str | None = None
    deadline_field: str | None = None
    clock_field: str | None = None
    resource_field: str | None = None
    precedence: tuple[tuple[Any, ...], ...] = ()
    no_overlap: bool = False

    # Uncertain rule configuration
    left_expr: Any = None
    right_expr: Any = None
    operator: str = ">="
    uncertain_mode: str = "Must_Hold"
    margin: float = 0.0

    def to_summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "expected": self.expected,
            "description": self.description,
            "scope_type": self.scope_type,
            "scope_types": list(self.scope_types),
            "operation": self.operation,
            "protected": self.protected,
            "enabled": self.enabled,
        }


def _describe_instance(inst: UypoInstance, bindings_map: dict[str, list[str]]) -> dict[str, Any]:
    from .evaluator import to_plain_data

    summary_fields: dict[str, Any] = {}
    for k, v in inst.fields.items():
        if isinstance(v, (int, float, bool, str)) or v is None:
            summary_fields[k] = v
        elif hasattr(v, "low") and hasattr(v, "high"):
            summary_fields[k] = {"low": v.low, "high": v.high}
        elif isinstance(v, list):
            summary_fields[k] = f"<List len={len(v)}>"
        else:
            summary_fields[k] = to_plain_data(v)
    return {
        "instance_id": inst.instance_id,
        "structure": inst.struct_def.qualified_name,
        "bindings": bindings_map.get(inst.instance_id, []),
        "fields": summary_fields,
    }


def _binding_names_by_instance(ws: WorkspaceState) -> dict[str, list[str]]:
    from .evaluator import UypoInstance

    mapping: dict[str, list[str]] = {}
    for name, val in ws.root_env.bindings.items():
        if isinstance(val, UypoInstance):
            mapping.setdefault(val.instance_id, []).append(name)
    return mapping


def _matches_type(evaluator: UypoEvaluator, inst: UypoInstance, type_name: str) -> bool:
    return evaluator._check_is_type(inst, type_name)


def _matching_instances(evaluator: UypoEvaluator, type_name: str) -> list[UypoInstance]:
    ws = evaluator.workspace
    out = [
        inst
        for inst in ws.instances.values()
        if _matches_type(evaluator, inst, type_name)
    ]
    out.sort(key=lambda x: x.instance_id)
    return out


class InvariantEngine:
    """Enforces invariants, contracts, conservation, relational, temporal, and uncertain rules."""

    def __init__(self) -> None:
        self._rules: dict[str, InvariantRule] = {}
        self._locked: bool = False
        self._baseline_stack: list[dict[str, Any]] = []
        self._violations_log: list[InvariantViolation] = []

    @property
    def locked(self) -> bool:
        return self._locked

    def lock(self) -> None:
        """Prevent removal or overwriting of registered rules for the remainder of the session."""
        self._locked = True

    def has_active_rules(self) -> bool:
        return any(r.enabled for r in self._rules.values())

    def has_commit_rules(self) -> bool:
        return any(
            r.enabled and r.kind not in ("Precondition", "Postcondition")
            for r in self._rules.values()
        )

    def rules(self) -> list[InvariantRule]:
        return list(self._rules.values())

    def violations(self) -> list[InvariantViolation]:
        return list(self._violations_log)

    def snapshot(self) -> tuple[dict[str, InvariantRule], bool]:
        return (dict(self._rules), self._locked)

    def restore(self, snap: tuple[dict[str, InvariantRule], bool]) -> None:
        rules_copy, locked = snap
        self._rules = dict(rules_copy)
        self._locked = locked

    def register(self, rule: InvariantRule) -> InvariantRule:
        if rule.kind not in RULE_KINDS:
            raise ValueError(f"Unknown invariant rule kind: {rule.kind!r}")
        if self._locked and rule.name in self._rules:
            raise PermissionError(f"Invariant engine is locked; cannot overwrite rule '{rule.name}'.")
        existing = self._rules.get(rule.name)
        if existing is not None and existing.protected:
            raise PermissionError(f"Protected rule '{rule.name}' cannot be silently replaced.")
        self._rules[rule.name] = rule
        return rule

    def remove(self, name: str) -> bool:
        if self._locked:
            raise PermissionError(f"Invariant engine is locked; cannot remove rule '{name}'.")
        rule = self._rules.get(name)
        if rule is None:
            return False
        if rule.protected:
            raise PermissionError(f"Protected rule '{name}' cannot be removed.")
        del self._rules[name]
        return True

    # ------------------------------------------------------------------
    # Baseline Capture (for Conservation Preserve & Temporal Monotonicity)
    # ------------------------------------------------------------------

    def capture_baselines(self, evaluator: UypoEvaluator) -> dict[str, Any]:
        """Capture pre-transaction measurements for conservation and temporal monotonicity rules."""
        baselines: dict[str, Any] = {}
        for rule in self._rules.values():
            if not rule.enabled:
                continue
            if rule.kind == "Conservation" and rule.conservation_mode == "Preserve":
                val, _objs = self._measure_conservation(evaluator, rule)
                if val is not None:
                    baselines[f"cons:{rule.name}"] = val
            elif rule.kind == "Temporal" and rule.clock_field and rule.scope_type:
                clocks: dict[str, float] = {}
                for inst in _matching_instances(evaluator, rule.scope_type):
                    cv = inst.fields.get(rule.clock_field)
                    if _is_number(cv):
                        clocks[inst.instance_id] = float(cv)
                baselines[f"clock:{rule.name}"] = clocks
        return baselines

    def push_baselines(self, evaluator: UypoEvaluator) -> dict[str, Any]:
        base = self.capture_baselines(evaluator)
        self._baseline_stack.append(base)
        return base

    def pop_baselines(self) -> dict[str, Any]:
        return self._baseline_stack.pop() if self._baseline_stack else {}

    def record_registration_baseline(self, evaluator: UypoEvaluator, rule: InvariantRule) -> None:
        """If a Preserve/clock rule is registered mid-transaction, seed active baseline frames."""
        if not self._baseline_stack:
            return
        if rule.kind == "Conservation" and rule.conservation_mode == "Preserve":
            val, _ = self._measure_conservation(evaluator, rule)
            if val is not None:
                for frame in self._baseline_stack:
                    frame.setdefault(f"cons:{rule.name}", val)
        elif rule.kind == "Temporal" and rule.clock_field and rule.scope_type:
            clocks = {
                inst.instance_id: float(inst.fields[rule.clock_field])
                for inst in _matching_instances(evaluator, rule.scope_type)
                if _is_number(inst.fields.get(rule.clock_field))
            }
            for frame in self._baseline_stack:
                frame.setdefault(f"clock:{rule.name}", clocks)

    # ------------------------------------------------------------------
    # Predicate Invocation in Isolated Read-Only Scope
    # ------------------------------------------------------------------

    def _invoke_callable(
        self,
        evaluator: UypoEvaluator,
        fn: Any,
        *,
        pos: Sequence[Any] = (),
        named: Mapping[str, Any] | None = None,
    ) -> Any:
        from .evaluator import Env, FunctionDef, UypoLogic, UypoStall, _StallSignal

        if callable(fn):
            return fn(evaluator, dict(named or {}), list(pos))

        evaluator._push_effect_frame(("Read",), (), "InvariantEngine")
        prev_checking = getattr(evaluator, "_checking_invariants", False)
        evaluator._checking_invariants = True
        try:
            if isinstance(fn, UypoLogic):
                run_env = Env(parent=fn.env, label="invariant_check", frame_depth=evaluator._current_frame_id())
                if named:
                    for k, v in named.items():
                        run_env.declare(k, v)
                if "It" not in (named or {}) and pos:
                    run_env.declare("It", pos[0])
                prev_res = evaluator.resolver
                try:
                    evaluator.resolver = prev_res.within(fn.resolver)
                    return evaluator._eval_block(fn.block, run_env, new_scope=False)
                finally:
                    evaluator.resolver = prev_res
            if isinstance(fn, FunctionDef):
                return evaluator._call_function_def(fn, list(pos), dict(named or {}))
            return UypoStall("Invalid_Invariant_Callable", "InvariantEngine", f"Unsupported predicate: {type(fn).__name__}")
        except _StallSignal as sig:
            return sig.stall
        finally:
            evaluator._checking_invariants = prev_checking
            evaluator._pop_effect_frame()

    # ------------------------------------------------------------------
    # Preconditions & Postconditions
    # ------------------------------------------------------------------

    def matching_operation_rules(self, kind: str, op_names: Sequence[str]) -> list[InvariantRule]:
        candidates = set(op_names) | {"*"}
        return [
            r for r in self._rules.values()
            if r.enabled and r.kind == kind and r.operation in candidates
        ]

    def check_preconditions(
        self,
        evaluator: UypoEvaluator,
        op_names: Sequence[str],
        *,
        receiver: Any = None,
        pos_args: Sequence[Any] = (),
        named_args: Mapping[str, Any] | None = None,
        bound_params: Mapping[str, Any] | None = None,
    ) -> InvariantViolation | None:
        rules = self.matching_operation_rules("Precondition", op_names)
        if not rules:
            return None
        from .evaluator import UypoInstance, UypoRecord, UypoStall, to_plain_data

        op_label = op_names[0] if op_names else ""
        bmap = _binding_names_by_instance(evaluator.workspace)
        rel_objs = (_describe_instance(receiver, bmap),) if isinstance(receiver, UypoInstance) else ()
        call_ctx: dict[str, Any] = {
            "Args": list(pos_args),
            "Named": UypoRecord(dict(named_args or {})),
            "Operation": op_label,
        }
        if receiver is not None:
            call_ctx["Self"] = receiver
            call_ctx["It"] = receiver
        if bound_params:
            call_ctx.update(bound_params)

        for rule in rules:
            res = self._invoke_callable(evaluator, rule.check, pos=pos_args, named=call_ctx)
            if res is True:
                continue
            observed = res.to_plain() if isinstance(res, UypoStall) else to_plain_data(res)
            viol = InvariantViolation(
                rule_name=rule.name,
                kind="Precondition",
                expected=rule.expected or f"Precondition '{rule.name}' must hold",
                observed=observed,
                relevant_objects=rel_objs,
                operation=op_label,
                message=f"Precondition '{rule.name}' failed before {op_label}: expected [{rule.expected}], observed [{observed}]",
            )
            self._violations_log.append(viol)
            return viol
        return None

    def check_postconditions(
        self,
        evaluator: UypoEvaluator,
        op_names: Sequence[str],
        *,
        receiver: Any = None,
        before_fields: Mapping[str, Any] | None = None,
        result: Any = None,
        pos_args: Sequence[Any] = (),
        named_args: Mapping[str, Any] | None = None,
        bound_params: Mapping[str, Any] | None = None,
    ) -> InvariantViolation | None:
        rules = self.matching_operation_rules("Postcondition", op_names)
        if not rules:
            return None
        from .evaluator import UypoInstance, UypoRecord, UypoStall, to_plain_data

        op_label = op_names[0] if op_names else ""
        bmap = _binding_names_by_instance(evaluator.workspace)
        rel_objs = (_describe_instance(receiver, bmap),) if isinstance(receiver, UypoInstance) else ()
        call_ctx: dict[str, Any] = {
            "Args": list(pos_args),
            "Named": UypoRecord(dict(named_args or {})),
            "Result": result,
            "Before": UypoRecord(dict(before_fields or {})),
            "Operation": op_label,
        }
        if receiver is not None:
            call_ctx["Self"] = receiver
            call_ctx["It"] = receiver
        if bound_params:
            call_ctx.update(bound_params)

        for rule in rules:
            res = self._invoke_callable(evaluator, rule.check, pos=(result,), named=call_ctx)
            if res is True:
                continue
            observed = res.to_plain() if isinstance(res, UypoStall) else to_plain_data(res)
            viol = InvariantViolation(
                rule_name=rule.name,
                kind="Postcondition",
                expected=rule.expected or f"Postcondition '{rule.name}' must hold",
                observed=observed,
                relevant_objects=rel_objs,
                operation=op_label,
                message=f"Postcondition '{rule.name}' failed after {op_label}: expected [{rule.expected}], observed [{observed}]",
            )
            self._violations_log.append(viol)
            return viol
        return None

    # ------------------------------------------------------------------
    # Commit-Time Checks (Invariant, Conservation, Relational, Temporal, Uncertain)
    # ------------------------------------------------------------------

    def check_commit_invariants(
        self,
        evaluator: UypoEvaluator,
        *,
        baselines: Mapping[str, Any] | None = None,
        operation: str = "Commit",
    ) -> list[InvariantViolation]:
        """Evaluate every enabled commit-time rule; returns all detected violations."""
        active_baselines = baselines if baselines is not None else (
            self._baseline_stack[-1] if self._baseline_stack else {}
        )
        violations: list[InvariantViolation] = []
        bmap = _binding_names_by_instance(evaluator.workspace)

        for rule in self._rules.values():
            if not rule.enabled or rule.kind in ("Precondition", "Postcondition"):
                continue
            if rule.kind == "Invariant":
                v = self._check_state_invariant(evaluator, rule, bmap, operation)
            elif rule.kind == "Conservation":
                v = self._check_conservation(evaluator, rule, active_baselines, bmap, operation)
            elif rule.kind == "Relational":
                v = self._check_relational(evaluator, rule, bmap, operation)
            elif rule.kind == "Temporal":
                v = self._check_temporal(evaluator, rule, active_baselines, bmap, operation)
            elif rule.kind == "Uncertain":
                v = self._check_uncertain(evaluator, rule, bmap, operation)
            else:
                v = None
            if v is not None:
                violations.append(v)
                self._violations_log.append(v)
        return violations

    def _check_state_invariant(
        self,
        evaluator: UypoEvaluator,
        rule: InvariantRule,
        bmap: dict[str, list[str]],
        operation: str,
    ) -> InvariantViolation | None:
        from .evaluator import UypoProductiveStall, UypoStall, to_plain_data

        if rule.scope_type:
            for inst in _matching_instances(evaluator, rule.scope_type):
                res = self._invoke_callable(evaluator, rule.check, pos=(inst,), named={"It": inst, "Self": inst})
                if res is True:
                    continue
                observed = (
                    res.to_plain()
                    if isinstance(res, (UypoStall, UypoProductiveStall))
                    else to_plain_data(res)
                )
                return InvariantViolation(
                    rule_name=rule.name,
                    kind="Invariant",
                    expected=rule.expected or f"Invariant '{rule.name}' on {rule.scope_type}",
                    observed=observed,
                    relevant_objects=(_describe_instance(inst, bmap),),
                    operation=operation,
                    message=(
                        f"Invariant '{rule.name}' violated on {inst.struct_def.qualified_name}"
                        f"({inst.instance_id}): expected [{rule.expected}], observed [{observed}]"
                    ),
                )
            return None

        res = self._invoke_callable(
            evaluator,
            rule.check,
            pos=(evaluator.workspace,),
            named={"It": evaluator.workspace, "Workspace": evaluator.workspace},
        )
        if res is True:
            return None
        observed = (
            res.to_plain()
            if isinstance(res, (UypoStall, UypoProductiveStall))
            else to_plain_data(res)
        )
        return InvariantViolation(
            rule_name=rule.name,
            kind="Invariant",
            expected=rule.expected or f"Global invariant '{rule.name}'",
            observed=observed,
            relevant_objects=tuple(
                _describe_instance(inst, bmap) for inst in sorted(evaluator.workspace.instances.values(), key=lambda i: i.instance_id)[:8]
            ),
            operation=operation,
            message=f"Invariant '{rule.name}' violated: expected [{rule.expected}], observed [{observed}]",
        )

    def _measure_conservation(
        self,
        evaluator: UypoEvaluator,
        rule: InvariantRule,
    ) -> tuple[float | None, list[dict[str, Any]]]:
        bmap = _binding_names_by_instance(evaluator.workspace)
        if rule.measure is not None:
            res = self._invoke_callable(
                evaluator,
                rule.measure,
                pos=(evaluator.workspace,),
                named={"It": evaluator.workspace, "Workspace": evaluator.workspace},
            )
            objs = (
                [_describe_instance(i, bmap) for i in _matching_instances(evaluator, rule.scope_type)]
                if rule.scope_type
                else []
            )
            return (float(res) if _is_number(res) else None), objs

        if not rule.scope_type or not rule.field_name:
            return None, []

        total = 0.0
        objs: list[dict[str, Any]] = []
        for inst in _matching_instances(evaluator, rule.scope_type):
            if rule.filter_fn is not None:
                keep = self._invoke_callable(evaluator, rule.filter_fn, pos=(inst,), named={"It": inst, "Self": inst})
                if keep is not True:
                    continue
            val = inst.fields.get(rule.field_name)
            if not _is_number(val):
                return None, [_describe_instance(inst, bmap)]
            total += float(val)
            desc = _describe_instance(inst, bmap)
            desc["measured_value"] = float(val)
            objs.append(desc)
        return total, objs

    def _check_conservation(
        self,
        evaluator: UypoEvaluator,
        rule: InvariantRule,
        baselines: Mapping[str, Any],
        bmap: dict[str, list[str]],
        operation: str,
    ) -> InvariantViolation | None:
        observed, objs = self._measure_conservation(evaluator, rule)
        if observed is None:
            return InvariantViolation(
                rule_name=rule.name,
                kind="Conservation",
                expected=rule.expected or f"Conserved numeric measure for '{rule.name}'",
                observed="Non-numeric or stalled measure",
                relevant_objects=tuple(objs),
                operation=operation,
                message=f"Conservation '{rule.name}' could not be measured as a finite number.",
            )

        mode = rule.conservation_mode
        tol = float(rule.tolerance)
        if mode == "Preserve":
            key = f"cons:{rule.name}"
            if key not in baselines:
                return None
            target = float(baselines[key])
            ok = abs(observed - target) <= tol
            exp_text = rule.expected or f"Conserved total == {target} (tol {tol})"
        elif mode == "Exact":
            target = float(rule.target if rule.target is not None else 0.0)
            ok = abs(observed - target) <= tol
            exp_text = rule.expected or f"Total == {target} (tol {tol})"
        elif mode == "At_Most":
            target = float(rule.target if rule.target is not None else 0.0)
            ok = observed <= target + tol
            exp_text = rule.expected or f"Total <= {target} (tol {tol})"
        elif mode == "At_Least":
            target = float(rule.target if rule.target is not None else 0.0)
            ok = observed >= target - tol
            exp_text = rule.expected or f"Total >= {target} (tol {tol})"
        else:
            ok = False
            target = 0.0
            exp_text = f"Valid conservation mode (got {mode})"

        if ok:
            return None

        return InvariantViolation(
            rule_name=rule.name,
            kind="Conservation",
            expected=exp_text,
            observed={"total": observed, "expected_target": target, "delta": observed - target},
            relevant_objects=tuple(objs),
            operation=operation,
            message=(
                f"Conservation '{rule.name}' violated: expected [{exp_text}], "
                f"observed total={observed} (delta={observed - target:+.4g})"
            ),
        )

    def _check_relational(
        self,
        evaluator: UypoEvaluator,
        rule: InvariantRule,
        bmap: dict[str, list[str]],
        operation: str,
    ) -> InvariantViolation | None:
        from .evaluator import UypoProductiveStall, UypoStall, to_plain_data

        # Collect instances across all declared scope_types
        scoped_objs: list[dict[str, Any]] = []
        scoped_insts: list[UypoInstance] = []
        for stype in rule.scope_types:
            for inst in _matching_instances(evaluator, stype):
                scoped_insts.append(inst)
                scoped_objs.append(_describe_instance(inst, bmap))

        named_ctx: dict[str, Any] = {
            "Workspace": evaluator.workspace,
            "Objects": scoped_insts,
            "It": scoped_insts if scoped_insts else evaluator.workspace,
        }
        if len(scoped_insts) == 1:
            named_ctx["Target"] = scoped_insts[0]

        res = self._invoke_callable(evaluator, rule.check, pos=(named_ctx["It"],), named=named_ctx)
        if res is True:
            return None

        observed = (
            res.to_plain()
            if isinstance(res, (UypoStall, UypoProductiveStall))
            else to_plain_data(res)
        )
        return InvariantViolation(
            rule_name=rule.name,
            kind="Relational",
            expected=rule.expected or f"Relational constraint '{rule.name}'",
            observed=observed,
            relevant_objects=tuple(scoped_objs),
            operation=operation,
            message=f"Relational constraint '{rule.name}' violated: expected [{rule.expected}], observed [{observed}]",
        )

    def _check_temporal(
        self,
        evaluator: UypoEvaluator,
        rule: InvariantRule,
        baselines: Mapping[str, Any],
        bmap: dict[str, list[str]],
        operation: str,
    ) -> InvariantViolation | None:
        from .evaluator import UypoStall, to_plain_data

        # Optional custom temporal predicate
        if rule.check is not None:
            res = self._invoke_callable(
                evaluator,
                rule.check,
                pos=(evaluator.workspace,),
                named={"Workspace": evaluator.workspace, "It": evaluator.workspace},
            )
            if res is not True:
                observed = res.to_plain() if isinstance(res, UypoStall) else to_plain_data(res)
                return InvariantViolation(
                    rule_name=rule.name,
                    kind="Temporal",
                    expected=rule.expected or f"Temporal constraint '{rule.name}'",
                    observed=observed,
                    operation=operation,
                    message=f"Temporal constraint '{rule.name}' violated: expected [{rule.expected}], observed [{observed}]",
                )
            return None

        if not rule.scope_type:
            return None

        insts = _matching_instances(evaluator, rule.scope_type)

        # 1. Monotonic clock check
        if rule.clock_field:
            prev_clocks = baselines.get(f"clock:{rule.name}", {})
            for inst in insts:
                now_val = inst.fields.get(rule.clock_field)
                if not _is_number(now_val) or float(now_val) < 0:
                    return InvariantViolation(
                        rule_name=rule.name,
                        kind="Temporal",
                        expected=f"{rule.clock_field} must be a non-negative Number",
                        observed=now_val,
                        relevant_objects=(_describe_instance(inst, bmap),),
                        operation=operation,
                    )
                if inst.instance_id in prev_clocks and float(now_val) < prev_clocks[inst.instance_id]:
                    return InvariantViolation(
                        rule_name=rule.name,
                        kind="Temporal",
                        expected=f"Monotonic clock: {rule.clock_field} >= {prev_clocks[inst.instance_id]}",
                        observed=float(now_val),
                        relevant_objects=(_describe_instance(inst, bmap),),
                        operation=operation,
                        message=(
                            f"Temporal monotonicity violated on {rule.name}: "
                            f"{rule.clock_field} moved backward from {prev_clocks[inst.instance_id]} to {now_val}"
                        ),
                    )
            return None

        # 2. Task interval, duration, deadline, precedence, and no-overlap checks
        by_id: dict[str, tuple[UypoInstance, float, float]] = {}
        intervals: list[tuple[UypoInstance, str, float, float, str]] = []

        for inst in insts:
            tid = str(inst.fields.get(rule.id_field, inst.instance_id))
            s_val = inst.fields.get(rule.start_field)
            if not _is_number(s_val):
                continue
            start = float(s_val)
            if rule.duration_field and rule.duration_field in inst.fields:
                d_val = inst.fields.get(rule.duration_field)
                if not _is_number(d_val) or float(d_val) < 0:
                    return InvariantViolation(
                        rule_name=rule.name,
                        kind="Temporal",
                        expected=f"Non-negative duration ({rule.duration_field} >= 0)",
                        observed={"task": tid, "duration": d_val},
                        relevant_objects=(_describe_instance(inst, bmap),),
                        operation=operation,
                    )
                end = start + float(d_val)
                if rule.end_field in inst.fields and _is_number(inst.fields[rule.end_field]):
                    if abs(float(inst.fields[rule.end_field]) - end) > 1e-9:
                        return InvariantViolation(
                            rule_name=rule.name,
                            kind="Temporal",
                            expected=f"{rule.end_field} == {rule.start_field} + {rule.duration_field}",
                            observed={"task": tid, "start": start, "duration": float(d_val), "end": inst.fields[rule.end_field]},
                            relevant_objects=(_describe_instance(inst, bmap),),
                            operation=operation,
                        )
            else:
                e_val = inst.fields.get(rule.end_field)
                if not _is_number(e_val):
                    continue
                end = float(e_val)
                if end < start:
                    return InvariantViolation(
                        rule_name=rule.name,
                        kind="Temporal",
                        expected=f"{rule.end_field} >= {rule.start_field}",
                        observed={"task": tid, "start": start, "end": end},
                        relevant_objects=(_describe_instance(inst, bmap),),
                        operation=operation,
                    )

            if rule.deadline_field and inst.fields.get(rule.deadline_field) is not None:
                dl = inst.fields.get(rule.deadline_field)
                if _is_number(dl) and end > float(dl):
                    return InvariantViolation(
                        rule_name=rule.name,
                        kind="Temporal",
                        expected=f"Task '{tid}' finishes by deadline {dl}",
                        observed={"task": tid, "start": start, "end": end, "deadline": float(dl)},
                        relevant_objects=(_describe_instance(inst, bmap),),
                        operation=operation,
                        message=f"Deadline violated for '{tid}': ends at {end} > deadline {dl}",
                    )

            by_id[tid] = (inst, start, end)
            res_tag = str(inst.fields.get(rule.resource_field, "__all__")) if rule.resource_field else "__all__"
            intervals.append((inst, tid, start, end, res_tag))

        # Precedence constraints
        for prec in rule.precedence:
            before_id = str(prec[0])
            after_id = str(prec[1])
            min_gap = float(prec[2]) if len(prec) >= 3 else 0.0
            if before_id in by_id and after_id in by_id:
                b_inst, _b_s, b_e = by_id[before_id]
                a_inst, a_s, _a_e = by_id[after_id]
                if b_e + min_gap > a_s:
                    return InvariantViolation(
                        rule_name=rule.name,
                        kind="Temporal",
                        expected=f"'{before_id}' ends (+{min_gap}) <= '{after_id}' starts",
                        observed={"before": before_id, "before_end": b_e, "after": after_id, "after_start": a_s},
                        relevant_objects=(_describe_instance(b_inst, bmap), _describe_instance(a_inst, bmap)),
                        operation=operation,
                        message=(
                            f"Precedence violated: '{before_id}' ends at {b_e} "
                            f"but '{after_id}' starts at {a_s} (min gap {min_gap})"
                        ),
                    )

        # No-overlap exclusivity
        if rule.no_overlap:
            for i in range(len(intervals)):
                inst_a, tid_a, s_a, e_a, res_a = intervals[i]
                for j in range(i + 1, len(intervals)):
                    inst_b, tid_b, s_b, e_b, res_b = intervals[j]
                    if res_a != res_b:
                        continue
                    if s_a < e_b and s_b < e_a:
                        return InvariantViolation(
                            rule_name=rule.name,
                            kind="Temporal",
                            expected=f"Tasks '{tid_a}' and '{tid_b}' must not overlap",
                            observed={
                                "first": {"task": tid_a, "start": s_a, "end": e_a},
                                "second": {"task": tid_b, "start": s_b, "end": e_b},
                            },
                            relevant_objects=(_describe_instance(inst_a, bmap), _describe_instance(inst_b, bmap)),
                            operation=operation,
                            message=(
                                f"Overlap violated: '{tid_a}' [{s_a}, {e_a}] overlaps '{tid_b}' [{s_b}, {e_b}]"
                            ),
                        )
        return None

    def _check_uncertain(
        self,
        evaluator: UypoEvaluator,
        rule: InvariantRule,
        bmap: dict[str, list[str]],
        operation: str,
    ) -> InvariantViolation | None:
        from .evaluator import UypoProductiveStall, UypoStall, to_plain_data

        def _eval_side(expr: Any, inst: Any = None) -> Any:
            if isinstance(expr, str) and inst is not None and expr in inst.fields:
                return inst.fields[expr]
            if callable(expr) or hasattr(expr, "block") or hasattr(expr, "decl"):
                named = {"Workspace": evaluator.workspace}
                if inst is not None:
                    named["It"] = inst
                    named["Self"] = inst
                else:
                    named["It"] = evaluator.workspace
                return self._invoke_callable(evaluator, expr, pos=(named["It"],), named=named)
            return expr

        # Direct predicate returning Boolean or UypoProductiveStall
        if rule.check is not None:
            targets = _matching_instances(evaluator, rule.scope_type) if rule.scope_type else [None]
            for inst in targets:
                named = {"Workspace": evaluator.workspace}
                if inst is not None:
                    named["It"] = inst
                    named["Self"] = inst
                else:
                    named["It"] = evaluator.workspace
                res = self._invoke_callable(evaluator, rule.check, pos=(named["It"],), named=named)
                if res is True:
                    continue
                if isinstance(res, UypoProductiveStall):
                    if rule.uncertain_mode == "May_Hold":
                        continue
                    return InvariantViolation(
                        rule_name=rule.name,
                        kind="Uncertain",
                        expected=rule.expected or f"Uncertain rule '{rule.name}' ({rule.uncertain_mode})",
                        observed=res.to_plain(),
                        relevant_objects=(_describe_instance(inst, bmap),) if inst is not None else (),
                        operation=operation,
                        message=(
                            f"Uncertain rule '{rule.name}' ({rule.uncertain_mode}) failed: "
                            f"interval ambiguity ({res.yield_note})"
                        ),
                        uncertainty={"status": "Uncertain_Possible", "mode": rule.uncertain_mode, "note": res.yield_note},
                    )
                observed = res.to_plain() if isinstance(res, UypoStall) else to_plain_data(res)
                return InvariantViolation(
                    rule_name=rule.name,
                    kind="Uncertain",
                    expected=rule.expected or f"Uncertain rule '{rule.name}' ({rule.uncertain_mode})",
                    observed=observed,
                    relevant_objects=(_describe_instance(inst, bmap),) if inst is not None else (),
                    operation=operation,
                    message=f"Uncertain rule '{rule.name}' violated: expected [{rule.expected}], observed [{observed}]",
                )
            return None

        # Interval comparison mode: left_expr <op> right_expr
        targets = _matching_instances(evaluator, rule.scope_type) if rule.scope_type else [None]
        for inst in targets:
            l_val = _eval_side(rule.left_expr, inst)
            r_val = _eval_side(rule.right_expr, inst)
            l_int = _extract_interval(l_val)
            r_int = _extract_interval(r_val)
            if l_int is None or r_int is None:
                return InvariantViolation(
                    rule_name=rule.name,
                    kind="Uncertain",
                    expected=rule.expected or f"Numeric/Approx/Band operands for '{rule.name}'",
                    observed={"left": to_plain_data(l_val), "right": to_plain_data(r_val)},
                    relevant_objects=(_describe_instance(inst, bmap),) if inst is not None else (),
                    operation=operation,
                )
            ev_res = evaluate_uncertain_interval(
                l_int, rule.operator, r_int, mode=rule.uncertain_mode, margin=rule.margin
            )
            if not ev_res["satisfied"]:
                return InvariantViolation(
                    rule_name=rule.name,
                    kind="Uncertain",
                    expected=rule.expected or f"{rule.left_expr} {rule.operator} {rule.right_expr} ({rule.uncertain_mode})",
                    observed={
                        "left_interval": list(l_int),
                        "right_interval": list(r_int),
                        "status": ev_res["status"],
                    },
                    relevant_objects=(_describe_instance(inst, bmap),) if inst is not None else (),
                    operation=operation,
                    message=(
                        f"Uncertain constraint '{rule.name}' ({rule.uncertain_mode}) violated: "
                        f"left={l_int} {rule.operator} right={r_int} (margin={rule.margin}) -> {ev_res['status']}"
                    ),
                    uncertainty=ev_res,
                )
        return None


def violation_to_stall(violation: InvariantViolation) -> UypoStall:
    """Convert an InvariantViolation into a structured UypoStall carrying the explanation."""
    from .evaluator import UypoStall

    reason = (
        "Precondition_Violation"
        if violation.kind == "Precondition"
        else ("Postcondition_Violation" if violation.kind == "Postcondition" else "Invariant_Violation")
    )
    return UypoStall(
        reason=reason,
        source=f"InvariantEngine:{violation.rule_name}",
        detail=violation.message or json.dumps(violation.to_dict(), sort_keys=True),
        resume_hint=f"Satisfy {violation.kind} '{violation.rule_name}': {violation.expected}",
        violation=violation,
    )
