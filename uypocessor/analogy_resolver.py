"""Structural cross-domain analogy discovery producing testable hypotheses.

Compares domains across five axes:
1. Object structures & semantic field roles
2. Relation signatures & declared effects
3. Constraints & invariants
4. Transformations
5. Causal dependencies

EPISTEMIC INVARIANT: An analogy produces a testable ``AnalogyHypothesis``
(``epistemic_label="Generated_Hypothesis"``, ``establishes_equivalence=False``).
It NEVER automatically establishes factual equivalence between domains.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence, TYPE_CHECKING

from .hypothesis_manager import EPISTEMIC_GENERATED, Hypothesis, Prediction

if TYPE_CHECKING:
    from .processor import Processor


# Semantic role lexicon for cross-domain structural alignment
_ROLE_SYNONYMS: dict[str, set[str]] = {
    "node_buffer": {"reservoir", "tank", "warehouse", "depot", "intersection", "hub", "router", "switch", "node", "bank", "settlement", "barn"},
    "conduit": {"pipe", "channel", "route", "corridor", "road", "highway", "lane", "link", "wire", "bridge", "span", "raft", "ferry", "carrier", "cart"},
    "commodity": {"water", "fluid", "liters", "inventory", "stock", "goods", "crates", "supplies", "boards", "timber", "sheep", "traffic", "vehicles", "cars", "packets", "messages", "information", "data", "cargo"},
    "capacity": {"capacity", "max_capacity", "bandwidth", "max_load", "load_rating", "max_flow", "lanes", "throughput", "limit", "volume", "buoyancy"},
    "level": {"level", "liters", "stock_level", "queue", "queue_depth", "congestion", "density", "load", "weight", "pressure", "backlog"},
    "cost_time": {"latency", "delay", "travel_time", "duration", "time", "hours", "ticks", "deadline", "cost"},
    "obstacle": {"valve", "bottleneck", "chokepoint", "creek", "river", "valley", "flood", "gap", "closure", "damaged_bridge"},
}

_RELATION_ROLE_SYNONYMS: dict[str, set[str]] = {
    "transfer_flow": {"pump", "flow", "water", "transfer", "ship", "move", "route", "forward", "transmit", "cross", "shuttle", "traverse", "transport"},
    "check_capacity": {"can_water", "can_support", "can_ship", "can_route", "can_cross", "assess_supply", "check_bandwidth", "check_capacity"},
    "construct_conduit": {"build", "craft", "lay_pipe", "open_lane", "build_bridge", "build_span", "build_raft", "repair", "reinforce"},
    "buffer_store": {"store", "enqueue", "hold", "stage", "load", "unload", "stock"},
}


def _infer_roles(name: str, extra_tokens: Sequence[str] = (), lexicon: Mapping[str, set[str]] = _ROLE_SYNONYMS) -> set[str]:
    tokens = set()
    for raw in [name, *extra_tokens]:
        cleaned = str(raw).lower().replace("-", "_").replace(".", "_")
        tokens.add(cleaned)
        for part in cleaned.split("_"):
            if part:
                tokens.add(part)
    roles: set[str] = set()
    for role, syns in lexicon.items():
        if tokens & syns:
            roles.add(role)
    return roles


@dataclass(frozen=True)
class ObjectSchema:
    name: str
    fields: tuple[str, ...] = ()
    roles: tuple[str, ...] = ()

    @property
    def effective_roles(self) -> set[str]:
        return set(self.roles) | _infer_roles(self.name, self.fields, _ROLE_SYNONYMS)


@dataclass(frozen=True)
class RelationSchema:
    name: str
    target_type: str = ""
    arity: int = 1
    effect: str = "Write"
    roles: tuple[str, ...] = ()

    @property
    def effective_roles(self) -> set[str]:
        return set(self.roles) | _infer_roles(self.name, (self.target_type,), _RELATION_ROLE_SYNONYMS)


@dataclass(frozen=True)
class CausalLink:
    cause_role: str
    effect_role: str
    polarity: str = "Positive"  # "Positive" | "Negative" | "Blocking"
    label: str = ""


@dataclass(frozen=True)
class DomainModel:
    """Structural representation of a domain across all five analogy axes."""

    domain_name: str
    objects: tuple[ObjectSchema, ...] = ()
    relations: tuple[RelationSchema, ...] = ()
    constraints: tuple[str, ...] = ()       # e.g. ("conservation", "capacity_bound", "non_negative", "deadline")
    transformations: tuple[str, ...] = ()   # e.g. ("conserved_transfer", "split_batch", "route_via_conduit")
    causal_links: tuple[CausalLink, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "domain_name": self.domain_name,
            "objects": [{"name": o.name, "fields": list(o.fields), "roles": sorted(o.effective_roles)} for o in self.objects],
            "relations": [{"name": r.name, "arity": r.arity, "effect": r.effect, "roles": sorted(r.effective_roles)} for r in self.relations],
            "constraints": list(self.constraints),
            "transformations": list(self.transformations),
            "causal_links": [
                {"cause": c.cause_role, "effect": c.effect_role, "polarity": c.polarity, "label": c.label}
                for c in self.causal_links
            ],
        }


@dataclass(frozen=True)
class RoleCorrespondence:
    category: str  # "Object" | "Relation" | "Constraint" | "Transformation" | "Causal"
    source_symbol: str
    target_symbol: str
    shared_role: str
    score: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "source_symbol": self.source_symbol,
            "target_symbol": self.target_symbol,
            "shared_role": self.shared_role,
            "score": round(self.score, 4),
        }


@dataclass(frozen=True)
class StructuralMapping:
    """Scored structural alignment between a source domain and target domain."""

    analogy_id: str
    source_domain: str
    target_domain: str
    similarity_score: float
    axis_scores: dict[str, float]
    correspondences: tuple[RoleCorrespondence, ...]
    unmapped_source: tuple[str, ...]
    unmapped_target: tuple[str, ...]
    establishes_equivalence: bool = False  # ALWAYS False by epistemic invariant

    def to_dict(self) -> dict[str, Any]:
        return {
            "analogy_id": self.analogy_id,
            "source_domain": self.source_domain,
            "target_domain": self.target_domain,
            "similarity_score": round(self.similarity_score, 4),
            "axis_scores": {k: round(v, 4) for k, v in self.axis_scores.items()},
            "correspondences": [c.to_dict() for c in self.correspondences],
            "unmapped_source": list(self.unmapped_source),
            "unmapped_target": list(self.unmapped_target),
            "establishes_equivalence": False,
        }


@dataclass(frozen=True)
class AnalogyHypothesis:
    """Testable hypothesis generated from a structural analogy (NEVER factual equivalence)."""

    hypothesis_id: str
    analogy_id: str
    source_domain: str
    target_domain: str
    similarity_score: float
    statement: str
    proposed_transfer: str
    testable_prediction: str
    falsifier: str
    mapping: StructuralMapping
    epistemic_label: str = EPISTEMIC_GENERATED
    establishes_equivalence: bool = False

    def to_hypothesis(self, *, experiment_id: str = "", proposed_source: str = "") -> Hypothesis:
        preds: dict[str, Prediction] = {}
        if experiment_id:
            preds[experiment_id] = Prediction(
                experiment_id=experiment_id,
                expected_ok=True,
                rationale=self.testable_prediction,
            )
        return Hypothesis(
            hypothesis_id=self.hypothesis_id,
            statement=self.statement,
            proposed_source=proposed_source,
            origin="Analogy",
            epistemic_label=EPISTEMIC_GENERATED,
            predictions=preds,
            metadata={
                "analogy_id": self.analogy_id,
                "source_domain": self.source_domain,
                "target_domain": self.target_domain,
                "similarity_score": self.similarity_score,
                "falsifier": self.falsifier,
                "establishes_equivalence": False,
            },
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "analogy_id": self.analogy_id,
            "source_domain": self.source_domain,
            "target_domain": self.target_domain,
            "similarity_score": round(self.similarity_score, 4),
            "statement": self.statement,
            "proposed_transfer": self.proposed_transfer,
            "testable_prediction": self.testable_prediction,
            "falsifier": self.falsifier,
            "epistemic_label": self.epistemic_label,
            "establishes_equivalence": False,
        }


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


class AnalogyResolver:
    """Compares domain structures, signatures, constraints, transformations, and causal links."""

    def __init__(self, known_domains: Sequence[DomainModel] = ()) -> None:
        self._domains: dict[str, DomainModel] = {d.domain_name: d for d in known_domains}

    def register_domain(self, model: DomainModel) -> None:
        self._domains[model.domain_name] = model

    def list_domains(self) -> list[str]:
        return sorted(self._domains.keys())

    def compare(self, source: DomainModel, target: DomainModel) -> StructuralMapping:
        correspondences: list[RoleCorrespondence] = []
        mapped_src: set[str] = set()
        mapped_tgt: set[str] = set()

        # 1. Object role alignment
        obj_scores: list[float] = []
        used_tgt_objs: set[str] = set()
        for so in source.objects:
            s_roles = so.effective_roles
            best_t: ObjectSchema | None = None
            best_sc = 0.0
            best_shared: set[str] = set()
            for to in target.objects:
                if to.name in used_tgt_objs:
                    continue
                t_roles = to.effective_roles
                sc = _jaccard(s_roles, t_roles)
                if sc > best_sc:
                    best_sc = sc
                    best_t = to
                    best_shared = s_roles & t_roles
            if best_t is not None and best_sc > 0:
                used_tgt_objs.add(best_t.name)
                mapped_src.add(f"Object:{so.name}")
                mapped_tgt.add(f"Object:{best_t.name}")
                correspondences.append(
                    RoleCorrespondence("Object", so.name, best_t.name, ",".join(sorted(best_shared)), best_sc)
                )
                obj_scores.append(best_sc)
        obj_axis = sum(obj_scores) / max(len(source.objects), len(target.objects), 1)

        # 2. Relation signature & effect alignment
        rel_scores: list[float] = []
        used_tgt_rels: set[str] = set()
        for sr in source.relations:
            s_roles = sr.effective_roles
            best_tr: RelationSchema | None = None
            best_sc = 0.0
            best_shared = set()
            for tr in target.relations:
                if tr.name in used_tgt_rels:
                    continue
                role_sim = _jaccard(s_roles, tr.effective_roles)
                eff_bonus = 0.25 if sr.effect == tr.effect else 0.0
                arity_bonus = 0.15 if sr.arity == tr.arity else 0.0
                sc = min(1.0, role_sim * 0.6 + eff_bonus + arity_bonus) if role_sim > 0 else 0.0
                if sc > best_sc:
                    best_sc = sc
                    best_tr = tr
                    best_shared = s_roles & tr.effective_roles
            if best_tr is not None and best_sc > 0:
                used_tgt_rels.add(best_tr.name)
                mapped_src.add(f"Relation:{sr.name}")
                mapped_tgt.add(f"Relation:{best_tr.name}")
                correspondences.append(
                    RoleCorrespondence("Relation", sr.name, best_tr.name, ",".join(sorted(best_shared)), best_sc)
                )
                rel_scores.append(best_sc)
        rel_axis = sum(rel_scores) / max(len(source.relations), len(target.relations), 1)

        # 3. Constraints alignment
        s_cons = {c.lower() for c in source.constraints}
        t_cons = {c.lower() for c in target.constraints}
        for shared_c in sorted(s_cons & t_cons):
            correspondences.append(RoleCorrespondence("Constraint", shared_c, shared_c, shared_c, 1.0))
        con_axis = _jaccard(s_cons, t_cons)

        # 4. Transformations alignment
        s_trans = {t.lower() for t in source.transformations}
        t_trans = {t.lower() for t in target.transformations}
        for shared_t in sorted(s_trans & t_trans):
            correspondences.append(RoleCorrespondence("Transformation", shared_t, shared_t, shared_t, 1.0))
        trans_axis = _jaccard(s_trans, t_trans)

        # 5. Causal dependency alignment
        s_causal = {(c.cause_role, c.effect_role, c.polarity) for c in source.causal_links}
        t_causal = {(c.cause_role, c.effect_role, c.polarity) for c in target.causal_links}
        for c_role, e_role, pol in sorted(s_causal & t_causal):
            tag = f"{c_role}->{e_role}({pol})"
            correspondences.append(RoleCorrespondence("Causal", tag, tag, tag, 1.0))
        causal_axis = len(s_causal & t_causal) / len(s_causal | t_causal) if (s_causal | t_causal) else 0.0

        axis_scores = {
            "objects": obj_axis,
            "relations": rel_axis,
            "constraints": con_axis,
            "transformations": trans_axis,
            "causality": causal_axis,
        }
        # Weighted structural similarity emphasizing constraints, transformations, and causality
        similarity = (
            0.22 * obj_axis
            + 0.18 * rel_axis
            + 0.22 * con_axis
            + 0.18 * trans_axis
            + 0.20 * causal_axis
        )

        unmapped_src = tuple(
            [f"Object:{o.name}" for o in source.objects if f"Object:{o.name}" not in mapped_src]
            + [f"Relation:{r.name}" for r in source.relations if f"Relation:{r.name}" not in mapped_src]
        )
        unmapped_tgt = tuple(
            [f"Object:{o.name}" for o in target.objects if f"Object:{o.name}" not in mapped_tgt]
            + [f"Relation:{r.name}" for r in target.relations if f"Relation:{r.name}" not in mapped_tgt]
        )

        return StructuralMapping(
            analogy_id=f"ana:{source.domain_name}->{target.domain_name}",
            source_domain=source.domain_name,
            target_domain=target.domain_name,
            similarity_score=similarity,
            axis_scores=axis_scores,
            correspondences=tuple(correspondences),
            unmapped_source=unmapped_src,
            unmapped_target=unmapped_tgt,
            establishes_equivalence=False,
        )

    def propose_analogy_hypothesis(
        self,
        source: DomainModel,
        target: DomainModel,
        *,
        source_principle: str = "",
        hypothesis_id: str | None = None,
    ) -> AnalogyHypothesis:
        """Turn a structural comparison into a falsifiable AnalogyHypothesis (never factual truth)."""
        mapping = self.compare(source, target)
        obj_pairs = [
            f"{c.source_symbol} <-> {c.target_symbol} ({c.shared_role})"
            for c in mapping.correspondences
            if c.category == "Object"
        ]
        shared_cons = [c.shared_role for c in mapping.correspondences if c.category == "Constraint"]
        principle = source_principle or (
            f"Constrained flow / capacity rules ({', '.join(shared_cons) or 'structural transfer'})"
        )
        hid = hypothesis_id or f"hyp_ana_{source.domain_name}_{target.domain_name}"
        statement = (
            f"By structural analogy (score={mapping.similarity_score:.2f}) from {source.domain_name} "
            f"to {target.domain_name} [{'; '.join(obj_pairs[:4])}], {principle} may transfer as a candidate model."
        )
        prediction = (
            f"In a disposable {target.domain_name} branch, applying the mapped transformation respects "
            f"constraints ({', '.join(shared_cons) or 'domain invariants'}) without violating capacity or conservation."
        )
        falsifier = (
            f"Refuted if a disposable {target.domain_name} branch experiment violates a target invariant "
            f"or reveals a domain-specific property not shared with {source.domain_name} "
            f"(unmapped target features: {', '.join(mapping.unmapped_target) or 'none'})."
        )
        return AnalogyHypothesis(
            hypothesis_id=hid,
            analogy_id=mapping.analogy_id,
            source_domain=source.domain_name,
            target_domain=target.domain_name,
            similarity_score=mapping.similarity_score,
            statement=statement,
            proposed_transfer=principle,
            testable_prediction=prediction,
            falsifier=falsifier,
            mapping=mapping,
            epistemic_label=EPISTEMIC_GENERATED,
            establishes_equivalence=False,
        )

    def find_analogies(
        self,
        target: DomainModel,
        *,
        min_similarity: float = 0.25,
        top_k: int = 3,
    ) -> list[AnalogyHypothesis]:
        """Rank known domains by structural analogy to ``target`` and return testable hypotheses."""
        results: list[AnalogyHypothesis] = []
        for dom in self._domains.values():
            if dom.domain_name == target.domain_name:
                continue
            hyp = self.propose_analogy_hypothesis(dom, target)
            if hyp.similarity_score >= min_similarity:
                results.append(hyp)
        results.sort(key=lambda h: (-h.similarity_score, h.source_domain))
        return results[:top_k]


def extract_domain_model_from_processor(processor: Processor, domain_name: str = "Workspace") -> DomainModel:
    """Build a DomainModel directly from a live Processor workspace's structures, relations, and invariants."""
    ws = processor.workspace
    objects: list[ObjectSchema] = []
    for sdef in sorted(ws.structures.values(), key=lambda s: s.qualified_name):
        if sdef.module_name in ("Master_Dictionary", "Invariant_Dictionary", "Constraint_Dictionary"):
            continue
        objects.append(ObjectSchema(name=sdef.name, fields=tuple(sorted(sdef.fields.keys()))))

    relations: list[RelationSchema] = []
    for (_t, rname), rdef in sorted(ws.relations.items()):
        if rdef.module_name in ("Master_Dictionary", "Invariant_Dictionary", "Constraint_Dictionary"):
            continue
        eff = rdef.effects[0] if rdef.effects else "Write"
        relations.append(RelationSchema(name=rname, target_type=rdef.target_type, arity=len(rdef.decl.params), effect=eff))

    constraints: set[str] = set()
    for rule in ws.invariant_engine.rules():
        constraints.add(rule.kind.lower())
        if "capacity" in rule.name.lower() or "load" in rule.name.lower() or "limit" in rule.name.lower():
            constraints.add("capacity_bound")
        if "conser" in rule.name.lower() or rule.kind == "Conservation":
            constraints.add("conservation")
        if "deadline" in rule.name.lower() or rule.kind == "Temporal":
            constraints.add("deadline")

    transformations: set[str] = set()
    for r in relations:
        transformations.update(r.effective_roles)

    return DomainModel(
        domain_name=domain_name,
        objects=tuple(objects),
        relations=tuple(relations),
        constraints=tuple(sorted(constraints)),
        transformations=tuple(sorted(transformations)),
    )


