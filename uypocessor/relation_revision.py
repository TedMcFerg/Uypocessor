"""Revision, deprecation, revocation, rollback, and dependency invalidation for installed relations.

Preserves deterministic replay and original dictionaries while allowing
controlled evolution of workspace extension relations across restarts.
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Sequence, TYPE_CHECKING
import uuid

from . import uypo_parser as ast
from .evaluator import BoundMethod, RelationDef, UypoStall, stable_ids, to_plain_data, uypo_equals
from .relation_generator import _digest
from .relation_history import utc_now_iso
from .relation_installer import KernelInstallPolicy, extract_relation_dependencies
from .relation_registry import InstalledRelation
from .relation_validator import _fixture, _matches, _state
from .uypo_writer import format_node

if TYPE_CHECKING:
    from .processor import Processor


class RevisionError(ValueError):
    """A deprecation, revocation, rollback, or revision request could not be completed."""


def _default_actor(processor: Processor, actor: str | None) -> str:
    if actor and actor.strip():
        return actor.strip()
    if hasattr(os, "geteuid"):
        return f"local:uid:{os.geteuid()}"
    try:
        return os.getlogin()
    except OSError:
        return "local_user"


def _struct_qualified_name(processor: Processor, receiver_type: str) -> str:
    lookup = receiver_type[len("Session."):] if receiver_type.startswith("Session.") else receiver_type
    sdef = processor.workspace.resolve_structure(lookup)
    return sdef.qualified_name if sdef is not None else lookup


def deprecate_relation(
    processor: Processor,
    relation_key: str,
    *,
    reason: str = "",
    actor: str | None = None,
) -> InstalledRelation:
    """Mark an active installed relation as Deprecated (still callable until revoked/superseded)."""
    if processor.db.in_transaction:
        raise RevisionError("Finish the active transaction before deprecating a relation.")
    current = processor.relation_registry.get_active(relation_key)
    if current is None:
        raise RevisionError(f"No active installed relation found for {relation_key!r}.")
    if current.state == "Deprecated":
        return current
    who = _default_actor(processor, actor)
    with processor.db:
        processor.db.execute("BEGIN IMMEDIATE")
        updated = processor.relation_registry.update_state(
            current.relation_key,
            current.version,
            "Deprecated",
            notes=reason or "Deprecated by user.",
            commit=False,
        )
        processor.relation_history.record_event(
            current.relation_key,
            version=current.version,
            candidate_id=current.candidate_id,
            state="Deprecated",
            actor=who,
            detail={"reason": reason or "Deprecated by user."},
            commit=False,
        )
    return updated


def revoke_relation(
    processor: Processor,
    relation_key: str,
    *,
    version: int | None = None,
    reason: str = "",
    cascade_dependents: bool = True,
    actor: str | None = None,
) -> dict[str, Any]:
    """Revoke an installed relation and invalidate dependent workspace relations atomically.

    Original dictionaries are never touched; revoking removes the installed
    relation from the live workspace and ensures it remains absent after restart.
    """
    if processor.db.in_transaction:
        raise RevisionError("Finish the active transaction before revoking a relation.")
    target = (
        processor.relation_registry.get_version(relation_key, version)
        if version is not None
        else processor.relation_registry.get_active(relation_key)
    )
    if target is None:
        raise RevisionError(f"No installed relation found for {relation_key!r}.")

    who = _default_actor(processor, actor)
    invalidated: list[dict[str, Any]] = []

    with processor.db:
        processor.db.execute("BEGIN IMMEDIATE")
        processor.relation_registry.update_state(
            target.relation_key,
            target.version,
            "Revoked",
            notes=reason or "Revoked by user.",
            commit=False,
        )
        processor.relation_history.record_event(
            target.relation_key,
            version=target.version,
            candidate_id=target.candidate_id,
            state="Revoked",
            actor=who,
            detail={"reason": reason or "Revoked by user."},
            commit=False,
        )

        # Dependency invalidation: cascade through any installed relations referencing this one
        queue = list(processor.relation_registry.find_dependents(target.relation_key))
        visited = {target.relation_key}
        while queue:
            dep = queue.pop(0)
            if dep.relation_key in visited:
                continue
            visited.add(dep.relation_key)
            next_state = "Revoked" if cascade_dependents else "Deprecated"
            note = f"Invalidated because dependency {target.relation_key} v{target.version} was revoked."
            processor.relation_registry.update_state(
                dep.relation_key,
                dep.version,
                next_state,
                notes=note,
                commit=False,
            )
            processor.relation_history.record_event(
                dep.relation_key,
                version=dep.version,
                candidate_id=dep.candidate_id,
                state=next_state,
                actor=who,
                detail={"reason": note, "dependency": target.relation_key},
                commit=False,
            )
            invalidated.append({
                "relation_key": dep.relation_key,
                "version": dep.version,
                "new_state": next_state,
                "reason": note,
            })
            if cascade_dependents:
                queue.extend(processor.relation_registry.find_dependents(dep.relation_key))

    # Synchronize live workspace registry cleanly
    processor._apply_registry_overlay()
    return {
        "ok": True,
        "revoked": {"relation_key": target.relation_key, "version": target.version, "state": "Revoked"},
        "invalidated_dependents": invalidated,
    }


def rollback_relation(
    processor: Processor,
    relation_key: str,
    *,
    target_version: int | None = None,
    reason: str = "",
    actor: str | None = None,
) -> dict[str, Any]:
    """Roll back an installed relation to an earlier installed version (survives restarts)."""
    if processor.db.in_transaction:
        raise RevisionError("Finish the active transaction before rolling back a relation.")
    all_versions = processor.relation_registry.versions(relation_key)
    if len(all_versions) < 2 and target_version is None:
        raise RevisionError(f"Relation {relation_key!r} has no earlier version to roll back to.")

    current = processor.relation_registry.get_active(relation_key)
    if target_version is not None:
        restore_rec = processor.relation_registry.get_version(relation_key, target_version)
    else:
        prior = [v for v in all_versions if current is None or v.version < current.version]
        restore_rec = prior[-1] if prior else None

    if restore_rec is None:
        raise RevisionError(f"Target rollback version not found for {relation_key!r}.")

    who = _default_actor(processor, actor)
    with processor.db:
        processor.db.execute("BEGIN IMMEDIATE")
        for rec in all_versions:
            if rec.version > restore_rec.version and rec.state != "Revoked":
                processor.relation_registry.update_state(
                    rec.relation_key,
                    rec.version,
                    "Revoked",
                    notes=reason or f"Rolled back to v{restore_rec.version}.",
                    commit=False,
                )
                processor.relation_history.record_event(
                    rec.relation_key,
                    version=rec.version,
                    candidate_id=rec.candidate_id,
                    state="Revoked",
                    actor=who,
                    detail={"reason": reason or f"Rolled back to v{restore_rec.version}."},
                    commit=False,
                )
        restored = processor.relation_registry.update_state(
            restore_rec.relation_key,
            restore_rec.version,
            "Active",
            notes=reason or f"Restored via rollback.",
            commit=False,
        )
        processor.relation_history.record_event(
            restored.relation_key,
            version=restored.version,
            candidate_id=restored.candidate_id,
            state="Active",
            actor=who,
            detail={"reason": reason or "Restored via rollback.", "rollback": True},
            commit=False,
        )

    processor._apply_registry_overlay()
    return {
        "ok": True,
        "restored": restored.to_dict(),
    }


def revise_relation(
    processor: Processor,
    relation_key: str,
    new_source: str,
    *,
    example: dict[str, Any],
    counterexample: dict[str, Any],
    boundaries: Sequence[dict[str, Any]] = (),
    receiver_name: str | None = None,
    origin: str = "Human",
    reason: str = "",
    actor: str | None = None,
    policy: KernelInstallPolicy | None = None,
) -> dict[str, Any]:
    """Validate and install a new version of an existing installed relation, deprecating the old version."""
    if processor.db.in_transaction:
        raise RevisionError("Finish the active transaction before revising a relation.")
    active_policy = policy or KernelInstallPolicy()
    current = processor.relation_registry.get_active(relation_key)
    if current is None:
        raise RevisionError(f"No active installed relation found for {relation_key!r}.")

    parsed = processor.parser.parse(new_source, mode="Strict")
    if not parsed.ok or parsed.program is None or len(parsed.program.statements) != 1:
        raise RevisionError("Revised source must be a single valid Strict Uypocode Relation declaration.")
    decl = parsed.program.statements[0]
    if not isinstance(decl, ast.RelationDecl):
        raise RevisionError("Revised source must be a Relation declaration.")
    if len(decl.modifiers) != 1 or decl.modifiers[0].name not in active_policy.allowed_effects:
        raise RevisionError(f"Revised relation must declare an allowed effect in {active_policy.allowed_effects}.")
    effect = decl.modifiers[0].name
    canonical = format_node(decl)
    source_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    # Locate a receiver instance of the target type for isolated validation
    lookup = current.receiver_type[len("Session."):] if current.receiver_type.startswith("Session.") else current.receiver_type
    receiver_id: str | None = None
    if receiver_name and receiver_name in processor.workspace.root_env.bindings:
        cand_inst = processor.workspace.root_env.bindings[receiver_name]
        receiver_id = getattr(cand_inst, "instance_id", None)
    if receiver_id is None:
        for iid, inst in processor.workspace.instances.items():
            if inst.struct_def.qualified_name == lookup or inst.struct_def.name == lookup:
                receiver_id = iid
                break
    if receiver_id is None:
        raise RevisionError(f"No live instance of {current.receiver_type!r} available to validate revision.")

    # Run isolated preview + deterministic replay on example, counterexample, and boundaries
    all_cases = [example, counterexample, *list(boundaries)]

    def run_pass() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for case in all_cases:
            loader = processor._preview_loader()
            ev, ws = loader.evaluator, loader.workspace
            recv = ws.instances[receiver_id]
            args, overrides, expected = _fixture(ev, recv, decl, {k: v for k, v in case.items() if k != "label"})
            recv.fields.update(overrides)
            with stable_ids(source_hash[:32]):
                ev.eval_program(parsed.program)
                before = _state(ws, args)
                res = ev.call_callable(BoundMethod(recv, current.member), args)
                after = _state(ws, args)
            if isinstance(res, UypoStall):
                obs = {"stall": res.reason, "matches": False, "typed": False}
            else:
                obs = {
                    "value": to_plain_data(res),
                    "typed": _matches(ev, res, decl.return_type) if decl.return_type else True,
                    "matches": uypo_equals(res, expected),
                }
            rows.append({"observation": obs, "before": before, "after": after})
        return rows

    first, replay = run_pass(), run_pass()
    replay_ok = _digest(first) == _digest(replay)
    no_mut = all(r["before"] == r["after"] for r in first + replay)
    all_matched = all(r["observation"].get("matches", False) and r["observation"].get("typed", False) for r in first + replay)
    if not (replay_ok and no_mut and all_matched):
        raise RevisionError(
            f"Revised relation failed isolated validation (replay={replay_ok}, no_mutation={no_mut}, matched={all_matched})."
        )

    who = _default_actor(processor, actor)
    deps = extract_relation_dependencies(processor, canonical, current.receiver_type)
    new_version = processor.relation_registry.next_version(relation_key)
    now = utc_now_iso()
    cand_id = _digest([relation_key, new_version, canonical, source_hash])
    trial_id = uuid.uuid4().hex
    evidence = {"fixtures": all_cases, "first": first, "replay": replay, "replay_ok": replay_ok, "no_mutation": no_mut}
    review_dict = {"Candidate_ID": cand_id, "Trial_ID": trial_id, "Decision": "Accept", "Reviewer": who}

    dirty = True
    try:
        with processor.db:
            processor.db.execute("BEGIN IMMEDIATE")
            processor._sync()
            seed = uuid.uuid5(processor._session, f"revise:{processor.revision}:{relation_key}:v{new_version}:{source_hash}").hex
            eval_res = processor._evaluate(parsed.program, seed, processor.max_steps)
            if not eval_res.ok:
                raise RevisionError(f"Failed to activate revised relation: {eval_res.stall}")

            cursor = processor.db.execute(
                "INSERT INTO uypo_programs(seed, source, pins, budget, boot) VALUES (?, ?, ?, ?, 0)",
                (seed, canonical, json.dumps(processor._pins()), processor.max_steps),
            )
            journal_seq = int(cursor.lastrowid)

            # Deprecate old version and record superseded_by
            processor.relation_registry.update_state(
                current.relation_key,
                current.version,
                "Deprecated",
                superseded_by=new_version,
                notes=reason or f"Superseded by v{new_version}.",
                commit=False,
            )
            processor.relation_history.record_event(
                current.relation_key,
                version=current.version,
                candidate_id=current.candidate_id,
                state="Deprecated",
                actor=who,
                detail={"superseded_by": new_version, "reason": reason},
                commit=False,
            )

            new_rec = InstalledRelation(
                relation_key=relation_key,
                version=new_version,
                receiver_type=current.receiver_type,
                member=current.member,
                extension_dict=active_policy.extension_dictionary,
                state="Active",
                source=canonical,
                source_hash=source_hash,
                effect=effect,
                origin=origin,
                candidate_id=cand_id,
                trial_id=trial_id,
                review=review_dict,
                evidence=evidence,
                dependencies=deps,
                request=current.request,
                journal_seq=journal_seq,
                installed_at=now,
                updated_at=now,
                superseded_by=None,
                notes=reason or f"Revision v{new_version} superseding v{current.version}.",
            )
            processor.relation_registry.insert(new_rec, commit=False)
            processor.relation_history.init_metrics(relation_key, new_version, commit=False)
            processor.relation_history.record_event(
                relation_key,
                version=new_version,
                candidate_id=cand_id,
                state="Installed",
                actor=who,
                detail={"source_hash": source_hash, "journal_seq": journal_seq, "revises": current.version},
                commit=False,
            )
            processor.relation_history.record_event(
                relation_key,
                version=new_version,
                candidate_id=cand_id,
                state="Active",
                actor=who,
                detail={"journal_seq": journal_seq},
                commit=False,
            )
        processor.revision = journal_seq
        dirty = False
    finally:
        if dirty:
            processor._reset()
            processor._sync()

    processor._apply_registry_overlay()
    return {
        "ok": True,
        "previous_version": current.version,
        "new_relation": new_rec.to_dict(),
    }
