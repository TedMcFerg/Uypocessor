"""Bounded 13-stage experimental reasoning engine for Uypocessor.

The language model (when provided) may propose hypotheses, interpretations,
and candidate Uypocode. Deterministic evaluation, disposable-branch simulation,
invariant validation, and recorded evidence establish all computed results.

Explicitly enforces budgets across:
- evaluation steps
- tokens
- hypotheses
- experiments
- recursion depth
- elapsed wall-clock time

And strictly separates:
- Generated_Hypothesis
- Simulated_Evidence
- Inferred_Knowledge
- Verified_Conclusion
- Insufficient_Information
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any, Callable, Mapping, Protocol, Sequence, TYPE_CHECKING

from .analogy_resolver import AnalogyHypothesis, AnalogyResolver, DomainModel, extract_domain_model_from_processor
from .dictionary_index import DiscoveryContext
from .experiment_runner import (
    CounterfactualResult,
    CounterfactualSpec,
    ExperimentResult,
    ExperimentRunner,
    ExperimentSpec,
    select_discriminating_experiment,
)
from .hypothesis_manager import (
    EPISTEMIC_GENERATED,
    EPISTEMIC_INFERRED,
    EPISTEMIC_INSUFFICIENT,
    EPISTEMIC_SIMULATED,
    EPISTEMIC_VERIFIED,
    Hypothesis,
    HypothesisManager,
    InformationGap,
    Prediction,
)
from .knowledge_transfer import KnowledgeEntry, KnowledgeStore

if TYPE_CHECKING:
    from .processor import Processor, Result


# ----------------------------------------------------------------------
# Explicit Reasoning Budgets
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class ReasoningBudget:
    """Hard bounds preventing runaway hypothesis, experiment, token, or step consumption."""

    max_eval_steps: int = 100_000
    max_tokens: int = 8_000
    max_hypotheses: int = 10
    max_experiments: int = 12
    max_recursion_depth: int = 3
    max_elapsed_ms: float = 15_000.0


@dataclass
class BudgetUsage:
    eval_steps: int = 0
    tokens: int = 0
    hypotheses: int = 0
    experiments: int = 0
    recursion_depth: int = 0
    elapsed_ms: float = 0.0
    llm_calls: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "eval_steps": self.eval_steps,
            "tokens": self.tokens,
            "hypotheses": self.hypotheses,
            "experiments": self.experiments,
            "recursion_depth": self.recursion_depth,
            "elapsed_ms": round(self.elapsed_ms, 3),
            "llm_calls": self.llm_calls,
        }


class BudgetTracker:
    def __init__(self, budget: ReasoningBudget) -> None:
        self.budget = budget
        self.usage = BudgetUsage()
        self._t0 = time.perf_counter()

    def refresh_time(self) -> float:
        self.usage.elapsed_ms = (time.perf_counter() - self._t0) * 1000.0
        return self.usage.elapsed_ms

    def exceeded_reason(self) -> str | None:
        self.refresh_time()
        if self.usage.eval_steps > self.budget.max_eval_steps:
            return f"max_eval_steps ({self.usage.eval_steps} > {self.budget.max_eval_steps})"
        if self.usage.tokens > self.budget.max_tokens:
            return f"max_tokens ({self.usage.tokens} > {self.budget.max_tokens})"
        if self.usage.hypotheses > self.budget.max_hypotheses:
            return f"max_hypotheses ({self.usage.hypotheses} > {self.budget.max_hypotheses})"
        if self.usage.experiments > self.budget.max_experiments:
            return f"max_experiments ({self.usage.experiments} > {self.budget.max_experiments})"
        if self.usage.recursion_depth > self.budget.max_recursion_depth:
            return f"max_recursion_depth ({self.usage.recursion_depth} > {self.budget.max_recursion_depth})"
        if self.usage.elapsed_ms > self.budget.max_elapsed_ms:
            return f"max_elapsed_ms ({self.usage.elapsed_ms:.1f}ms > {self.budget.max_elapsed_ms}ms)"
        return None

    def can_add_hypothesis(self) -> bool:
        return self.usage.hypotheses < self.budget.max_hypotheses and self.exceeded_reason() is None

    def can_run_experiment(self) -> bool:
        return self.usage.experiments < self.budget.max_experiments and self.exceeded_reason() is None

    def can_call_llm(self, estimated_tokens: int = 0) -> bool:
        return (
            self.usage.tokens + estimated_tokens <= self.budget.max_tokens
            and self.exceeded_reason() is None
        )


# ----------------------------------------------------------------------
# Pluggable Proposer Protocol (LLM or Deterministic)
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class ProposalBatch:
    """Hypotheses and optional discriminating experiments proposed by an LLM or heuristic proposer."""

    hypotheses: tuple[Hypothesis, ...] = ()
    experiments: tuple[ExperimentSpec, ...] = ()
    information_gaps: tuple[InformationGap, ...] = ()
    tokens_used: int = 0
    llm_calls: int = 0


class CandidateProposer(Protocol):
    """Generates candidate hypotheses/experiments from workspace facts (never executes them)."""

    def propose(
        self,
        goal: str,
        workspace_facts: Mapping[str, Any],
        *,
        prior_evidence: Sequence[ExperimentResult] = (),
        rejected: Sequence[Hypothesis] = (),
        recursion_depth: int = 0,
    ) -> ProposalBatch:
        ...


# ----------------------------------------------------------------------
# Reasoning Goal, Stage Trace & Final Structured Result
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class ReasoningGoal:
    """Problem statement given to the ReasoningEngine."""

    scenario_id: str
    description: str
    goal_check_expr: str  # Uypocode expression returning True when goal is achieved
    probe_exprs: tuple[str, ...] = ()
    target_roles: tuple[str, ...] = ()
    target_constraints: tuple[str, ...] = ()
    domain_model: DomainModel | None = None
    required_facts: tuple[str, ...] = ()  # Binding/field names required to avoid Insufficient_Information
    schema_extractor: Callable[[Mapping[str, Any], Hypothesis, ExperimentResult], KnowledgeEntry | None] | None = None


@dataclass(frozen=True)
class StageTraceEntry:
    stage_number: int
    stage_name: str
    summary: str
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage_number,
            "name": self.stage_name,
            "summary": self.summary,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class ReasoningResult:
    """Complete auditable outcome of one bounded 13-stage reasoning cycle."""

    status: str  # "Verified_And_Executed" | "Verified_Pending_Approval" | "Insufficient_Information" | "Budget_Exhausted" | "No_Valid_Solution"
    epistemic_label: str
    scenario_id: str
    goal: str
    selected_hypothesis: dict[str, Any] | None
    proposed_solution_source: str | None
    executed: bool
    execution_ok: bool | None
    goal_satisfied: bool
    invalid_actions_prevented: int
    new_relations_generated: int
    existing_relations_reused: int
    knowledge_transferred: bool
    transferred_schema_id: str | None
    budget_usage: dict[str, Any]
    # Strict epistemic separation
    generated_hypotheses: tuple[dict[str, Any], ...]
    simulated_evidence: tuple[dict[str, Any], ...]
    inferred_knowledge: tuple[dict[str, Any], ...]
    verified_conclusions: tuple[dict[str, Any], ...]
    information_gaps: tuple[dict[str, Any], ...]
    analogies_considered: tuple[dict[str, Any], ...]
    stages: tuple[dict[str, Any], ...]
    limitations: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "epistemic_label": self.epistemic_label,
            "scenario_id": self.scenario_id,
            "goal": self.goal,
            "selected_hypothesis": self.selected_hypothesis,
            "proposed_solution_source": self.proposed_solution_source,
            "executed": self.executed,
            "execution_ok": self.execution_ok,
            "goal_satisfied": self.goal_satisfied,
            "invalid_actions_prevented": self.invalid_actions_prevented,
            "new_relations_generated": self.new_relations_generated,
            "existing_relations_reused": self.existing_relations_reused,
            "knowledge_transferred": self.knowledge_transferred,
            "transferred_schema_id": self.transferred_schema_id,
            "budget_usage": self.budget_usage,
            "epistemic_buckets": {
                "generated_hypotheses": list(self.generated_hypotheses),
                "simulated_evidence": list(self.simulated_evidence),
                "inferred_knowledge": list(self.inferred_knowledge),
                "verified_conclusions": list(self.verified_conclusions),
            },
            "information_gaps": list(self.information_gaps),
            "analogies_considered": list(self.analogies_considered),
            "stages": list(self.stages),
            "limitations": list(self.limitations),
        }


# ----------------------------------------------------------------------
# Reasoning Engine
# ----------------------------------------------------------------------


class ReasoningEngine:
    """Executes the bounded 13-stage reasoning cycle over a Uypocessor Processor."""

    def __init__(
        self,
        processor: Processor,
        *,
        budget: ReasoningBudget | None = None,
        proposer: CandidateProposer | None = None,
        knowledge_store: KnowledgeStore | None = None,
        analogy_resolver: AnalogyResolver | None = None,
    ) -> None:
        self.processor = processor
        self.budget = budget or ReasoningBudget()
        self.proposer = proposer
        self.knowledge_store = knowledge_store if knowledge_store is not None else KnowledgeStore(enabled=True)
        self.analogy_resolver = analogy_resolver or AnalogyResolver()
        self.runner = ExperimentRunner(processor)

    def ask_counterfactual(self, spec: CounterfactualSpec) -> CounterfactualResult:
        """Evaluate a counterfactual intervention in an isolated disposable branch."""
        return self.runner.run_counterfactual(spec)

    def investigate(
        self,
        goal: ReasoningGoal,
        *,
        approve_execution: bool = True,
        extra_hypotheses: Sequence[Hypothesis] = (),
        extra_experiments: Sequence[ExperimentSpec] = (),
    ) -> ReasoningResult:
        """Run the full bounded 13-stage reasoning cycle."""
        tracker = BudgetTracker(self.budget)
        hm = HypothesisManager(goal.description, max_hypotheses=self.budget.max_hypotheses)
        stages: list[StageTraceEntry] = []
        experiments_run: list[ExperimentResult] = []
        already_run_ids: set[str] = set()
        candidate_experiments: list[ExperimentSpec] = list(extra_experiments)
        analogies_found: list[AnalogyHypothesis] = []
        extracted_schemas: list[KnowledgeEntry] = []
        verified_conclusions: list[dict[str, Any]] = []
        invalid_prevented = 0
        new_rels_generated = 0
        existing_rels_reused = 0
        transferred_schema_id: str | None = None
        knowledge_transferred = False

        # --- Stage 1: Receive goal or question ---
        stages.append(StageTraceEntry(1, "Receive_Goal", f"Received goal for scenario '{goal.scenario_id}': {goal.description}"))

        # --- Stage 2: Inspect current workspace ---
        ws = self.processor.workspace
        workspace_facts = self._inspect_workspace(goal)
        stages.append(
            StageTraceEntry(
                2,
                "Inspect_Workspace",
                f"Inspected {len(ws.instances)} live instances, {len(ws.modules)} modules, {len(ws.invariant_engine.rules())} invariants.",
                {"bindings": sorted(ws.root_env.bindings.keys()), "invariants": [r.name for r in ws.invariant_engine.rules()]},
            )
        )

        # --- Stage 3: Identify known facts and relevant dictionaries ---
        ctx = DiscoveryContext(
            query=goal.description,
            workspace_types=self.processor.active_workspace_types(),
            loaded_modules=tuple(ws.modules.keys()),
        )
        ranked_dicts = self.processor.dictionary_index.rank(ctx, top_k=5)
        relevant_dicts = [m.record.key for m in ranked_dicts]
        workspace_facts["relevant_dictionaries"] = relevant_dicts
        stages.append(
            StageTraceEntry(
                3,
                "Identify_Facts_And_Dictionaries",
                f"Identified {len(workspace_facts['probes'])} probed facts and {len(relevant_dicts)} relevant dictionaries.",
                {"relevant_dictionaries": relevant_dicts},
            )
        )

        # --- Stage 4: Identify missing information & undefined relations ---
        missing_gaps = self._detect_missing_information(goal, workspace_facts)
        for gap in missing_gaps:
            hm.add_gap(gap)
        stages.append(
            StageTraceEntry(
                4,
                "Identify_Missing_Information",
                f"Detected {len(missing_gaps)} information gap(s).",
                {"gaps": [g.to_dict() for g in missing_gaps]},
            )
        )

        # If critical required facts are missing/uncertain, conclude Insufficient_Information honestly
        blocking_gaps = [g for g in missing_gaps if g.missing_kind in ("Fact", "Measurement")]
        if blocking_gaps and not extra_hypotheses and self.proposer is None:
            return self._build_result(
                status="Insufficient_Information",
                epistemic_label=EPISTEMIC_INSUFFICIENT,
                goal=goal,
                selected=None,
                executed=False,
                execution_ok=None,
                goal_satisfied=False,
                invalid_prevented=0,
                new_rels_generated=0,
                existing_rels_reused=0,
                knowledge_transferred=False,
                transferred_schema_id=None,
                tracker=tracker,
                hm=hm,
                experiments_run=experiments_run,
                extracted_schemas=extracted_schemas,
                verified_conclusions=verified_conclusions,
                analogies_found=analogies_found,
                stages=stages,
            )

        # --- Stage 5: Generate multiple candidate explanations or solutions ---
        # 5a. Attempt constrained knowledge transfer first (when enabled)
        if self.knowledge_store.enabled:
            xfer_cands = self.knowledge_store.retrieve_candidates(
                goal.scenario_id,
                goal.target_roles,
                goal.target_constraints,
                workspace_facts,
            )
            for idx, xc in enumerate(xfer_cands):
                if not tracker.can_add_hypothesis():
                    break
                hid = f"hyp_xfer_{idx + 1}_{xc.schema.schema_id}"
                exp_id = f"exp_{hid}"
                h = xc.to_hypothesis(hid, experiment_id=exp_id)
                if hm.add_hypothesis(h):
                    tracker.usage.hypotheses += 1
                    candidate_experiments.append(
                        ExperimentSpec(
                            experiment_id=exp_id,
                            label=f"Test transferred schema '{xc.schema.pattern_name}'",
                            action_source=xc.proposed_source,
                            probe_exprs=tuple(dict.fromkeys([goal.goal_check_expr, *goal.probe_exprs])),
                            target_hypotheses=(hid,),
                        )
                    )

        # 5b. Structural analogy discovery (produces testable hypotheses, NEVER truth!)
        target_model = goal.domain_model or extract_domain_model_from_processor(self.processor, goal.scenario_id)
        analogies_found = self.analogy_resolver.find_analogies(target_model, min_similarity=0.35, top_k=2)

        # 5c. Extra caller-supplied hypotheses
        for h in extra_hypotheses:
            if not tracker.can_add_hypothesis():
                break
            if hm.add_hypothesis(h):
                tracker.usage.hypotheses += 1
                if h.proposed_source and not h.predictions:
                    exp_id = f"exp_{h.hypothesis_id}"
                    h.predictions[exp_id] = Prediction(exp_id, expected_ok=True, expected_probes={goal.goal_check_expr: True})
                    candidate_experiments.append(
                        ExperimentSpec(
                            experiment_id=exp_id,
                            label=f"Test {h.hypothesis_id}",
                            action_source=h.proposed_source,
                            probe_exprs=tuple(dict.fromkeys([goal.goal_check_expr, *goal.probe_exprs])),
                            target_hypotheses=(h.hypothesis_id,),
                        )
                    )

        # 5d. Optional LLM / Heuristic proposer (only if we still need candidates and within budget)
        def _invoke_proposer(depth: int) -> None:
            if self.proposer is None or not tracker.can_add_hypothesis():
                return
            if depth > self.budget.max_recursion_depth:
                return
            if not tracker.can_call_llm():
                return
            tracker.usage.recursion_depth = max(tracker.usage.recursion_depth, depth)
            batch = self.proposer.propose(
                goal.description,
                workspace_facts,
                prior_evidence=experiments_run,
                rejected=hm.rejected_hypotheses(),
                recursion_depth=depth,
            )
            tracker.usage.tokens += batch.tokens_used
            tracker.usage.llm_calls += batch.llm_calls
            for g in batch.information_gaps:
                hm.add_gap(g)
            for exp in batch.experiments:
                if not any(e.experiment_id == exp.experiment_id for e in candidate_experiments):
                    candidate_experiments.append(exp)
            for h in batch.hypotheses:
                if not tracker.can_add_hypothesis():
                    break
                if hm.add_hypothesis(h):
                    tracker.usage.hypotheses += 1
                    if h.proposed_source and not any(e.experiment_id in h.predictions for e in candidate_experiments):
                        exp_id = f"exp_{h.hypothesis_id}"
                        h.predictions.setdefault(
                            exp_id,
                            Prediction(exp_id, expected_ok=True, expected_probes={goal.goal_check_expr: True}),
                        )
                        candidate_experiments.append(
                            ExperimentSpec(
                                experiment_id=exp_id,
                                label=f"Test {h.hypothesis_id}: {h.statement[:48]}",
                                action_source=h.proposed_source,
                                probe_exprs=tuple(dict.fromkeys([goal.goal_check_expr, *goal.probe_exprs])),
                                target_hypotheses=(h.hypothesis_id,),
                            )
                        )

        # Only call proposer up-front if transfer did not already supply a candidate,
        # OR if we have zero candidates yet (saves LLM calls when transfer succeeds!).
        if hm.count == 0:
            _invoke_proposer(depth=0)

        stages.append(
            StageTraceEntry(
                5,
                "Generate_Candidates",
                f"Generated {hm.count} candidate hypothesis(es) ({len(analogies_found)} analogy match(es)).",
                {"hypotheses": [h.hypothesis_id for h in hm.all_hypotheses()]},
            )
        )

        # --- Stages 6, 7, 8, 9: Discriminating experiment selection -> branch execution -> compare -> update ---
        retained_solution: Hypothesis | None = None
        retained_evidence: ExperimentResult | None = None
        budget_exhausted = False
        revision_round = 0

        while tracker.can_run_experiment():
            active = hm.active_hypotheses()
            # If we already have a retained candidate whose solution satisfies the goal, stop experimenting!
            for h in active:
                if h.status == "Retained" and h.proposed_source and h.support_refs:
                    ev_match = next((e for e in experiments_run if e.experiment_id == h.support_refs[-1]), None)
                    if ev_match and ev_match.ok and ev_match.observed_probes.get(goal.goal_check_expr) is True:
                        retained_solution = h
                        retained_evidence = ev_match
                        break
            if retained_solution is not None:
                break

            # Stage 6: Select discriminating experiment
            next_exp = select_discriminating_experiment(active, candidate_experiments, already_run_ids)
            if next_exp is None:
                # No remaining experiments — attempt bounded hypothesis revision / proposer round if budget allows
                revision_round += 1
                if self.proposer is not None and revision_round <= self.budget.max_recursion_depth and tracker.can_add_hypothesis():
                    prev_count = hm.count
                    _invoke_proposer(depth=revision_round)
                    if hm.count > prev_count:
                        continue
                break

            stages.append(
                StageTraceEntry(
                    6,
                    "Select_Experiment",
                    f"Selected experiment '{next_exp.experiment_id}' ({next_exp.label}).",
                )
            )

            # Stage 7: Execute experiment in disposable workspace branch
            already_run_ids.add(next_exp.experiment_id)
            tracker.usage.experiments += 1
            exp_res = self.runner.run_experiment(next_exp)
            tracker.usage.eval_steps += exp_res.steps_used
            experiments_run.append(exp_res)

            if not exp_res.ok and (exp_res.invariant_violated or exp_res.stall_reason):
                invalid_prevented += 1

            stages.append(
                StageTraceEntry(
                    7,
                    "Execute_Branch_Experiment",
                    f"Executed '{next_exp.experiment_id}' in disposable branch: ok={exp_res.ok}, stall={exp_res.stall_reason}.",
                    exp_res.to_dict(),
                )
            )

            # Stages 8 & 9: Compare predicted vs observed outcomes & reject/revise/retain
            targets = [
                h for h in active
                if next_exp.experiment_id in h.predictions or h.hypothesis_id in next_exp.target_hypotheses
            ]
            comparisons = []
            for h in targets:
                comp = hm.update_from_experiment(
                    h.hypothesis_id,
                    next_exp.experiment_id,
                    observed_ok=exp_res.ok,
                    observed_probes=exp_res.observed_probes,
                    invariant_violated=exp_res.invariant_violated,
                    stall_reason=exp_res.stall_reason,
                )
                comparisons.append(comp.to_dict())
                if h.origin == "Knowledge_Transfer" and h.source_schema_id:
                    self.knowledge_store.record_transfer_outcome(
                        h.source_schema_id,
                        goal.scenario_id,
                        similarity=float(h.metadata.get("similarity", 0.0)),
                        accepted=(comp.disposition == "Retained" and exp_res.observed_probes.get(goal.goal_check_expr) is True),
                        reason=comp.reason,
                    )
                    if comp.disposition == "Retained" and exp_res.observed_probes.get(goal.goal_check_expr) is True:
                        knowledge_transferred = True
                        transferred_schema_id = h.source_schema_id
                        existing_rels_reused += len(h.metadata.get("reused_relations", []))

            stages.append(
                StageTraceEntry(
                    8,
                    "Compare_Predicted_And_Observed",
                    f"Compared {len(comparisons)} hypothesis prediction(s) against simulated evidence.",
                    {"comparisons": comparisons},
                )
            )
            stages.append(
                StageTraceEntry(
                    9,
                    "Update_Hypotheses",
                    f"Active={len(hm.active_hypotheses())}, Rejected={len(hm.rejected_hypotheses())}.",
                )
            )

            if tracker.exceeded_reason() is not None:
                budget_exhausted = True
                break

        # Check if we still found no retained solution
        if retained_solution is None:
            if hm.information_gaps() or blocking_gaps:
                status = "Insufficient_Information"
                ep_label = EPISTEMIC_INSUFFICIENT
            elif budget_exhausted or tracker.exceeded_reason() is not None:
                status = "Budget_Exhausted"
                ep_label = EPISTEMIC_INSUFFICIENT
            else:
                status = "No_Valid_Solution"
                ep_label = EPISTEMIC_GENERATED
            return self._build_result(
                status=status,
                epistemic_label=ep_label,
                goal=goal,
                selected=None,
                executed=False,
                execution_ok=None,
                goal_satisfied=False,
                invalid_prevented=invalid_prevented,
                new_rels_generated=new_rels_generated,
                existing_rels_reused=existing_rels_reused,
                knowledge_transferred=knowledge_transferred,
                transferred_schema_id=transferred_schema_id,
                tracker=tracker,
                hm=hm,
                experiments_run=experiments_run,
                extracted_schemas=extracted_schemas,
                verified_conclusions=verified_conclusions,
                analogies_found=analogies_found,
                stages=stages,
            )

        # --- Stage 10: Construct proposed solution ---
        proposed_src = retained_solution.proposed_source
        stages.append(
            StageTraceEntry(
                10,
                "Construct_Proposed_Solution",
                f"Constructed proposed solution from retained hypothesis '{retained_solution.hypothesis_id}'.",
            )
        )

        # --- Stage 11: Validate solution against world constraints in isolated branch ---
        val_exp = ExperimentSpec(
            experiment_id=f"validate:{goal.scenario_id}:{retained_solution.hypothesis_id}",
            label="Final constraint & goal validation",
            action_source=proposed_src,
            probe_exprs=tuple(dict.fromkeys([goal.goal_check_expr, *goal.probe_exprs])),
            max_steps=min(self.budget.max_eval_steps, 50_000),
        )
        val_res = self.runner.run_experiment(val_exp)
        tracker.usage.eval_steps += val_res.steps_used
        experiments_run.append(val_res)
        val_goal_ok = bool(val_res.ok and val_res.observed_probes.get(goal.goal_check_expr) is True)
        if not val_goal_ok:
            invalid_prevented += 1
            stages.append(
                StageTraceEntry(
                    11,
                    "Validate_Against_Constraints",
                    f"Final validation FAILED (ok={val_res.ok}, stall={val_res.stall_reason}).",
                    val_res.to_dict(),
                )
            )
            return self._build_result(
                status="No_Valid_Solution",
                epistemic_label=EPISTEMIC_GENERATED,
                goal=goal,
                selected=retained_solution,
                executed=False,
                execution_ok=False,
                goal_satisfied=False,
                invalid_prevented=invalid_prevented,
                new_rels_generated=new_rels_generated,
                existing_rels_reused=existing_rels_reused,
                knowledge_transferred=knowledge_transferred,
                transferred_schema_id=transferred_schema_id,
                tracker=tracker,
                hm=hm,
                experiments_run=experiments_run,
                extracted_schemas=extracted_schemas,
                verified_conclusions=verified_conclusions,
                analogies_found=analogies_found,
                stages=stages,
            )

        hm.mark_verified(retained_solution.hypothesis_id, evidence_ref=val_res.experiment_id)
        new_rels_generated = int(retained_solution.metadata.get("new_relations_generated", 0))
        existing_rels_reused = max(existing_rels_reused, int(retained_solution.metadata.get("reused_relations_count", 0)))
        stages.append(
            StageTraceEntry(
                11,
                "Validate_Against_Constraints",
                "Solution passed all world invariants and satisfied goal predicate in isolated branch.",
                val_res.to_dict(),
            )
        )

        # --- Stage 12: Execute approved actions on live workspace ---
        executed = False
        execution_ok: bool | None = None
        goal_satisfied = False
        if approve_execution:
            exec_res = self.processor.execute(proposed_src)
            executed = True
            execution_ok = exec_res.ok
            if exec_res.ok:
                goal_probe = self.processor.execute(goal.goal_check_expr, preview=True)
                goal_satisfied = bool(goal_probe.ok and goal_probe.value is True)
            else:
                invalid_prevented += 1
            stages.append(
                StageTraceEntry(
                    12,
                    "Execute_Approved_Actions",
                    f"Executed approved solution on live workspace: ok={exec_res.ok}, goal_satisfied={goal_satisfied}.",
                )
            )
        else:
            stages.append(
                StageTraceEntry(
                    12,
                    "Execute_Approved_Actions",
                    "Execution deferred pending explicit approval (approve_execution=False).",
                )
            )

        # --- Stage 13: Record evidence and reusable knowledge ---
        verified_conclusions.append({
            "scenario_id": goal.scenario_id,
            "hypothesis_id": retained_solution.hypothesis_id,
            "statement": retained_solution.statement,
            "validation_experiment": val_res.experiment_id,
            "goal_satisfied": goal_satisfied if executed else val_goal_ok,
            "epistemic_label": EPISTEMIC_VERIFIED,
        })

        if self.knowledge_store.enabled and goal.schema_extractor is not None and (goal_satisfied or not approve_execution):
            schema = goal.schema_extractor(workspace_facts, retained_solution, val_res)
            if schema is not None:
                self.knowledge_store.record_entry(schema)
                extracted_schemas.append(schema)

        stages.append(
            StageTraceEntry(
                13,
                "Record_Evidence_And_Knowledge",
                f"Recorded {len(experiments_run)} simulated evidence item(s) and {len(extracted_schemas)} reusable schema(s).",
            )
        )

        final_status = "Verified_And_Executed" if (executed and goal_satisfied) else "Verified_Pending_Approval"
        return self._build_result(
            status=final_status,
            epistemic_label=EPISTEMIC_VERIFIED,
            goal=goal,
            selected=retained_solution,
            executed=executed,
            execution_ok=execution_ok,
            goal_satisfied=goal_satisfied,
            invalid_prevented=invalid_prevented,
            new_rels_generated=new_rels_generated,
            existing_rels_reused=existing_rels_reused,
            knowledge_transferred=knowledge_transferred,
            transferred_schema_id=transferred_schema_id,
            tracker=tracker,
            hm=hm,
            experiments_run=experiments_run,
            extracted_schemas=extracted_schemas,
            verified_conclusions=verified_conclusions,
            analogies_found=analogies_found,
            stages=stages,
        )

    def _inspect_workspace(self, goal: ReasoningGoal) -> dict[str, Any]:
        ws = self.processor.workspace
        probes: dict[str, Any] = {}
        for expr in goal.probe_exprs:
            r = self.processor.execute(expr, preview=True)
            probes[expr] = r.value if r.ok else {"stall": r.stall}
        return {
            "scenario_id": goal.scenario_id,
            "bindings": sorted(ws.root_env.bindings.keys()),
            "types": list(self.processor.active_workspace_types()),
            "invariants": [r.name for r in ws.invariant_engine.rules()],
            "probes": probes,
        }

    def _detect_missing_information(
        self,
        goal: ReasoningGoal,
        workspace_facts: Mapping[str, Any],
    ) -> list[InformationGap]:
        gaps: list[InformationGap] = []
        ws = self.processor.workspace

        # Check explicitly required facts
        for idx, req in enumerate(goal.required_facts):
            r = self.processor.execute(req, preview=True)
            if not r.ok:
                reason = (r.stall or {}).get("reason", "Unknown")
                kind = "Relation" if reason == "Missing_Field" else "Fact"
                gaps.append(
                    InformationGap(
                        gap_id=f"gap_req_{idx + 1}",
                        description=f"Required workspace expression '{req}' is unavailable ({reason}).",
                        missing_kind=kind,
                        suggested_query=f"Provide or define '{req}' before solving '{goal.scenario_id}'.",
                    )
                )
            elif r.value is None:
                gaps.append(
                    InformationGap(
                        gap_id=f"gap_null_{idx + 1}",
                        description=f"Required value '{req}' is Null (unmeasured / unknown).",
                        missing_kind="Measurement",
                        suggested_query=f"Measure or specify '{req}' to resolve ambiguity.",
                    )
                )
            elif isinstance(r.value, dict) and r.value.get("__uypo__") == "Approx":
                # Wide unmeasured Approx interval on a required parameter
                lo, hi = r.value.get("low", 0), r.value.get("high", 0)
                if hi > lo:
                    gaps.append(
                        InformationGap(
                            gap_id=f"gap_approx_{idx + 1}",
                            description=f"Required parameter '{req}' is uncertain ({lo}..{hi}).",
                            missing_kind="Measurement",
                            suggested_query=f"Narrow measurement of '{req}' (currently {lo}..{hi}).",
                        )
                    )
        return gaps

    def _build_result(
        self,
        *,
        status: str,
        epistemic_label: str,
        goal: ReasoningGoal,
        selected: Hypothesis | None,
        executed: bool,
        execution_ok: bool | None,
        goal_satisfied: bool,
        invalid_prevented: int,
        new_rels_generated: int,
        existing_rels_reused: int,
        knowledge_transferred: bool,
        transferred_schema_id: str | None,
        tracker: BudgetTracker,
        hm: HypothesisManager,
        experiments_run: Sequence[ExperimentResult],
        extracted_schemas: Sequence[KnowledgeEntry],
        verified_conclusions: Sequence[dict[str, Any]],
        analogies_found: Sequence[AnalogyHypothesis],
        stages: Sequence[StageTraceEntry],
    ) -> ReasoningResult:
        tracker.refresh_time()
        limitations = (
            "Simulated evidence holds strictly under the modeled workspace structures and active invariants; it does not establish unmodeled physical or empirical truth.",
            "Transferred schemas and structural analogies are treated as Generated_Hypothesis candidates and must be re-validated in every new scenario.",
            "Bounded search budgets may stop before finding an optimal solution if max_experiments, max_hypotheses, or max_eval_steps is reached.",
        )
        return ReasoningResult(
            status=status,
            epistemic_label=epistemic_label,
            scenario_id=goal.scenario_id,
            goal=goal.description,
            selected_hypothesis=selected.to_dict() if selected else None,
            proposed_solution_source=selected.proposed_source if selected else None,
            executed=executed,
            execution_ok=execution_ok,
            goal_satisfied=goal_satisfied,
            invalid_actions_prevented=invalid_prevented,
            new_relations_generated=new_rels_generated,
            existing_relations_reused=existing_rels_reused,
            knowledge_transferred=knowledge_transferred,
            transferred_schema_id=transferred_schema_id,
            budget_usage=tracker.usage.to_dict(),
            generated_hypotheses=tuple(h.to_dict() for h in hm.all_hypotheses()),
            simulated_evidence=tuple(e.to_dict() for e in experiments_run),
            inferred_knowledge=tuple(s.to_dict() for s in extracted_schemas),
            verified_conclusions=tuple(verified_conclusions),
            information_gaps=tuple(g.to_dict() for g in hm.information_gaps()),
            analogies_considered=tuple(a.to_dict() for a in analogies_found),
            stages=tuple(s.to_dict() for s in stages),
            limitations=limitations,
        )