def build_canonical_flow_domains() -> dict[str, DomainModel]:
    """Return the four canonical flow-network domains for cross-domain analogy evaluation:

    - Hydraulics (Water moving through pipes)
    - Logistics (Inventory moving through warehouses)
    - Traffic (Vehicles moving through roads)
    - Packet_Network (Information moving through networks)
    """
    common_causal = (
        CausalLink("capacity", "throughput", "Positive", "Higher conduit capacity raises max flow"),
        CausalLink("inflow", "level", "Positive", "Higher inflow increases buffer accumulation"),
        CausalLink("outflow", "level", "Negative", "Higher outflow drains buffer level"),
        CausalLink("level", "congestion", "Positive", "Overflowing buffer causes backpressure/delay"),
    )
    return {
        "Hydraulics": DomainModel(
            domain_name="Hydraulics",
            objects=(
                ObjectSchema("Reservoir", ("Liters", "Capacity", "Pressure"), ("node_buffer", "level", "capacity")),
                ObjectSchema("Pipe", ("Flow_Rate", "Max_Flow", "Valve_Open"), ("conduit", "capacity")),
                ObjectSchema("Water_Volume", ("Liters",), ("commodity",)),
            ),
            relations=(
                RelationSchema("Pump_Water", "Pipe", arity=2, effect="Write", roles=("transfer_flow",)),
                RelationSchema("Can_Flow", "Pipe", arity=1, effect="Read", roles=("check_capacity",)),
            ),
            constraints=("conservation", "capacity_bound", "non_negative", "pressure_limit"),
            transformations=("transfer_flow", "split_flow", "buffer_store"),
            causal_links=common_causal,
        ),
        "Logistics": DomainModel(
            domain_name="Logistics",
            objects=(
                ObjectSchema("Warehouse", ("Stock_Level", "Capacity"), ("node_buffer", "level", "capacity")),
                ObjectSchema("Shipping_Route", ("Throughput", "Transit_Time"), ("conduit", "capacity", "cost_time")),
                ObjectSchema("Inventory_Batch", ("Units",), ("commodity",)),
            ),
            relations=(
                RelationSchema("Ship_Inventory", "Shipping_Route", arity=2, effect="Write", roles=("transfer_flow",)),
                RelationSchema("Assess_Capacity", "Shipping_Route", arity=1, effect="Read", roles=("check_capacity",)),
            ),
            constraints=("conservation", "capacity_bound", "non_negative", "deadline"),
            transformations=("transfer_flow", "split_flow", "buffer_store"),
            causal_links=common_causal,
        ),
        "Traffic": DomainModel(
            domain_name="Traffic",
            objects=(
                ObjectSchema("Intersection", ("Queue_Length", "Capacity"), ("node_buffer", "level", "capacity")),
                ObjectSchema("Road_Segment", ("Lanes", "Max_Flow", "Travel_Time"), ("conduit", "capacity", "cost_time")),
                ObjectSchema("Vehicle_Stream", ("Vehicles",), ("commodity",)),
            ),
            relations=(
                RelationSchema("Route_Vehicles", "Road_Segment", arity=2, effect="Write", roles=("transfer_flow",)),
                RelationSchema("Check_Road_Capacity", "Road_Segment", arity=1, effect="Read", roles=("check_capacity",)),
            ),
            constraints=("conservation", "capacity_bound", "non_negative", "latency_bound"),
            transformations=("transfer_flow", "split_flow", "buffer_store"),
            causal_links=common_causal,
        ),
        "Packet_Network": DomainModel(
            domain_name="Packet_Network",
            objects=(
                ObjectSchema("Router", ("Queue_Depth", "Buffer_Capacity"), ("node_buffer", "level", "capacity")),
                ObjectSchema("Network_Link", ("Bandwidth", "Latency"), ("conduit", "capacity", "cost_time")),
                ObjectSchema("Packet_Stream", ("Packets",), ("commodity",)),
            ),
            relations=(
                RelationSchema("Forward_Packets", "Network_Link", arity=2, effect="Write", roles=("transfer_flow",)),
                RelationSchema("Check_Bandwidth", "Network_Link", arity=1, effect="Read", roles=("check_capacity",)),
            ),
            constraints=("conservation", "capacity_bound", "non_negative", "latency_bound"),
            transformations=("transfer_flow", "split_flow", "buffer_store"),
            causal_links=common_causal,
        ),
    }
