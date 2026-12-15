"""Controlled atomic installation of reviewed v7 relations into the workspace extension registry.

Strict invariants enforced:
1. Installation requires valid review authorization verified under SQLite's
   ``BEGIN IMMEDIATE`` write lock via ``relation_reviewer.verify_for_installation``.
2. Original dictionaries on disk are NEVER modified; existing dictionary
   relations and structure fields can NEVER be silently overwritten.
3. Installation records full provenance, source hash, dependencies, validation
   evidence, and review decision atomically alongside the replayable journal.
4. Retrying the original unresolved expression is explicit opt-in and guarded
   against duplicate side-effect execution.
"""
from __future__ import annotations

from dataclasses import dataclass, fields as dc_fields
import hashlib
import json
from typing import Any, TYPE_CHECKING
import uuid

from . import uypo_parser as ast
from .evaluator import RelationDef, UypoModule, stable_ids
from .relation_generator import Candidate
from .relation_history import utc_now_iso
from .relation_registry import InstalledRelation
from .relation_reviewer import Review, ReviewError, verify_for_installation
from .relation_validator import Trial
from .uypo_writer import format_node

if TYPE_CHECKING:
    from .processor import Processor, Result


class InstallationError(ValueError):
    """A candidate relation failed authorization, collision, or transactional installation checks."""


@dataclass(frozen=True)
class KernelInstallPolicy:
    """Kernel-configurable authorization and safety policy for relation installation."""

    require_review: bool = True
    allowed_effects: tuple[str, ...] = ("Pure", "Read")
    allow_overwrite_original: bool = False
    extension_dictionary: str = "Workspace_Extensions"
    allow_side_effect_retry: bool = False


@dataclass(frozen=True)
class InstallResult:
    """Structured result returned by ``install_relation()``."""

    ok: bool
    state: str
    revision: int
    relation: InstalledRelation | None = None
    retry_result: Any = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "state": self.state,
            "revision": self.revision,
            "relation": self.relation.to_dict() if self.relation else None,
            "retry_ok": self.retry_result.ok if self.retry_result is not None else None,
            "retry_value": self.retry_result.value if self.retry_result is not None else None,
            "error": self.error,
        }


def extract_relation_dependencies(processor: Processor, source: str, receiver_type: str) -> dict[str, Any]:
    """Inspect a relation AST for referenced modules, aliases, and Self.<relation> calls."""
    parsed = processor.parser.parse(source, mode="Strict")
    rel_calls: set[str] = set()
    used_prefixes: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, ast.CallExpr):
            if isinstance(node.callee, ast.AttrAccess):
                if isinstance(node.callee.target, ast.VarRef):
                    tname = node.callee.target.name
                    if tname == "Self":
                        rel_calls.add(f"{receiver_type}.{node.callee.attr}")
                    else:
                        used_prefixes.add(tname)
            walk(node.callee)
            walk(node.args)
        elif isinstance(node, tuple):
            for item in node:
                walk(item)
        elif isinstance(node, ast.ASTNode):
            for f in dc_fields(node):
                if f.name != "span":
                    walk(getattr(node, f.name))

    if parsed.ok and parsed.program:
        walk(parsed.program.statements)

    pins = processor._pins()
    owner_mod = receiver_type.split(".")[0]
    aliases: dict[str, str] = {}
    used_modules: dict[str, Any] = {}
    if owner_mod in pins:
        used_modules[owner_mod] = pins[owner_mod]
    for bind_name, val in processor.workspace.root_env.bindings.items():
        if isinstance(val, UypoModule) and val.name in pins:
            if bind_name in used_prefixes or val.name == owner_mod:
                aliases[val.name] = bind_name
                used_modules[val.name] = pins[val.name]

    return {
        "modules": used_modules,
        "aliases": aliases,
        "relations": sorted(rel_calls),
    }


