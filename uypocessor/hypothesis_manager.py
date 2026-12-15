"""Hypothesis lifecycle management, prediction comparison, revision, and information-gap detection.

Strictly separates epistemic categories:
- Generated_Hypothesis   : Proposed candidate (LLM, analogy, transfer, heuristic); unverified.
- Simulated_Evidence     : Deterministic outcome observed in a disposable workspace branch.
- Inferred_Knowledge     : Generalized reusable pattern abstracted from prior evidence.
- Verified_Conclusion    : Validated against active world constraints and confirmed deterministically.
- Refuted_Hypothesis     : Contradicted by simulated evidence or violated world constraints.
- Insufficient_Information : Explicit non-conclusion with actionable information gaps.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

EPISTEMIC_GENERATED = "Generated_Hypothesis"
EPISTEMIC_SIMULATED = "Simulated_Evidence"
EPISTEMIC_INFERRED = "Inferred_Knowledge"
EPISTEMIC_VERIFIED = "Verified_Conclusion"
EPISTEMIC_REFUTED = "Refuted_Hypothesis"
EPISTEMIC_INSUFFICIENT = "Insufficient_Information"

VALID_EPISTEMIC_LABELS = (
    EPISTEMIC_GENERATED,
    EPISTEMIC_SIMULATED,
    EPISTEMIC_INFERRED,
    EPISTEMIC_VERIFIED,
    EPISTEMIC_REFUTED,
    EPISTEMIC_INSUFFICIENT,
)


@dataclass(frozen=True)
class Prediction:
    """Falsifiable prediction linking a hypothesis to a specific experiment."""

    experiment_id: str
    expected_ok: bool = True
    expected_probes: Mapping[str, Any] = field(default_factory=dict)
    rationale: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "expected_ok": self.expected_ok,
            "expected_probes": dict(self.expected_probes),
            "rationale": self.rationale,
        }


@dataclass(frozen=True)
class InformationGap:
    """Explicitly identified missing fact, measurement, relation, or constraint."""

    gap_id: str
    description: str
    missing_kind: str = "Fact"  # "Fact" | "Relation" | "Measurement" | "Constraint"
    suggested_query: str = ""
    blocks_hypotheses: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "gap_id": self.gap_id,
            "description": self.description,
            "missing_kind": self.missing_kind,
            "suggested_query": self.suggested_query,
            "blocks_hypotheses": list(self.blocks_hypotheses),
        }


@dataclass
class Hypothesis:
    """Candidate explanation or solution tracked through testing, revision, and verification."""

    hypothesis_id: str
    statement: str
    proposed_source: str = ""
    origin: str = "Heuristic"  # "LLM" | "Analogy" | "Knowledge_Transfer" | "Heuristic" | "Revision"
    epistemic_label: str = EPISTEMIC_GENERATED
    status: str = "Proposed"  # "Proposed" | "Retained" | "Revised" | "Rejected" | "Verified"
    predictions: dict[str, Prediction] = field(default_factory=dict)
    support_refs: list[str] = field(default_factory=list)
    refute_refs: list[str] = field(default_factory=list)
    revision_number: int = 1
    prior_id: str | None = None
    source_schema_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "statement": self.statement,
            "proposed_source": self.proposed_source,
            "origin": self.origin,
            "epistemic_label": self.epistemic_label,
            "status": self.status,
            "predictions": {k: v.to_dict() for k, v in self.predictions.items()},
            "support_refs": list(self.support_refs),
            "refute_refs": list(self.refute_refs),
            "revision_number": self.revision_number,
            "prior_id": self.prior_id,
            "source_schema_id": self.source_schema_id,
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class EvidenceComparison:
    """Deterministic comparison between a hypothesis's prediction and an experiment result."""

    hypothesis_id: str
    experiment_id: str
    predicted_ok: bool
    observed_ok: bool
    probe_mismatches: dict[str, tuple[Any, Any]]
    disposition: str  # "Retained" | "Revised" | "Rejected"
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "experiment_id": self.experiment_id,
            "predicted_ok": self.predicted_ok,
            "observed_ok": self.observed_ok,
            "probe_mismatches": {k: {"expected": v[0], "observed": v[1]} for k, v in self.probe_mismatches.items()},
            "disposition": self.disposition,
            "reason": self.reason,
        }


