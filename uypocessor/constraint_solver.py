"""Deterministic general-purpose constraint solver with optional pluggable backend.

Supports finite-domain variables, linear/conservation constraints, comparisons,
all-different, relational predicates, temporal scheduling (precedence, deadlines,
non-overlap), uncertain interval constraints (Must_Hold / May_Hold / Conservative),
linear objective optimization, and invariant-preserving action synthesis.

Zero external dependencies are required for full deterministic operation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Callable, Mapping, Protocol, Sequence

from .invariant_engine import UNCERTAIN_MODES, _is_number, evaluate_uncertain_interval


# ----------------------------------------------------------------------
# Problem Specification Data Types
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class DomainVar:
    """Decision variable with a deterministic finite domain."""

    name: str
    values: tuple[Any, ...]

    @classmethod
    def int_range(cls, name: str, low: int, high: int, step: int = 1) -> DomainVar:
        if step <= 0:
            raise ValueError(f"Step must be positive for variable {name!r}.")
        if low > high:
            raise ValueError(f"Empty range [{low}..{high}] for variable {name!r}.")
        return cls(name=name, values=tuple(range(int(low), int(high) + 1, int(step))))

    @classmethod
    def choices(cls, name: str, values: Sequence[Any]) -> DomainVar:
        vals = tuple(values)
        if not vals:
            raise ValueError(f"Empty domain for variable {name!r}.")
        return cls(name=name, values=vals)


@dataclass(frozen=True)
class LinearConstraint:
    """Algebraic linear constraint: sum(coeff * var) <op> rhs."""

    name: str
    terms: Mapping[str, float]
    operator: str  # "==", "!=", "<=", "<", ">=", ">"
    rhs: float
    detail: str = ""

    @property
    def vars(self) -> tuple[str, ...]:
        return tuple(self.terms.keys())


@dataclass(frozen=True)
class ComparisonConstraint:
    """Binary comparison: left_var <op> right_var + offset."""

    name: str
    left_var: str
    operator: str
    right_var: str
    offset: float = 0.0
    detail: str = ""

    @property
    def vars(self) -> tuple[str, ...]:
        return (self.left_var, self.right_var)


@dataclass(frozen=True)
class AllDifferentConstraint:
    """All listed variables must take pairwise distinct values."""

    name: str
    vars: tuple[str, ...]
    detail: str = ""


@dataclass(frozen=True)
class RelationalConstraint:
    """General deterministic relational predicate over a subset of variables."""

    name: str
    vars: tuple[str, ...]
    predicate: Callable[[Mapping[str, Any]], bool]
    detail: str = ""


@dataclass(frozen=True)
class TemporalBeforeConstraint:
    """Precedence constraint: first_var + first_dur + min_gap <= second_var."""

    name: str
    first_var: str
    first_dur: float
    second_var: str
    min_gap: float = 0.0
    detail: str = ""

    @property
    def vars(self) -> tuple[str, ...]:
        return (self.first_var, self.second_var)


@dataclass(frozen=True)
class TemporalDeadlineConstraint:
    """Deadline constraint: task_var + duration <= deadline."""

    name: str
    task_var: str
    duration: float
    deadline: float
    detail: str = ""

    @property
    def vars(self) -> tuple[str, ...]:
        return (self.task_var,)


@dataclass(frozen=True)
class TemporalNoOverlapConstraint:
    """Disjunctive non-overlap: first ends <= second starts OR second ends <= first starts."""

    name: str
    first_var: str
    first_dur: float
    second_var: str
    second_dur: float
    detail: str = ""

    @property
    def vars(self) -> tuple[str, ...]:
        return (self.first_var, self.second_var)


@dataclass(frozen=True)
class UncertainBoundConstraint:
    """Constraint comparing a variable against an uncertain interval [bound_low, bound_high]."""

    name: str
    var_name: str
    operator: str  # ">=", "<=", ">", "<"
    bound_low: float
    bound_high: float
    mode: str = "Must_Hold"
    margin: float = 0.0
    detail: str = ""

    @property
    def vars(self) -> tuple[str, ...]:
        return (self.var_name,)


@dataclass(frozen=True)
class ObjectiveSpec:
    """Optional linear objective to minimize or maximize."""

    sense: str  # "Minimize" | "Maximize"
    terms: Mapping[str, float]


@dataclass(frozen=True)
class ConstraintProblemSpec:
    """Complete deterministic constraint satisfaction / optimization problem."""

    name: str
    variables: tuple[DomainVar, ...]
    constraints: tuple[Any, ...] = ()
    objective: ObjectiveSpec | None = None
    max_solutions: int = 1
    max_nodes: int = 50_000


@dataclass(frozen=True)
class SolverResult:
    """Structured result returned by any constraint solver backend."""

    status: str  # "Satisfiable" | "Optimal" | "Unsatisfiable" | "Budget_Exceeded"
    backend: str = "deterministic"
    assignment: dict[str, Any] | None = None
    solutions: tuple[dict[str, Any], ...] = ()
    objective_value: float | None = None
    unsat_constraints: tuple[str, ...] = ()
    nodes_explored: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "backend": self.backend,
            "assignment": dict(self.assignment) if self.assignment is not None else None,
            "solutions": [dict(s) for s in self.solutions],
            "objective_value": self.objective_value,
            "unsat_constraints": list(self.unsat_constraints),
            "nodes_explored": self.nodes_explored,
        }


# ----------------------------------------------------------------------
# Pluggable Backend Registry
# ----------------------------------------------------------------------


class SolverBackend(Protocol):
    name: str

    def solve(self, problem: ConstraintProblemSpec) -> SolverResult:
        ...


_BACKENDS: dict[str, SolverBackend] = {}


def register_solver_backend(name: str, backend: SolverBackend) -> None:
    _BACKENDS[name.strip().lower()] = backend


def get_solver_backend(name: str = "deterministic") -> SolverBackend:
    key = name.strip().lower()
    if key not in _BACKENDS:
        raise ValueError(f"Unknown constraint solver backend: {name!r}. Registered: {sorted(_BACKENDS)}")
    return _BACKENDS[key]


def list_solver_backends() -> list[str]:
    return sorted(_BACKENDS.keys())


# ----------------------------------------------------------------------
# Built-In Pure-Python Deterministic Solver (Backtracking + Propagation)
# ----------------------------------------------------------------------


def _compare(left: float, op: str, right: float) -> bool:
    if op == "==":
        return abs(left - right) <= 1e-9
    if op == "!=":
        return abs(left - right) > 1e-9
    if op == "<=":
        return left <= right + 1e-9
    if op == "<":
        return left < right - 1e-9
    if op == ">=":
        return left >= right - 1e-9
    if op == ">":
        return left > right + 1e-9
    raise ValueError(f"Unsupported comparison operator: {op!r}")


def _linear_bounds_feasible(
    con: LinearConstraint,
    assignment: Mapping[str, Any],
    domains: Mapping[str, list[Any]],
) -> bool:
    """Fast interval-bound feasibility check for partial assignments on linear constraints."""
    min_sum = 0.0
    max_sum = 0.0
    all_assigned = True
    for vname, coeff in con.terms.items():
        if vname in assignment:
            val = float(assignment[vname]) * float(coeff)
            min_sum += val
            max_sum += val
        else:
            all_assigned = False
            dom = domains[vname]
            if not dom:
                return False
            c = float(coeff)
            lo = float(dom[0]) * c
            hi = float(dom[-1]) * c
            min_sum += min(lo, hi)
            max_sum += max(lo, hi)

    if all_assigned:
        return _compare(min_sum, con.operator, con.rhs)

    op = con.operator
    rhs = float(con.rhs)
    if op == "<=":
        return min_sum <= rhs + 1e-9
    if op == "<":
        return min_sum < rhs - 1e-9
    if op == ">=":
        return max_sum >= rhs - 1e-9
    if op == ">":
        return max_sum > rhs + 1e-9
    if op == "==":
        return min_sum <= rhs + 1e-9 and max_sum >= rhs - 1e-9
    return True


def _check_constraint(
    con: Any,
    assignment: Mapping[str, Any],
    domains: Mapping[str, list[Any]],
) -> bool:
    if isinstance(con, LinearConstraint):
        return _linear_bounds_feasible(con, assignment, domains)

    if isinstance(con, UncertainBoundConstraint):
        if con.var_name not in assignment:
            return True
        val = float(assignment[con.var_name])
        ev = evaluate_uncertain_interval(
            (val, val),
            con.operator,
            (con.bound_low, con.bound_high),
            mode=con.mode,
            margin=con.margin,
        )
        return bool(ev["satisfied"])

    if isinstance(con, TemporalDeadlineConstraint):
        if con.task_var not in assignment:
            return True
        return float(assignment[con.task_var]) + float(con.duration) <= float(con.deadline) + 1e-9

    if isinstance(con, TemporalBeforeConstraint):
        if con.first_var in assignment and con.second_var in assignment:
            return (
                float(assignment[con.first_var]) + float(con.first_dur) + float(con.min_gap)
                <= float(assignment[con.second_var]) + 1e-9
            )
        if con.first_var in assignment:
            need = float(assignment[con.first_var]) + float(con.first_dur) + float(con.min_gap)
            dom_b = domains[con.second_var]
            return bool(dom_b) and float(dom_b[-1]) >= need - 1e-9
        if con.second_var in assignment:
            limit = float(assignment[con.second_var]) - float(con.first_dur) - float(con.min_gap)
            dom_a = domains[con.first_var]
            return bool(dom_a) and float(dom_a[0]) <= limit + 1e-9
        return True

    if isinstance(con, TemporalNoOverlapConstraint):
        if con.first_var in assignment and con.second_var in assignment:
            s1 = float(assignment[con.first_var])
            s2 = float(assignment[con.second_var])
            return (s1 + con.first_dur <= s2 + 1e-9) or (s2 + con.second_dur <= s1 + 1e-9)
        return True

    if isinstance(con, ComparisonConstraint):
        if con.left_var in assignment and con.right_var in assignment:
            return _compare(float(assignment[con.left_var]), con.operator, float(assignment[con.right_var]) + con.offset)
        return True

    if isinstance(con, AllDifferentConstraint):
        seen: list[Any] = []
        for v in con.vars:
            if v in assignment:
                val = assignment[v]
                if val in seen:
                    return False
                seen.append(val)
        return True

    if isinstance(con, RelationalConstraint):
        if all(v in assignment for v in con.vars):
            return bool(con.predicate(assignment))
        return True

    raise ValueError(f"Unsupported constraint type: {type(con).__name__}")


def _objective_value(obj: ObjectiveSpec, assignment: Mapping[str, Any]) -> float:
    return sum(float(assignment[v]) * float(c) for v, c in obj.terms.items())


def _objective_bound(obj: ObjectiveSpec, assignment: Mapping[str, Any], domains: Mapping[str, list[Any]]) -> float:
    """Optimistic bound on objective value given current partial assignment (for branch-and-bound)."""
    total = 0.0
    for vname, coeff in obj.terms.items():
        c = float(coeff)
        if vname in assignment:
            total += float(assignment[vname]) * c
        else:
            dom = domains[vname]
            lo = float(dom[0]) * c
            hi = float(dom[-1]) * c
            total += min(lo, hi) if obj.sense == "Minimize" else max(lo, hi)
    return total


class DeterministicConstraintSolver:
    """Zero-dependency deterministic CSP + branch-and-bound optimizer."""

    name = "deterministic"

    def solve(self, problem: ConstraintProblemSpec) -> SolverResult:
        domains: dict[str, list[Any]] = {
            v.name: list(v.values) for v in problem.variables
        }
        var_names = [v.name for v in problem.variables]
        unsat: list[str] = []

        # Validate constraint variable references
        var_set = set(var_names)
        for con in problem.constraints:
            for vn in con.vars:
                if vn not in var_set:
                    raise ValueError(f"Constraint '{con.name}' references unknown variable '{vn}'.")

        # Phase 1: Unary node consistency & temporal precedence domain tightening
        for con in problem.constraints:
            if isinstance(con, TemporalDeadlineConstraint):
                before_len = len(domains[con.task_var])
                domains[con.task_var] = [
                    x for x in domains[con.task_var]
                    if float(x) + float(con.duration) <= float(con.deadline) + 1e-9
                ]
                if before_len and not domains[con.task_var]:
                    unsat.append(con.name)
            elif isinstance(con, UncertainBoundConstraint):
                before_len = len(domains[con.var_name])
                domains[con.var_name] = [
                    x for x in domains[con.var_name]
                    if evaluate_uncertain_interval(
                        (float(x), float(x)),
                        con.operator,
                        (con.bound_low, con.bound_high),
                        mode=con.mode,
                        margin=con.margin,
                    )["satisfied"]
                ]
                if before_len and not domains[con.var_name]:
                    unsat.append(con.name)
            elif isinstance(con, LinearConstraint) and len(con.terms) == 1:
                vname, coeff = next(iter(con.terms.items()))
                before_len = len(domains[vname])
                domains[vname] = [
                    x for x in domains[vname]
                    if _compare(float(x) * float(coeff), con.operator, con.rhs)
                ]
                if before_len and not domains[vname]:
                    unsat.append(con.name)

        # Iterative bound propagation for temporal precedence constraints
        changed = True
        while changed and not unsat:
            changed = False
            for con in problem.constraints:
                if isinstance(con, TemporalBeforeConstraint):
                    da = domains[con.first_var]
                    db = domains[con.second_var]
                    if not da or not db:
                        unsat.append(con.name)
                        break
                    min_b = float(da[0]) + float(con.first_dur) + float(con.min_gap)
                    max_a = float(db[-1]) - float(con.first_dur) - float(con.min_gap)
                    new_db = [x for x in db if float(x) >= min_b - 1e-9]
                    new_da = [x for x in da if float(x) <= max_a + 1e-9]
                    if len(new_db) != len(db) or len(new_da) != len(da):
                        domains[con.second_var] = new_db
                        domains[con.first_var] = new_da
                        changed = True
                        if not new_db or not new_da:
                            unsat.append(con.name)
                            break

        if unsat or any(not d for d in domains.values()):
            return SolverResult(
                status="Unsatisfiable",
                backend=self.name,
                unsat_constraints=tuple(dict.fromkeys(unsat)),
                nodes_explored=0,
            )

        # Index constraints by involved variable for fast incremental checking
        by_var: dict[str, list[Any]] = {v: [] for v in var_names}
        for con in problem.constraints:
            for vn in con.vars:
                by_var[vn].append(con)

        solutions: list[dict[str, Any]] = []
        best_assignment: dict[str, Any] | None = None
        best_obj: float | None = None
        nodes = 0
        budget_hit = False
        failed_counts: dict[str, int] = {}

        objective = problem.objective
        want_optimal = objective is not None
        max_solutions = max(1, int(problem.max_solutions))
        max_nodes = max(1, int(problem.max_nodes))

        def pick_next_var(assigned: dict[str, Any]) -> str | None:
            best_v: str | None = None
            best_key: tuple[int, int, str] | None = None
            for vn in var_names:
                if vn in assigned:
                    continue
                # MRV (fewest domain values), tie-broken by highest constraint degree, then name
                key = (len(domains[vn]), -len(by_var[vn]), vn)
                if best_key is None or key < best_key:
                    best_key = key
                    best_v = vn
            return best_v

        def backtrack(assigned: dict[str, Any]) -> None:
            nonlocal nodes, best_assignment, best_obj, budget_hit
            if budget_hit:
                return
            if not want_optimal and len(solutions) >= max_solutions:
                return
            if len(assigned) == len(var_names):
                sol = dict(assigned)
                if want_optimal and objective is not None:
                    val = _objective_value(objective, sol)
                    improved = (
                        best_obj is None
                        or (objective.sense == "Minimize" and val < best_obj - 1e-9)
                        or (objective.sense == "Maximize" and val > best_obj + 1e-9)
                    )
                    if improved:
                        best_obj = val
                        best_assignment = sol
                        solutions.clear()
                        solutions.append(sol)
                else:
                    solutions.append(sol)
                return

            vn = pick_next_var(assigned)
            if vn is None:
                return

            for candidate in domains[vn]:
                nodes += 1
                if nodes > max_nodes:
                    budget_hit = True
                    return
                assigned[vn] = candidate

                # Branch-and-bound pruning for linear objectives
                if want_optimal and objective is not None and best_obj is not None:
                    bound = _objective_bound(objective, assigned, domains)
                    if objective.sense == "Minimize" and bound >= best_obj - 1e-9:
                        del assigned[vn]
                        continue
                    if objective.sense == "Maximize" and bound <= best_obj + 1e-9:
                        del assigned[vn]
                        continue

                ok = True
                for con in by_var[vn]:
                    if not _check_constraint(con, assigned, domains):
                        failed_counts[con.name] = failed_counts.get(con.name, 0) + 1
                        ok = False
                        break
                if ok:
                    backtrack(assigned)
                del assigned[vn]
                if budget_hit or (not want_optimal and len(solutions) >= max_solutions):
                    return

        backtrack({})

        if want_optimal and best_assignment is not None:
            status = "Budget_Exceeded" if budget_hit else "Optimal"
            return SolverResult(
                status=status,
                backend=self.name,
                assignment=best_assignment,
                solutions=(best_assignment,),
                objective_value=best_obj,
                nodes_explored=nodes,
            )

        if solutions:
            return SolverResult(
                status="Satisfiable",
                backend=self.name,
                assignment=solutions[0],
                solutions=tuple(solutions),
                objective_value=(
                    _objective_value(objective, solutions[0]) if objective is not None else None
                ),
                nodes_explored=nodes,
            )

        top_unsat = tuple(
            k for k, _ in sorted(failed_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
        )
        return SolverResult(
            status="Budget_Exceeded" if budget_hit else "Unsatisfiable",
            backend=self.name,
            unsat_constraints=top_unsat,
            nodes_explored=nodes,
        )


# Register default built-in backend
register_solver_backend("deterministic", DeterministicConstraintSolver())


def solve_constraints(problem: ConstraintProblemSpec, *, backend: str = "deterministic") -> SolverResult:
    """Solve a ConstraintProblemSpec using the selected backend (default: built-in deterministic)."""
    return get_solver_backend(backend).solve(problem)


# ----------------------------------------------------------------------
# Invariant-Preserving Action / Plan Synthesis
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class ActionSpec:
    """Deterministic state transition candidate for action/plan synthesis."""

    name: str
    precondition: Callable[[Mapping[str, Any]], bool]
    apply: Callable[[Mapping[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class ActionPlanResult:
    status: str  # "Satisfiable" | "Unsatisfiable" | "Budget_Exceeded"
    actions: tuple[str, ...] = ()
    final_state: dict[str, Any] | None = None
    states_explored: int = 0


def solve_action_plan(
    initial_state: Mapping[str, Any],
    actions: Sequence[ActionSpec],
    *,
    goal: Callable[[Mapping[str, Any]], bool],
    invariants: Sequence[Callable[[Mapping[str, Any]], bool]] = (),
    max_depth: int = 10,
    max_states: int = 5_000,
) -> ActionPlanResult:
    """Deterministic BFS finding a shortest action sequence satisfying goal and all invariants at every step."""
    start = dict(initial_state)
    if not all(inv(start) for inv in invariants):
        return ActionPlanResult(status="Unsatisfiable", states_explored=1)
    if goal(start):
        return ActionPlanResult(status="Satisfiable", actions=(), final_state=start, states_explored=1)

    def state_key(st: Mapping[str, Any]) -> tuple[tuple[str, Any], ...]:
        return tuple(sorted((k, repr(v)) for k, v in st.items()))

    queue: list[tuple[dict[str, Any], tuple[str, ...]]] = [(start, ())]
    visited = {state_key(start)}
    explored = 0

    while queue:
        cur_state, path = queue.pop(0)
        explored += 1
        if explored > max_states:
            return ActionPlanResult(status="Budget_Exceeded", states_explored=explored)
        if len(path) >= max_depth:
            continue
        for act in actions:
            if not act.precondition(cur_state):
                continue
            nxt = act.apply(cur_state)
            if not all(inv(nxt) for inv in invariants):
                continue
            nxt_path = path + (act.name,)
            if goal(nxt):
                return ActionPlanResult(
                    status="Satisfiable",
                    actions=nxt_path,
                    final_state=nxt,
                    states_explored=explored,
                )
            key = state_key(nxt)
            if key not in visited:
                visited.add(key)
                queue.append((nxt, nxt_path))

    return ActionPlanResult(status="Unsatisfiable", states_explored=explored)


# ----------------------------------------------------------------------
# Uypocode Runtime Bridge (Constraint_Dictionary <-> Python Solver)
# ----------------------------------------------------------------------


def _get_field(obj: Any, name: str, default: Any = None) -> Any:
    if hasattr(obj, "fields") and isinstance(obj.fields, dict):
        return obj.fields.get(name, default)
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return default


def problem_from_uypo(uypo_problem: Any) -> ConstraintProblemSpec:
    """Convert a Uypocode Constraint_Dictionary.Constraint_Problem (or Record) into a ConstraintProblemSpec."""
    name = str(_get_field(uypo_problem, "Name", "Problem"))
    raw_vars = _get_field(uypo_problem, "Variables", []) or []
    variables: list[DomainVar] = []
    for rv in raw_vars:
        vname = str(_get_field(rv, "Name"))
        kind = str(_get_field(rv, "Kind", "Int_Range"))
        if kind == "Choice":
            variables.append(DomainVar.choices(vname, list(_get_field(rv, "Values", []))))
        else:
            variables.append(
                DomainVar.int_range(
                    vname,
                    int(_get_field(rv, "Low", 0)),
                    int(_get_field(rv, "High", 0)),
                    int(_get_field(rv, "Step", 1)),
                )
            )

    constraints: list[Any] = []
    for rc in _get_field(uypo_problem, "Constraints", []) or []:
        cname = str(_get_field(rc, "Name", "c"))
        ckind = str(_get_field(rc, "Kind", "linear"))
        detail = str(_get_field(rc, "Detail", ""))
        if ckind == "linear":
            terms: dict[str, float] = {}
            for t in _get_field(rc, "Terms", []) or []:
                tv = str(_get_field(t, "Var"))
                tc = float(_get_field(t, "Coeff", 1.0))
                terms[tv] = terms.get(tv, 0.0) + tc
            constraints.append(
                LinearConstraint(
                    name=cname,
                    terms=terms,
                    operator=str(_get_field(rc, "Operator", "==")),
                    rhs=float(_get_field(rc, "RHS", 0)),
                    detail=detail,
                )
            )
        elif ckind == "comparison":
            vs = list(_get_field(rc, "Vars", []))
            constraints.append(
                ComparisonConstraint(
                    name=cname,
                    left_var=str(vs[0]),
                    operator=str(_get_field(rc, "Operator", "==")),
                    right_var=str(vs[1]),
                    offset=float(_get_field(rc, "Offset", 0)),
                    detail=detail,
                )
            )
        elif ckind == "all_different":
            constraints.append(
                AllDifferentConstraint(
                    name=cname,
                    vars=tuple(str(v) for v in _get_field(rc, "Vars", [])),
                    detail=detail,
                )
            )

    for tc in _get_field(uypo_problem, "Temporal_Constraints", []) or []:
        cname = str(_get_field(tc, "Name", "t"))
        tkind = str(_get_field(tc, "Kind", "before"))
        detail = str(_get_field(tc, "Detail", ""))
        if tkind == "before":
            constraints.append(
                TemporalBeforeConstraint(
                    name=cname,
                    first_var=str(_get_field(tc, "First_Var")),
                    first_dur=float(_get_field(tc, "First_Dur", 0)),
                    second_var=str(_get_field(tc, "Second_Var")),
                    min_gap=float(_get_field(tc, "Limit", 0)),
                    detail=detail,
                )
            )
        elif tkind == "deadline":
            constraints.append(
                TemporalDeadlineConstraint(
                    name=cname,
                    task_var=str(_get_field(tc, "First_Var")),
                    duration=float(_get_field(tc, "First_Dur", 0)),
                    deadline=float(_get_field(tc, "Limit", 0)),
                    detail=detail,
                )
            )
        elif tkind == "no_overlap":
            constraints.append(
                TemporalNoOverlapConstraint(
                    name=cname,
                    first_var=str(_get_field(tc, "First_Var")),
                    first_dur=float(_get_field(tc, "First_Dur", 0)),
                    second_var=str(_get_field(tc, "Second_Var")),
                    second_dur=float(_get_field(tc, "Second_Dur", 0)),
                    detail=detail,
                )
            )

    for uc in _get_field(uypo_problem, "Uncertain_Constraints", []) or []:
        cname = str(_get_field(uc, "Name", "u"))
        constraints.append(
            UncertainBoundConstraint(
                name=cname,
                var_name=str(_get_field(uc, "Var_Name")),
                operator=str(_get_field(uc, "Operator", ">=")),
                bound_low=float(_get_field(uc, "Bound_Low", 0)),
                bound_high=float(_get_field(uc, "Bound_High", 0)),
                mode=str(_get_field(uc, "Mode", "Must_Hold")),
                margin=float(_get_field(uc, "Margin", 0)),
                detail=str(_get_field(uc, "Detail", "")),
            )
        )

    sense = _get_field(uypo_problem, "Objective_Sense", None)
    obj_terms_raw = _get_field(uypo_problem, "Objective_Terms", []) or []
    objective = None
    if sense in ("Minimize", "Maximize") and obj_terms_raw:
        obj_terms: dict[str, float] = {}
        for t in obj_terms_raw:
            tv = str(_get_field(t, "Var"))
            tc = float(_get_field(t, "Coeff", 1.0))
            obj_terms[tv] = obj_terms.get(tv, 0.0) + tc
        objective = ObjectiveSpec(sense=sense, terms=obj_terms)

    return ConstraintProblemSpec(
        name=name,
        variables=tuple(variables),
        constraints=tuple(constraints),
        objective=objective,
        max_solutions=int(_get_field(uypo_problem, "Max_Solutions", 1) or 1),
        max_nodes=int(_get_field(uypo_problem, "Max_Nodes", 50_000) or 50_000),
    )


def result_to_uypo_record(res: SolverResult) -> Any:
    """Convert a SolverResult into a UypoRecord consumable directly by Uypocode programs."""
    from .evaluator import UypoRecord

    return UypoRecord({
        "Status": res.status,
        "Backend": res.backend,
        "Assignment": UypoRecord(dict(res.assignment)) if res.assignment is not None else None,
        "Solutions": [UypoRecord(dict(s)) for s in res.solutions],
        "Objective_Value": res.objective_value,
        "Unsat_Constraints": list(res.unsat_constraints),
        "Nodes_Explored": res.nodes_explored,
    })