def _call_has_side_effect_args(processor: Processor, call_source: str) -> bool:
    """Return True if any argument inside ``call_source`` contains a non-Read/non-Pure call."""
    parsed = processor.parser.parse(call_source, mode="Strict")
    if not parsed.ok or not parsed.program or len(parsed.program.statements) != 1:
        return True
    stmt = parsed.program.statements[0]
    if not isinstance(stmt, ast.CallExpr):
        return True

    def has_nested_call(node: Any) -> bool:
        if isinstance(node, ast.CallExpr):
            return True
        if isinstance(node, tuple):
            return any(has_nested_call(item) for item in node)
        if isinstance(node, ast.ASTNode):
            return any(has_nested_call(getattr(node, f.name)) for f in dc_fields(node) if f.name != "span")
        return False

    return any(has_nested_call(arg.value) for arg in stmt.args)


def install_relation(
    processor: Processor,
    candidate: Candidate,
    trial: Trial,
    review: Review | None,
    *,
    policy: KernelInstallPolicy | None = None,
    retry: bool = False,
    allow_side_effects: bool = False,
) -> InstallResult:
    """Atomically install an approved relation into the workspace extension registry and journal."""
    active_policy = policy or KernelInstallPolicy()

    if processor.db.in_transaction:
        raise InstallationError("Finish the active SQLite transaction before installing a relation.")
    if candidate.effect not in active_policy.allowed_effects:
        raise InstallationError(
            f"Relation effect {candidate.effect!r} is not allowed by active kernel policy ({active_policy.allowed_effects})."
        )
    if active_policy.require_review and review is None:
        raise InstallationError("Kernel policy requires an explicit Accept review before installation.")

    parsed = processor.parser.parse(candidate.source, mode="Strict")
    if not parsed.ok or parsed.program is None or len(parsed.program.statements) != 1:
        raise InstallationError("Candidate source is not a single valid Strict Uypocode relation declaration.")
    decl = parsed.program.statements[0]
    if not isinstance(decl, ast.RelationDecl):
        raise InstallationError("Candidate source must be a Relation declaration.")

    receiver_type = candidate.request.receiver_type
    member = candidate.request.member
    relation_key = f"{receiver_type}.{member}"
    canonical_source = format_node(decl)
    source_hash = hashlib.sha256(canonical_source.encode("utf-8")).hexdigest()

    dirty = True
    installed_rec: InstalledRelation | None = None
    try:
        with processor.db:
            processor.db.execute("BEGIN IMMEDIATE")
            processor._sync()

            # 1. Verify review authorization, evidence, identity, revision, and context under lock
            if active_policy.require_review:
                try:
                    authorized = verify_for_installation(processor, candidate, trial, review)
                except ReviewError as exc:
                    raise InstallationError(str(exc)) from exc
                if not authorized:
                    raise InstallationError(
                        "Review authorization failed verification (unaccepted, stale, or mismatched evidence/reviewer)."
                    )
            else:
                if not trial.verify_evidence(candidate) or trial.next_step != "Request_Review":
                    raise InstallationError("Validation trial evidence failed verification.")

            # 2. Protect original dictionaries & existing structure fields from silent replacement
            ws = processor.workspace
            struct_lookup_name = receiver_type[len("Session."):] if receiver_type.startswith("Session.") else receiver_type
            sdef = ws.resolve_structure(struct_lookup_name)
            if sdef is None:
                raise InstallationError(f"Target structure {receiver_type!r} is not present in workspace.")
            if member in processor.loader.evaluator._collect_struct_fields(sdef):
                raise InstallationError(f"Cannot shadow existing field '{member}' on {receiver_type}.")
            existing_rel = ws.resolve_relation(sdef, member)
            if existing_rel is not None and not active_policy.allow_overwrite_original:
                raise InstallationError(
                    f"Relation '{relation_key}' already exists in '{existing_rel.module_name}'; "
                    "silent replacement of existing definitions is forbidden."
                )

            # 3. Extract dependencies & compute next version
            deps = extract_relation_dependencies(processor, canonical_source, receiver_type)
            version = processor.relation_registry.next_version(relation_key)
            now = utc_now_iso()

            # 4. Evaluate declaration onto live workspace & append to deterministic replay journal
            seed = uuid.uuid5(processor._session, f"install:{processor.revision}:{relation_key}:v{version}:{source_hash}").hex
            eval_res = processor._evaluate(parsed.program, seed, processor.max_steps)
            if not eval_res.ok:
                raise InstallationError(f"Failed to install relation into workspace: {eval_res.stall}")

            # Tag live RelationDef with extension dictionary & version metadata for telemetry
            live_rel = ws.resolve_relation(sdef, member)
            if isinstance(live_rel, RelationDef):
                live_rel.module_name = active_policy.extension_dictionary
                setattr(live_rel, "_installed_relation_key", relation_key)
                setattr(live_rel, "_installed_version", version)

            cursor = processor.db.execute(
                "INSERT INTO uypo_programs(seed, source, pins, budget, boot) VALUES (?, ?, ?, ?, 0)",
                (seed, canonical_source, json.dumps(processor._pins()), processor.max_steps),
            )
            journal_seq = int(cursor.lastrowid)

            review_dict = review.to_dict() if review is not None else {
                "Candidate_ID": candidate.candidate_id,
                "Trial_ID": trial.trial_id,
                "Decision": "Policy_Auto",
                "Reviewer": "kernel_policy",
            }
            evidence_dict = json.loads(trial.evidence)
            request_dict = candidate.to_dict()["Request"]

            installed_rec = InstalledRelation(
                relation_key=relation_key,
                version=version,
                receiver_type=receiver_type,
                member=member,
                extension_dict=active_policy.extension_dictionary,
                state="Active",
                source=canonical_source,
                source_hash=source_hash,
                effect=candidate.effect,
                origin=candidate.origin,
                candidate_id=candidate.candidate_id,
                trial_id=trial.trial_id,
                review=review_dict,
                evidence=evidence_dict,
                dependencies=deps,
                request=request_dict,
                journal_seq=journal_seq,
                installed_at=now,
                updated_at=now,
                superseded_by=None,
                notes="Installed via verified v7 review lifecycle.",
            )
            processor.relation_registry.insert(installed_rec, commit=False)
            processor.relation_history.init_metrics(relation_key, version, commit=False)
            actor = review_dict.get("Reviewer", "system")
            processor.relation_history.record_event(
                relation_key,
                version=version,
                candidate_id=candidate.candidate_id,
                state="Installed",
                actor=actor,
                detail={"source_hash": source_hash, "journal_seq": journal_seq, "extension_dict": active_policy.extension_dictionary},
                commit=False,
            )
            processor.relation_history.record_event(
                relation_key,
                version=version,
                candidate_id=candidate.candidate_id,
                state="Active",
                actor=actor,
                detail={"journal_seq": journal_seq},
                commit=False,
            )

        processor.revision = installed_rec.journal_seq
        # Consume session review authority so the same receipt cannot be replayed
        processor._review_receipt = None
        processor._last_relation_miss = None
        dirty = False
    finally:
        if dirty:
            processor._reset()
            processor._sync()

    # 5. Optional controlled retry of the original unresolved expression (guarded against duplicate side effects)
    retry_result = None
    if retry:
        call_src = candidate.request.call_source
        retry_key = f"{candidate.candidate_id}:{call_src}"
        if retry_key in processor._retried_calls:
            raise InstallationError("Original expression was already retried; duplicate execution prevented.")
        if _call_has_side_effect_args(processor, call_src) and not (allow_side_effects or active_policy.allow_side_effect_retry):
            raise InstallationError(
                "Original expression contains nested call arguments that may have side effects; "
                "pass allow_side_effects=True explicitly to retry."
            )
        processor._retried_calls.add(retry_key)
        retry_result = processor.execute(call_src)

    return InstallResult(
        ok=True,
        state="Active",
        revision=processor.revision,
        relation=installed_rec,
        retry_result=retry_result,
    )
