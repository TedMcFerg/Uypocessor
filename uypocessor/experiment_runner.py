"""Disposable workspace branch experiment runner and counterfactual simulator.

All experiments and counterfactual interventions run inside isolated, disposable
workspace copies so the live workspace and SQLite journal are NEVER mutated
during exploration. Active invariants, installed relations, and effect checks
remain enforced in every branch.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any, Mapping, Sequence, TYPE_CHECKING

from .evaluator import UypoProductiveStall, UypoStall, to_plain_data
from .hypothesis_manager import EPISTEMIC_SIMULATED, Hypothesis

if TYPE_CHECKING:
    from .processor import Processor


@dataclass(frozen=True)
class ExperimentSpec:
    """One deterministic experiment executed inside a disposable workspace branch."""

    experiment_id: str
    label: str
    action_source: str
    setup_source: str = ""
    probe_exprs: tuple[str, ...] = ()
    max_steps: int = 20_000
    target_hypotheses: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "label": self.label,
            "setup_source": self.setup_source,
            "action_source": self.action_source,
            "probe_exprs": list(self.probe_exprs),
            "max_steps": self.max_steps,
            "target_hypotheses": list(self.target_hypotheses),
        }


@dataclass(frozen=True)
class ExperimentResult:
    """Simulated evidence observed from executing one ExperimentSpec in an isolated branch."""

    experiment_id: str
    label: str
    ok: bool
    observed_value: Any = None
    observed_probes: dict[str, Any] = field(default_factory=dict)
    stall: dict[str, Any] | None = None
    stall_reason: str | None = None
    invariant_violated: bool = False
    violation: dict[str, Any] | None = None
    productive_stall: bool = False
    steps_used: int = 0
    elapsed_ms: float = 0.0
    epistemic_label: str = EPISTEMIC_SIMULATED

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "label": self.label,
            "epistemic_label": self.epistemic_label,
            "ok": self.ok,
            "observed_value": self.observed_value,
            "observed_probes": dict(self.observed_probes),
            "stall_reason": self.stall_reason,
            "invariant_violated": self.invariant_violated,
            "violation": self.violation,
            "productive_stall": self.productive_stall,
            "steps_used": self.steps_used,
            "elapsed_ms": round(self.elapsed_ms, 3),
        }


@dataclass(frozen=True)
class CounterfactualSpec:
    """Isolated counterfactual query comparing baseline vs intervened branch."""

    query_id: str
    question: str
    intervention_source: str
    baseline_source: str = ""
    followup_source: str = ""
    probe_exprs: tuple[str, ...] = ()
    max_steps: int = 20_000


@dataclass(frozen=True)
class CounterfactualResult:
    """Structured causal delta between baseline branch and counterfactual branch."""

    query_id: str
    question: str
    baseline: ExperimentResult
    intervened: ExperimentResult
    changed_probes: dict[str, dict[str, Any]]
    outcome_changed: bool
    summary: str
    epistemic_label: str = EPISTEMIC_SIMULATED

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "question": self.question,
            "epistemic_label": self.epistemic_label,
            "baseline_ok": self.baseline.ok,
            "intervened_ok": self.intervened.ok,
            "outcome_changed": self.outcome_changed,
            "changed_probes": self.changed_probes,
            "baseline": self.baseline.to_dict(),
            "intervened": self.intervened.to_dict(),
            "summary": self.summary,
        }


def select_discriminating_experiment(
    hypotheses: Sequence[Hypothesis],
    candidates: Sequence[ExperimentSpec],
    already_run: set[str],
) -> ExperimentSpec | None:
    """Pick the experiment whose predictions best distinguish surviving hypotheses.

    Maximizes disagreement entropy (distinct predicted outcomes across active
    hypotheses), tie-broken by number of active hypotheses referencing the
    experiment and deterministic experiment_id ordering.
    """
    remaining = [c for c in candidates if c.experiment_id not in already_run]
    if not remaining:
        return None
    if not hypotheses:
        return remaining[0]

    def score(exp: ExperimentSpec) -> tuple[int, int, str]:
        outcomes: set[tuple[bool, tuple[tuple[str, str], ...]]] = set()
        covered = 0
        for h in hypotheses:
            pred = h.predictions.get(exp.experiment_id)
            if pred is not None:
                covered += 1
                sig = (
                    pred.expected_ok,
                    tuple(sorted((k, repr(v)) for k, v in pred.expected_probes.items())),
                )
                outcomes.add(sig)
            elif h.hypothesis_id in exp.target_hypotheses:
                covered += 1
                outcomes.add((True, ()))
        # Prefer experiments that split hypotheses (>1 distinct prediction), then highest coverage
        return (len(outcomes), covered, exp.experiment_id)

    remaining.sort(key=lambda e: (-score(e)[0], -score(e)[1], e.experiment_id))
    return remaining[0]


class ExperimentRunner:
    """Runs isolated disposable workspace branch experiments and counterfactuals."""

    def __init__(self, processor: Processor) -> None:
        self.processor = processor
        self._history: list[ExperimentResult] = []
        self._counterfactuals: list[CounterfactualResult] = []

    @property
    def history(self) -> list[ExperimentResult]:
        return list(self._history)

    @property
    def counterfactuals(self) -> list[CounterfactualResult]:
        return list(self._counterfactuals)

    def _spawn_disposable_branch(self, max_steps: int):
        """Create a fresh disposable workspace branch synced to the live Processor state."""
        loader = self.processor._preview_loader()
        loader.evaluator.max_steps = max(1, int(max_steps))
        return loader

    def run_experiment(self, spec: ExperimentSpec) -> ExperimentResult:
        """Execute ``spec`` inside a disposable branch; live workspace is never modified."""
        t0 = time.perf_counter()
        loader = self._spawn_disposable_branch(spec.max_steps)
        ev = loader.evaluator
        total_steps = 0

        # Optional branch-local setup
        if spec.setup_source.strip():
            setup_res = ev.eval_source(spec.setup_source, mode="Strict", source_name=f"exp:{spec.experiment_id}:setup")
            total_steps += ev._steps
            if isinstance(setup_res, UypoStall):
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                plain = setup_res.to_plain()
                res = ExperimentResult(
                    experiment_id=spec.experiment_id,
                    label=spec.label,
                    ok=False,
                    stall=plain,
                    stall_reason=setup_res.reason,
                    invariant_violated=setup_res.reason in ("Invariant_Violation", "Precondition_Violation", "Postcondition_Violation"),
                    violation=plain.get("violation"),
                    steps_used=total_steps,
                    elapsed_ms=elapsed_ms,
                )
                self._history.append(res)
                return res

        # Execute main experiment action
        val = ev.eval_source(spec.action_source, mode="Strict", source_name=f"exp:{spec.experiment_id}:action")
        total_steps += ev._steps

        if isinstance(val, UypoStall):
            plain = val.to_plain()
            probes = self._run_probes(ev, spec.probe_exprs)
            total_steps += probes[1]
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            res = ExperimentResult(
                experiment_id=spec.experiment_id,
                label=spec.label,
                ok=False,
                observed_probes=probes[0],
                stall=plain,
                stall_reason=val.reason,
                invariant_violated=val.reason in ("Invariant_Violation", "Precondition_Violation", "Postcondition_Violation"),
                violation=plain.get("violation"),
                steps_used=total_steps,
                elapsed_ms=elapsed_ms,
            )
            self._history.append(res)
            return res

        probes_map, probe_steps = self._run_probes(ev, spec.probe_exprs)
        total_steps += probe_steps
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        res = ExperimentResult(
            experiment_id=spec.experiment_id,
            label=spec.label,
            ok=True,
            observed_value=to_plain_data(val),
            observed_probes=probes_map,
            productive_stall=isinstance(val, UypoProductiveStall) or bool(loader.workspace.productive_stalls),
            steps_used=total_steps,
            elapsed_ms=elapsed_ms,
        )
        self._history.append(res)
        return res

    def _run_probes(self, evaluator, probe_exprs: Sequence[str]) -> tuple[dict[str, Any], int]:
        out: dict[str, Any] = {}
        steps = 0
        for expr in probe_exprs:
            e = expr.strip()
            if not e:
                continue
            val = evaluator.eval_source(e, mode="Strict", source_name=f"probe:{e[:32]}")
            steps += evaluator._steps
            out[e] = val.to_plain() if isinstance(val, UypoStall) else to_plain_data(val)
        return out, steps

    def run_counterfactual(self, spec: CounterfactualSpec) -> CounterfactualResult:
        """Compare baseline branch vs intervened branch without modifying live state."""
        baseline_action = spec.followup_source or spec.baseline_source or "True"
        baseline_setup = spec.baseline_source if spec.followup_source else ""

        base_exp = ExperimentSpec(
            experiment_id=f"{spec.query_id}:baseline",
            label=f"Counterfactual baseline: {spec.question}",
            setup_source=baseline_setup,
            action_source=baseline_action,
            probe_exprs=spec.probe_exprs,
            max_steps=spec.max_steps,
        )

        intervened_setup = "\n".join(p for p in (spec.baseline_source, spec.intervention_source) if p.strip())
        intervened_action = spec.followup_source or "True"
        int_exp = ExperimentSpec(
            experiment_id=f"{spec.query_id}:intervened",
            label=f"Counterfactual intervention: {spec.question}",
            setup_source=intervened_setup,
            action_source=intervened_action,
            probe_exprs=spec.probe_exprs,
            max_steps=spec.max_steps,
        )

        base_res = self.run_experiment(base_exp)
        int_res = self.run_experiment(int_exp)

        changed: dict[str, dict[str, Any]] = {}
        all_keys = sorted(set(base_res.observed_probes) | set(int_res.observed_probes))
        for k in all_keys:
            bv = base_res.observed_probes.get(k)
            iv = int_res.observed_probes.get(k)
            if bv != iv:
                changed[k] = {"baseline": bv, "intervened": iv}

        outcome_changed = (
            base_res.ok != int_res.ok
            or base_res.observed_value != int_res.observed_value
            or bool(changed)
        )
        summary = (
            f"Counterfactual '{spec.question}': baseline_ok={base_res.ok}, intervened_ok={int_res.ok}, "
            f"changed_probes={sorted(changed.keys())}"
        )
        cf = CounterfactualResult(
            query_id=spec.query_id,
            question=spec.question,
            baseline=base_res,
            intervened=int_res,
            changed_probes=changed,
            outcome_changed=outcome_changed,
            summary=summary,
        )
        self._counterfactuals.append(cf)
        return cf