class HypothesisManager:
    """Manages bounded pools of competing hypotheses, revisions, and information gaps."""

    def __init__(self, goal: str, *, max_hypotheses: int = 12) -> None:
        self.goal = goal
        self.max_hypotheses = max(1, int(max_hypotheses))
        self._hypotheses: dict[str, Hypothesis] = {}
        self._order: list[str] = []
        self._gaps: list[InformationGap] = []
        self._comparisons: list[EvidenceComparison] = []

    @property
    def count(self) -> int:
        return len(self._hypotheses)

    def all_hypotheses(self) -> list[Hypothesis]:
        return [self._hypotheses[hid] for hid in self._order]

    def active_hypotheses(self) -> list[Hypothesis]:
        return [
            self._hypotheses[hid]
            for hid in self._order
            if self._hypotheses[hid].status in ("Proposed", "Retained", "Revised", "Verified")
        ]

    def rejected_hypotheses(self) -> list[Hypothesis]:
        return [
            self._hypotheses[hid]
            for hid in self._order
            if self._hypotheses[hid].status == "Rejected"
        ]

    def information_gaps(self) -> list[InformationGap]:
        return list(self._gaps)

    def comparisons(self) -> list[EvidenceComparison]:
        return list(self._comparisons)

    def add_gap(self, gap: InformationGap) -> None:
        if not any(g.gap_id == gap.gap_id for g in self._gaps):
            self._gaps.append(gap)

    def add_hypothesis(self, hyp: Hypothesis) -> bool:
        """Add a hypothesis if within budget and not duplicate. Returns True if added."""
        if hyp.hypothesis_id in self._hypotheses:
            return False
        if len(self._hypotheses) >= self.max_hypotheses:
            return False
        hyp.epistemic_label = EPISTEMIC_GENERATED
        self._hypotheses[hyp.hypothesis_id] = hyp
        self._order.append(hyp.hypothesis_id)
        return True

    def get(self, hypothesis_id: str) -> Hypothesis | None:
        return self._hypotheses.get(hypothesis_id)

    def update_from_experiment(
        self,
        hypothesis_id: str,
        experiment_id: str,
        *,
        observed_ok: bool,
        observed_probes: Mapping[str, Any],
        invariant_violated: bool = False,
        stall_reason: str | None = None,
    ) -> EvidenceComparison:
        """Compare predicted vs observed experiment outcome and retain/revise/reject."""
        hyp = self._hypotheses[hypothesis_id]
        pred = hyp.predictions.get(experiment_id)
        pred_ok = pred.expected_ok if pred is not None else True
        exp_probes = pred.expected_probes if pred is not None else {}

        mismatches: dict[str, tuple[Any, Any]] = {}
        for k, exp_v in exp_probes.items():
            obs_v = observed_probes.get(k)
            if obs_v != exp_v:
                mismatches[k] = (exp_v, obs_v)

        if invariant_violated and pred_ok:
            disposition = "Rejected"
            reason = f"Violated world constraint/invariant ({stall_reason or 'Invariant_Violation'})."
        elif pred_ok != observed_ok:
            disposition = "Rejected"
            reason = (
                f"Expected ok={pred_ok} but branch observed ok={observed_ok}"
                + (f" ({stall_reason})" if stall_reason else "")
            )
        elif mismatches:
            disposition = "Rejected" if len(mismatches) == len(exp_probes) else "Revised"
            reason = f"Observed probe mismatch: {mismatches}"
        else:
            disposition = "Retained"
            reason = "Predicted outcome matched simulated branch observation."

        comp = EvidenceComparison(
            hypothesis_id=hypothesis_id,
            experiment_id=experiment_id,
            predicted_ok=pred_ok,
            observed_ok=observed_ok,
            probe_mismatches=mismatches,
            disposition=disposition,
            reason=reason,
        )
        self._comparisons.append(comp)

        if disposition == "Retained":
            hyp.status = "Retained"
            hyp.support_refs.append(experiment_id)
            hyp.notes.append(f"[{experiment_id}] Retained: {reason}")
        elif disposition == "Revised":
            hyp.status = "Revised"
            hyp.notes.append(f"[{experiment_id}] Needs revision: {reason}")
        else:
            hyp.status = "Rejected"
            hyp.epistemic_label = EPISTEMIC_REFUTED
            hyp.refute_refs.append(experiment_id)
            hyp.notes.append(f"[{experiment_id}] Rejected: {reason}")
        return comp

    def revise_hypothesis(
        self,
        prior_id: str,
        *,
        new_id: str,
        statement: str,
        proposed_source: str,
        predictions: Mapping[str, Prediction] | None = None,
        note: str = "",
    ) -> Hypothesis | None:
        """Create a revised child hypothesis linked to its prior version if budget allows."""
        prior = self._hypotheses.get(prior_id)
        if prior is None or len(self._hypotheses) >= self.max_hypotheses:
            return None
        revised = Hypothesis(
            hypothesis_id=new_id,
            statement=statement,
            proposed_source=proposed_source,
            origin="Revision",
            epistemic_label=EPISTEMIC_GENERATED,
            status="Proposed",
            predictions=dict(predictions or {}),
            revision_number=prior.revision_number + 1,
            prior_id=prior_id,
            source_schema_id=prior.source_schema_id,
            metadata=dict(prior.metadata),
            notes=[note] if note else [f"Revised from {prior_id}"],
        )
        if self.add_hypothesis(revised):
            return revised
        return None

    def mark_verified(self, hypothesis_id: str, *, evidence_ref: str) -> Hypothesis:
        hyp = self._hypotheses[hypothesis_id]
        hyp.status = "Verified"
        hyp.epistemic_label = EPISTEMIC_VERIFIED
        if evidence_ref not in hyp.support_refs:
            hyp.support_refs.append(evidence_ref)
        hyp.notes.append(f"[{evidence_ref}] Verified against world constraints.")
        return hyp
