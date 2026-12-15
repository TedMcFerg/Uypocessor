"""Reusable knowledge extraction, storage, and constrained cross-scenario transfer.

Transferred patterns ALWAYS enter a new scenario as ``Generated_Hypothesis``
candidates and MUST be validated in disposable branches against the target
world's constraints before execution.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .hypothesis_manager import EPISTEMIC_GENERATED, EPISTEMIC_INFERRED, EPISTEMIC_VERIFIED, Hypothesis, Prediction


@dataclass
class KnowledgeEntry:
    """Reusable problem-solving schema extracted from a verified scenario."""

    schema_id: str
    pattern_name: str
    source_scenario: str
    required_roles: tuple[str, ...]
    constraint_types: tuple[str, ...]
    abstract_steps: tuple[str, ...]
    reusable_relations: tuple[str, ...] = ()
    # Optional deterministic adapter: (target_facts) -> (statement, uypo_source) or None
    adapter: Callable[[Mapping[str, Any]], tuple[str, str] | None] | None = field(default=None, repr=False, compare=False)
    verified_uses: int = 1
    failed_transfers: int = 0
    epistemic_label: str = EPISTEMIC_INFERRED

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_id": self.schema_id,
            "pattern_name": self.pattern_name,
            "source_scenario": self.source_scenario,
            "required_roles": list(self.required_roles),
            "constraint_types": list(self.constraint_types),
            "abstract_steps": list(self.abstract_steps),
            "reusable_relations": list(self.reusable_relations),
            "verified_uses": self.verified_uses,
            "failed_transfers": self.failed_transfers,
            "epistemic_label": self.epistemic_label,
        }


@dataclass(frozen=True)
class TransferAttempt:
    """Audit record of attempting to transfer a KnowledgeEntry to a target scenario."""

    attempt_id: str
    schema_id: str
    source_scenario: str
    target_scenario: str
    similarity: float
    accepted: bool
    reason: str
    epistemic_label: str = EPISTEMIC_GENERATED

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "schema_id": self.schema_id,
            "source_scenario": self.source_scenario,
            "target_scenario": self.target_scenario,
            "similarity": round(self.similarity, 4),
            "accepted": self.accepted,
            "reason": self.reason,
            "epistemic_label": self.epistemic_label,
        }


@dataclass(frozen=True)
class TransferCandidate:
    """Concrete candidate adapted from a KnowledgeEntry for branch validation."""

    schema: KnowledgeEntry
    similarity: float
    statement: str
    proposed_source: str
    reused_relations: tuple[str, ...] = ()

    def to_hypothesis(self, hypothesis_id: str, *, experiment_id: str = "") -> Hypothesis:
        preds: dict[str, Prediction] = {}
        if experiment_id:
            preds[experiment_id] = Prediction(
                experiment_id=experiment_id,
                expected_ok=True,
                rationale=f"Adapted from verified schema '{self.schema.pattern_name}' ({self.schema.source_scenario}).",
            )
        return Hypothesis(
            hypothesis_id=hypothesis_id,
            statement=self.statement,
            proposed_source=self.proposed_source,
            origin="Knowledge_Transfer",
            epistemic_label=EPISTEMIC_GENERATED,
            predictions=preds,
            source_schema_id=self.schema.schema_id,
            metadata={
                "source_scenario": self.schema.source_scenario,
                "pattern_name": self.schema.pattern_name,
                "similarity": self.similarity,
                "reused_relations": list(self.reused_relations),
            },
        )


class KnowledgeStore:
    """Toggleable reusable knowledge store for measuring transfer enabled vs disabled."""

    def __init__(self, *, enabled: bool = True) -> None:
        self.enabled = enabled
        self._entries: dict[str, KnowledgeEntry] = {}
        self._transfers: list[TransferAttempt] = []
        self._learned_relations: dict[str, str] = {}  # relation_name -> canonical Uypocode source

    def record_entry(self, entry: KnowledgeEntry) -> None:
        if not self.enabled:
            return
        if entry.schema_id in self._entries:
            existing = self._entries[entry.schema_id]
            existing.verified_uses += 1
            return
        self._entries[entry.schema_id] = entry

    def record_learned_relation(self, name: str, source: str) -> None:
        if not self.enabled:
            return
        self._learned_relations[name] = source

    def learned_relations(self) -> dict[str, str]:
        return dict(self._learned_relations) if self.enabled else {}

    def entries(self) -> list[KnowledgeEntry]:
        return list(self._entries.values()) if self.enabled else []

    def transfers(self) -> list[TransferAttempt]:
        return list(self._transfers)

    def retrieve_candidates(
        self,
        target_scenario: str,
        target_roles: Sequence[str],
        target_constraints: Sequence[str],
        target_facts: Mapping[str, Any],
        *,
        min_similarity: float = 0.25,
    ) -> list[TransferCandidate]:
        """Rank reusable schemas matching the target scenario and adapt them into testable candidates."""
        if not self.enabled or not self._entries:
            return []

        t_roles = {r.lower() for r in target_roles}
        t_cons = {c.lower() for c in target_constraints}
        candidates: list[TransferCandidate] = []

        for entry in self._entries.values():
            s_roles = {r.lower() for r in entry.required_roles}
            s_cons = {c.lower() for c in entry.constraint_types}
            role_sim = len(s_roles & t_roles) / len(s_roles | t_roles) if (s_roles | t_roles) else 0.0
            con_sim = len(s_cons & t_cons) / len(s_cons | t_cons) if (s_cons | t_cons) else 0.0
            sim = 0.6 * role_sim + 0.4 * con_sim
            if sim < min_similarity:
                continue
            if entry.adapter is None:
                continue
            adapted = entry.adapter(target_facts)
            if adapted is None:
                continue
            stmt, src = adapted
            reused = tuple(r for r in entry.reusable_relations if r in self._learned_relations)
            candidates.append(
                TransferCandidate(
                    schema=entry,
                    similarity=sim,
                    statement=stmt,
                    proposed_source=src,
                    reused_relations=reused,
                )
            )

        candidates.sort(key=lambda c: (-c.similarity, -c.schema.verified_uses, c.schema.schema_id))
        return candidates

    def record_transfer_outcome(
        self,
        schema_id: str,
        target_scenario: str,
        *,
        similarity: float,
        accepted: bool,
        reason: str,
    ) -> TransferAttempt:
        entry = self._entries.get(schema_id)
        src_scen = entry.source_scenario if entry else "unknown"
        if entry is not None:
            if accepted:
                entry.verified_uses += 1
            else:
                entry.failed_transfers += 1
        attempt = TransferAttempt(
            attempt_id=f"xfer-{len(self._transfers) + 1}",
            schema_id=schema_id,
            source_scenario=src_scen,
            target_scenario=target_scenario,
            similarity=similarity,
            accepted=accepted,
            reason=reason,
            epistemic_label=EPISTEMIC_VERIFIED if accepted else EPISTEMIC_GENERATED,
        )
        self._transfers.append(attempt)
        return attempt
