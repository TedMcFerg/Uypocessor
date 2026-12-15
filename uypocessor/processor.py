"""Project API with a deterministic, append-only SQLite program journal."""
from __future__ import annotations

from copy import copy
import json
import sqlite3
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from .dictionary_index import (
    ContextBudgetManager,
    ContextSlice,
    DictionaryIndex,
    DiscoveryContext,
    EmbeddingProvider,
)
from .evaluator import (
    FunctionDef, RelationDef, StructureDef, UypoEvaluator, UypoInstance, UypoModule, UypoStall, stable_ids, to_plain_data,
)
from .relation_discovery import Discovery
from . import (
    relation_generator,
    relation_history,
    relation_installer,
    relation_registry,
    relation_reviewer,
    relation_revision,
    relation_validator,
)
from .relation_resolver import RelationResolver, Resolution
from .uypo_loader import UypoLoader
from .uypo_parser import DictionaryDecl, FunctionDecl, ImportStmt, RelationDecl, StructureDecl, UypoParser
from .uypo_writer import project_module_schemas


class ProjectError(ValueError):
    """A workspace cannot be resumed without changing its meaning."""


@dataclass(frozen=True)
class Result:
    ok: bool
    value: object = None
    stall: dict | None = None
    emitted: tuple = ()
    surface: str = "Canonical"
    revision: int = 0
    resolution: Resolution | None = None
    discovery: Discovery | None = None


class Processor:
    """One local project per database. Discard a failed evaluation before the next turn."""

    def __init__(self, project=None, *, db=None, dictionary_paths=(), max_steps=50_000,
                 language="6.1", mode="Strict",
                 reviewer_identity: relation_reviewer.IdentityProvider | None = None,
                 embedding_provider: EmbeddingProvider | None = None):
        self.resolver = RelationResolver(language, mode)
        self._last_relation_miss: Result | None = None
        self._reviewer_identity = reviewer_identity
        self._review_receipt = None
        self._embedding_provider = embedding_provider
        self._load_reasons: dict[str, list[dict]] = {}
        self._last_context_slice: ContextSlice | None = None
        self._retried_calls: set[str] = set()
        self._telemetry_enabled: bool = False
        self._pending_lifecycle: dict | None = None
        self.project = Path(project or ".").resolve()
        if not self.project.is_dir():
            raise ProjectError(f"Missing project directory {self.project}")
        roots = [Path(__file__).resolve().parents[1] / "dictionaries"]
        for path in dictionary_paths:
            if not Path(path).is_dir():
                raise ProjectError(f"Missing dictionary directory {path}")
            roots.append(Path(path))
        if project is not None:
            roots.append(self.project / "dictionaries")
        if max_steps < 1:
            raise ProjectError("max_steps must be positive")
        self.max_steps = max_steps
        self._session = uuid.uuid4()
        self.parser = UypoParser()
        self.loader = UypoLoader(search_paths=roots, parser=self.parser)
        self.loader.scan()
        if self.loader.parse_errors:
            raise ProjectError("\n".join(f"{p}: {s.reason} {s.detail}" for p, s in self.loader.parse_errors.items()))
        for d in self.loader.index.values():
            if d.language not in ("6.0", "6.1", "7.0"):
                raise ProjectError(f"Unsupported Language {d.language!r} in {d.path}")
        self.dictionary_index = DictionaryIndex.from_loader(
            self.loader,
            embedding_provider=embedding_provider,
        )
        if db is None and project is not None:
            state = self.project / ".uypocessor"
            state.mkdir(exist_ok=True)
            db = state / "workspace.db"
        self.db = sqlite3.connect(db or ":memory:", timeout=15)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("""CREATE TABLE IF NOT EXISTS uypo_programs (
                seq INTEGER PRIMARY KEY, seed TEXT UNIQUE NOT NULL, source TEXT NOT NULL,
                pins TEXT NOT NULL, budget INTEGER NOT NULL, boot INTEGER NOT NULL
            )""")
            self.relation_registry = relation_registry.RelationRegistry(self.db)
            self.relation_history = relation_history.RelationHistoryStore(self.db)
            self._reset()
            self._sync()
            start = self.project / "start.uypo"
            if project is not None and start.is_file():
                source = start.read_text(encoding="utf-8-sig")
                if not self.revision:
                    result = self.execute(source, boot=True)
                    if not result.ok:
                        raise ProjectError(f"start.uypo: {result.stall}")
                elif self.startup != source:
                    raise ProjectError("start.uypo changed. Select a fresh --db to initialize a new workspace.")
            elif project is not None and self.startup is not None:
                raise ProjectError("The selected workspace requires its original start.uypo.")
        except Exception:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self.db.close()

    @property
    def workspace(self):
        return self.loader.workspace

    @property
    def last_relation_miss(self):
        return self._last_relation_miss

    def generate_relation(self, failure: Result, **contract) -> relation_generator.Candidate:
        """Produce an inert human or Ollama candidate for this processor's last missing call."""
        self._review_receipt = None
        cand = relation_generator.generate_relation(self, failure, **contract)
        rkey = f"{cand.request.receiver_type}.{cand.request.member}"
        self._pending_lifecycle = {"state": "Proposed", "relation_key": rkey, "candidate": cand, "trial": None, "review": None}
        if not self.db.in_transaction:
            self.relation_history.record_event(
                rkey,
                state="Proposed",
                candidate_id=cand.candidate_id,
                actor=cand.origin,
                detail={"effect": cand.effect, "base_revision": cand.base_revision},
            )
        return cand

    def validate_relation(self, candidate: relation_generator.Candidate, *, example, counterexample,
                          boundaries=(), properties=()):
        """Check explicit fixtures, boundaries, and properties in disposable replays, without accepting the draft."""
        trial = relation_validator.validate_relation(
            self, candidate, example=example, counterexample=counterexample,
            boundaries=boundaries, properties=properties)
        rkey = f"{candidate.request.receiver_type}.{candidate.request.member}"
        self._pending_lifecycle = {
            "state": "Validated",
            "relation_key": rkey,
            "candidate": candidate,
            "trial": trial,
            "review": None,
        }
        if not self.db.in_transaction:
            self.relation_history.record_event(
                rkey,
                state="Validated",
                candidate_id=candidate.candidate_id,
                actor="validator",
                detail={"trial_id": trial.trial_id, "next_step": trial.next_step},
            )
        return trial

    def discard_relation_review(self):
        """Forget the session trial and verdict without changing the program journal."""
        self._review_receipt = None
        self._pending_lifecycle = None

    def _remember_trial(self, candidate, trial):
        relation_reviewer._remember(self, candidate, trial)

    def review_relation(self, candidate: relation_generator.Candidate, trial: relation_validator.Trial,
                        *, decision: str) -> relation_reviewer.ReviewResult:
        """Make an explicit session decision. No declaration is installed."""
        res = relation_reviewer.review_relation(self, candidate, trial, decision=decision)
        rkey = f"{candidate.request.receiver_type}.{candidate.request.member}"
        if res.review is not None:
            self._pending_lifecycle = {
                "state": "Reviewed",
                "relation_key": rkey,
                "candidate": candidate,
                "trial": trial,
                "review": res.review,
                "next_step": res.next_step,
            }
            if not self.db.in_transaction:
                self.relation_history.record_event(
                    rkey,
                    state="Reviewed",
                    candidate_id=candidate.candidate_id,
                    actor=res.review.reviewer,
                    detail={"trial_id": trial.trial_id, "decision": res.review.decision, "next_step": res.next_step},
                )
        return res

    def install_relation(
        self,
        candidate: relation_generator.Candidate,
        trial: relation_validator.Trial,
        review: relation_reviewer.Review | None,
        *,
        policy: relation_installer.KernelInstallPolicy | None = None,
        retry: bool = False,
        allow_side_effects: bool = False,
    ) -> relation_installer.InstallResult:
        """Atomically install a reviewed-and-accepted relation into the workspace extension registry."""
        res = relation_installer.install_relation(
            self,
            candidate,
            trial,
            review,
            policy=policy,
            retry=retry,
            allow_side_effects=allow_side_effects,
        )
        if res.ok:
            self._pending_lifecycle = None
        return res

    def deprecate_relation(self, relation_key: str, *, reason: str = "", actor: str | None = None):
        return relation_revision.deprecate_relation(self, relation_key, reason=reason, actor=actor)

    def revoke_relation(
        self,
        relation_key: str,
        *,
        version: int | None = None,
        reason: str = "",
        cascade_dependents: bool = True,
        actor: str | None = None,
    ):
        return relation_revision.revoke_relation(
            self,
            relation_key,
            version=version,
            reason=reason,
            cascade_dependents=cascade_dependents,
            actor=actor,
        )

    def revise_relation(
        self,
        relation_key: str,
        new_source: str,
        *,
        example: dict,
        counterexample: dict,
        boundaries=(),
        receiver_name: str | None = None,
        origin: str = "Human",
        reason: str = "",
        actor: str | None = None,
        policy: relation_installer.KernelInstallPolicy | None = None,
    ):
        return relation_revision.revise_relation(
            self,
            relation_key,
            new_source,
            example=example,
            counterexample=counterexample,
            boundaries=boundaries,
            receiver_name=receiver_name,
            origin=origin,
            reason=reason,
            actor=actor,
            policy=policy,
        )

    def rollback_relation(
        self,
        relation_key: str,
        *,
        target_version: int | None = None,
        reason: str = "",
        actor: str | None = None,
    ):
        return relation_revision.rollback_relation(
            self,
            relation_key,
            target_version=target_version,
            reason=reason,
            actor=actor,
        )

    def export_relations(
        self,
        dictionary_name: str,
        *,
        version: str = "1.0.0",
        relation_keys=None,
        description: str = "",
        output_path=None,
    ):
        rendered, meta = self.relation_registry.export_dictionary(
            dictionary_name,
            version=version,
            relation_keys=relation_keys,
            description=description,
            output_path=output_path,
            parser=self.parser,
        )
        return {
            **meta,
            "count": len(meta["relations"]),
            "source": rendered,
        }

    def list_installed_relations(self, *, include_revoked: bool = False, state: str | None = None, latest_only: bool = False):
        return self.relation_registry.list_relations(
            include_revoked=include_revoked,
            state=state,
            latest_only=latest_only,
        )

    def relation_events(self, relation_key: str | None = None, *, limit: int = 100):
        return self.relation_history.events(relation_key, limit=limit)

    def relation_metrics(self, relation_key: str | None = None):
        if relation_key is not None:
            return self.relation_history.get_metrics(relation_key)
        return self.relation_history.all_metrics()

    def pending_relation_status(self) -> dict:
        if self._pending_lifecycle is not None:
            p = self._pending_lifecycle
            cand = p.get("candidate")
            trial = p.get("trial")
            rev = p.get("review")
            return {
                "state": p["state"],
                "relation_key": p["relation_key"],
                "candidate_id": cand.candidate_id if cand else None,
                "origin": cand.origin if cand else None,
                "effect": cand.effect if cand else None,
                "trial_id": trial.trial_id if trial else None,
                "trial_next_step": trial.next_step if trial else None,
                "review_decision": rev.decision if rev else None,
                "reviewer": rev.reviewer if rev else None,
            }
        if self._last_relation_miss is not None and self._last_relation_miss.resolution is not None:
            miss = self._last_relation_miss.resolution
            disc = self._last_relation_miss.discovery
            has_disc = bool(disc and (disc.suggestions or getattr(disc, "dictionary_candidates", ())))
            return {
                "state": "Discovered" if has_disc else "Unknown",
                "relation_key": f"{miss.receiver_type}.{miss.member}",
                "call_source": miss.call_source,
                "suggestions": len(disc.suggestions) if disc else 0,
                "dictionary_candidates": len(getattr(disc, "dictionary_candidates", ())) if disc else 0,
            }
        return {"state": "None"}

    def _preview_loader(self):
        """Rebuild from the journal. Only the read-only replay step uses the connection."""
        preview = copy(self)
        preview._reset()
        preview.loader.index = self.loader.index.copy()
        preview.loader.by_name = {k: list(v) for k, v in self.loader.by_name.items()}
        preview._sync()
        if preview.revision != self.revision:
            raise ProjectError("Stale journal during validation.")
        preview.loader.evaluator.max_steps = self.max_steps
        preview.workspace.host.granted_capabilities.clear()
        return preview.loader

    def _on_installed_relation_used(self, relation_key: str, version: int, *, ok: bool, steps: int, elapsed_ms: float, error: str | None = None):
        if not self._telemetry_enabled:
            return
        self.relation_history.record_use(
            relation_key,
            version,
            ok=ok,
            steps=steps,
            elapsed_ms=elapsed_ms,
            revision=self.revision,
            error=error,
        )

    def _apply_registry_overlay(self):
        """Synchronize live workspace relations with the persistent relation registry (Active/Deprecated/Revoked)."""
        if not hasattr(self, "relation_registry"):
            return
        active_by_key = self.relation_registry.active_map()
        if not active_by_key:
            return
        ws = self.workspace
        for rkey, rec in active_by_key.items():
            lookup = rec.receiver_type[len("Session."):] if rec.receiver_type.startswith("Session.") else rec.receiver_type
            sdef = ws.resolve_structure(lookup)
            qname = sdef.qualified_name if sdef is not None else lookup
            if rec.state == "Revoked":
                ws.relations.pop((qname, rec.member), None)
                continue
            # Ensure Active/Deprecated version is bound with its exact source and telemetry tags
            existing = ws.relations.get((qname, rec.member))
            needs_eval = (
                existing is None
                or getattr(existing, "_installed_version", None) != rec.version
            )
            if needs_eval and sdef is not None:
                parsed = self.parser.parse(rec.source, mode="Strict")
                if parsed.ok and parsed.program is not None:
                    with stable_ids(rec.source_hash[:32]):
                        self.loader.evaluator.eval_program(parsed.program)
                    existing = ws.relations.get((qname, rec.member))
            if isinstance(existing, RelationDef):
                existing.module_name = rec.extension_dict
                setattr(existing, "_installed_relation_key", rec.relation_key)
                setattr(existing, "_installed_version", rec.version)

    def _reset(self):
        # Share only frozen ASTs. Replaying with fresh environments also restores
        # closures, dictionaries, snapshot aliases and the identity of live instances.
        indexed = self.loader
        evaluator = UypoEvaluator(parser=self.parser, max_steps=self.max_steps, resolver=self.resolver)
        evaluator.dictionary_index = self.dictionary_index
        evaluator.on_relation_used = self._on_installed_relation_used
        self.loader = UypoLoader(indexed.search_paths, evaluator=evaluator)
        self.loader.index = indexed.index
        self.loader.by_name = indexed.by_name
        self.revision = 0
        self.startup = None
        self._load_reasons = {}

    def _pins(self):
        return {name: [mod.version, self.loader.index[name, mod.version].sha256]
                for name, mod in self.workspace.modules.items()}

    def _restore_master_pin(self, digest):
        # Two v7 contract revisions share a version. Keep the earlier source
        # outside discovery and select it only for an exact journal pin.
        key = ("Master_Dictionary", "7.0.0")
        if key[0] in self.workspace.modules:
            return None
        archive = Path(__file__).resolve().parents[1] / "compat/master_dictionary_v7_6747a12.uypo"
        if not archive.is_file():
            return None
        history = UypoLoader([archive], parser=self.parser)
        history.scan()
        previous = history.index.get(key)
        if previous is None or previous.sha256 != digest:
            return None
        self.loader.index[key] = previous
        entries = self.loader.by_name[key[0]]
        self.loader.by_name[key[0]] = [previous if d.version == key[1] else d for d in entries]
        return previous

    def _record_loaded_provenance(self, program, before_modules: set[str], *, revision: int, reason: str, boot: bool = False):
        after_modules = set(self.workspace.modules.keys())
        newly_loaded = after_modules - before_modules
        if not newly_loaded:
            return
        direct_imports = {
            ".".join(stmt.module_path)
            for stmt in program.statements
            if isinstance(stmt, ImportStmt)
        }
        for mod_name in sorted(newly_loaded):
            mod = self.workspace.modules[mod_name]
            if mod_name in direct_imports:
                why = "boot_import" if boot else reason
            else:
                parents = sorted(m for m in direct_imports if m in after_modules and m != mod_name)
                why = f"dependency_of:{','.join(parents)}" if parents else ("boot_dependency" if boot else "transitive_dependency")
            self._load_reasons.setdefault(mod_name, []).append({
                "module": mod_name,
                "version": mod.version,
                "reason": why,
                "revision": revision,
            })

    def _sync(self):
        rows = self.db.execute("SELECT * FROM uypo_programs WHERE seq > ? ORDER BY seq", (self.revision,))
        for row in rows:
            pins = json.loads(row["pins"])
            for name, (version, digest) in pins.items():
                desc = self.loader.index.get((name, version))
                if (name, version) == ("Master_Dictionary", "7.0.0") and desc and desc.sha256 != digest:
                    desc = self._restore_master_pin(digest)
                if not desc or digest != desc.sha256:
                    raise ProjectError(f"Missing or changed {name}@{version} at revision {row['seq']}. "
                                       "Restore its original source or choose a fresh --db.")
            parsed = self.parser.parse(row["source"], mode="Strict")
            if not parsed.ok:
                raise ProjectError(f"Cannot parse stored revision {row['seq']}.")
            before_mods = set(self.workspace.modules.keys())
            result = self._evaluate(parsed.program, row["seed"], row["budget"])
            if not result.ok or self._pins() != pins:
                raise ProjectError(f"Replay failed at revision {row['seq']}: {result.stall}")
            if row["boot"]:
                self.startup = row["source"]
            self.revision = row["seq"]
            self._record_loaded_provenance(
                parsed.program, before_mods, revision=self.revision, reason="explicit_import", boot=bool(row["boot"]),
            )
        self._apply_registry_overlay()

    def _evaluate(self, program, seed, budget):
        evaluator = self.loader.evaluator
        evaluator.max_steps = budget
        try:
            with stable_ids(seed):
                value = evaluator.eval_program(program)
            if isinstance(value, UypoStall):
                resolution = value.resolution
                if resolution is not None:
                    resolution = replace(resolution, base_revision=self.revision)
                return Result(False, stall=value.to_plain(), resolution=resolution, discovery=value.discovery)
            result = Result(True, to_plain_data(value), emitted=tuple(map(to_plain_data, self.workspace.host.emitted)))
            # Fail before committing if a value cannot be returned by the JSON interface.
            json.dumps((result.value, result.emitted), allow_nan=False)
            return result
        except RecursionError:
            return Result(False, stall=UypoStall("Budget_Exceeded", "Call_Stack").to_plain())
        except (ArithmeticError, LookupError, TypeError, ValueError) as exc:
            return Result(False, stall=UypoStall("Evaluation_Error", "Processor", str(exc)).to_plain())
        finally:
            self.workspace.host.emitted.clear()

    def execute(self, source, *, guided=False, preview=False, boot=False, expected_revision=None):
        """Run one atomic submission. A preview never commits or publishes output."""
        self._last_relation_miss = None
        self._review_receipt = None
        parsed = self.parser.parse(source, mode="Guided" if guided else "Strict")
        if not parsed.ok:
            return Result(False, stall=parsed.stall.to_uypo_dict(), revision=self.revision)
        if not parsed.program.statements:
            return Result(False, stall=UypoStall("Empty_Program").to_plain(), revision=self.revision)
        if any(isinstance(s, DictionaryDecl) for s in parsed.program.statements):
            return Result(False, stall=UypoStall("Import_Required", "Processor",
                          "Place the dictionary under dictionaries/ and use Import.").to_plain(), revision=self.revision)

        # Serialize writers, including two terminals opened against the same project.
        dirty = True
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self._sync()
                if expected_revision is not None and self.revision != expected_revision:
                    dirty = False
                    return Result(False, stall=UypoStall("Stale_Proposal", "Processor",
                                  "The workspace changed. Request a new preview.").to_plain(), revision=self.revision)
                if boot and self.revision:
                    if self.startup != parsed.compiled_source:
                        raise ProjectError("Workspace already initialized from another program.")
                    dirty = False
                    return Result(True, revision=self.revision)
                # Preview and approval at the same revision must allocate the same
                # identities, even if code branches on an instance or snapshot ID.
                seed = uuid.uuid5(self._session, f"{self.revision}:{parsed.compiled_source}").hex
                before_mods = set(self.workspace.modules.keys())
                prev_tel = self._telemetry_enabled
                self._telemetry_enabled = not preview and not boot
                try:
                    result = self._evaluate(parsed.program, seed, self.max_steps)
                finally:
                    self._telemetry_enabled = prev_tel
                if result.ok and not preview:
                    cursor = self.db.execute(
                        "INSERT INTO uypo_programs(seed,source,pins,budget,boot) VALUES (?,?,?,?,?)",
                        (seed, parsed.compiled_source, json.dumps(self._pins()), self.max_steps, int(boot)),
                    )
            if result.ok and not preview:
                self.revision = cursor.lastrowid
                if boot:
                    self.startup = parsed.compiled_source
                self._record_loaded_provenance(
                    parsed.program, before_mods, revision=self.revision, reason="explicit_import", boot=boot,
                )
                dirty = False
            result = replace(result, surface=parsed.surface, revision=self.revision,
                             emitted=() if preview else result.emitted)
            if result.resolution and result.resolution.action == "Request_Relation_Draft":
                self._last_relation_miss = result
                self._pending_lifecycle = None
                if not preview and not self.db.in_transaction:
                    rkey = f"{result.resolution.receiver_type}.{result.resolution.member}"
                    disc = result.discovery
                    has_disc = bool(disc and (disc.suggestions or getattr(disc, "dictionary_candidates", ())))
                    self.relation_history.record_event(
                        rkey,
                        state="Unknown",
                        actor="resolver",
                        detail={"call_source": result.resolution.call_source},
                    )
                    if has_disc:
                        self.relation_history.record_event(
                            rkey,
                            state="Discovered",
                            actor="discovery",
                            detail={
                                "suggestions": len(disc.suggestions),
                                "dictionary_candidates": len(getattr(disc, "dictionary_candidates", ())),
                            },
                        )
            return result
        finally:
            if dirty:
                self._reset()
                self._sync()

    def run(self, path, *, preview=False):
        return self.execute((self.project / path).read_text(encoding="utf-8-sig"), preview=preview)

    def undo(self):
        """Roll back the most recent non-boot submission and replay the journal."""
        self._last_relation_miss = None
        self._review_receipt = None
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT seq, source, boot FROM uypo_programs ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            if row is None or row["boot"]:
                return Result(
                    False,
                    stall=UypoStall("Nothing_To_Undo", "Processor", "No user submission to roll back.").to_plain(),
                    revision=self.revision,
                )
            self.db.execute("DELETE FROM uypo_programs WHERE seq = ?", (row["seq"],))
        self._reset()
        self._sync()
        return Result(
            True,
            value={"undone_revision": row["seq"], "source": row["source"], "revision": self.revision},
            revision=self.revision,
        )

    def catalog(self):
        return [{"name": d.name, "version": d.version, "exports": list(d.exports),
                 "depends": [dep.module_name for dep in d.dependencies]}
                for _, d in sorted(self.loader.index.items())]

    def active_workspace_types(self) -> tuple[str, ...]:
        """Collect active structure and live instance type names for relevance ranking."""
        types: list[str] = []
        seen: set[str] = set()
        for val in self.workspace.root_env.bindings.values():
            if isinstance(val, UypoInstance):
                for t in (val.struct_def.name, val.struct_def.qualified_name):
                    if t not in seen:
                        seen.add(t)
                        types.append(t)
            elif isinstance(val, StructureDef):
                if val.name not in seen:
                    seen.add(val.name)
                    types.append(val.name)
        return tuple(types)

    def load_dictionary(
        self,
        name: str,
        *,
        version: str | None = None,
        alias: str | None = None,
        reason: str = "dynamic_load",
        preview: bool = False,
    ) -> Result:
        """Dynamically import an available dictionary without auto-granting capabilities.

        Checks transitive capability requirements against currently granted host
        capabilities BEFORE executing any code so discovery/loading never
        silently escalates permissions.
        """
        key = f"{name}@{version}" if version else name
        rec = self.dictionary_index.get(key)
        if rec is None:
            return Result(
                False,
                stall=UypoStall("Missing_Module", "Processor", f"Dictionary {key!r} is not indexed.").to_plain(),
                revision=self.revision,
            )
        graph = self.dictionary_index.dependency_graph(rec.key)
        required_caps = set(graph["required_capabilities"]) if graph else set(rec.capabilities_required)
        granted_caps = set(self.workspace.host.granted_capabilities)
        missing_caps = sorted(required_caps - granted_caps)
        if missing_caps:
            return Result(
                False,
                stall=UypoStall(
                    "Permission_Required",
                    "Processor",
                    f"Dictionary {rec.key} requires ungranted capabilities: {', '.join(missing_caps)}. "
                    "Grant capabilities explicitly before loading.",
                ).to_plain(),
                revision=self.revision,
            )
        chosen_alias = alias or rec.name
        import_src = f'Import {rec.name}@"{rec.version}" as {chosen_alias}'
        before_mods = set(self.workspace.modules.keys())
        res = self.execute(import_src, preview=preview)
        if res.ok and not preview:
            # Tag the newly added provenance entry with the dynamic load reason
            for mod_name in (set(self.workspace.modules.keys()) - before_mods):
                entries = self._load_reasons.get(mod_name)
                if entries:
                    if mod_name == rec.name:
                        entries[-1]["reason"] = reason
                    else:
                        entries[-1]["reason"] = f"dependency_of:{rec.name} ({reason})"
        return res

    def discover_for_operation(
        self,
        query_or_symbol: str,
        *,
        auto_load: bool = False,
        preview: bool = False,
        top_k: int = 5,
    ) -> dict:
        """Discover unloaded dictionaries for an operation; optionally load a single unambiguous safe match."""
        ctx = DiscoveryContext(
            query=query_or_symbol,
            workspace_types=self.active_workspace_types(),
            loaded_modules=tuple(self.workspace.modules.keys()),
            exclude_loaded=True,
        )
        hits = self.dictionary_index.rank(ctx, top_k=top_k)
        candidates = [
            {
                "key": m.record.key,
                "name": m.record.name,
                "version": m.record.version,
                "category": m.record.category,
                "score": m.score,
                "matched_symbols": list(m.matched_symbols),
                "requires": list(m.record.capabilities_required),
            }
            for m in hits
        ]
        loaded_result: Result | None = None
        if auto_load and hits:
            top = hits[0]
            # Auto-load only when top hit is a confident match (exact symbol/explicit or strong lead)
            confident = (
                "explicit" in top.breakdown
                or "symbol" in top.breakdown
                or (len(hits) == 1 and top.score >= 2.0)
                or (len(hits) > 1 and top.score >= 3.0 and top.score >= hits[1].score * 1.4)
            )
            if confident:
                loaded_result = self.load_dictionary(
                    top.record.name,
                    version=top.record.version,
                    reason=f"dynamic_operation:{query_or_symbol}",
                    preview=preview,
                )
        return {
            "query": query_or_symbol,
            "candidates": candidates,
            "loaded": bool(loaded_result and loaded_result.ok),
            "load_result": loaded_result,
        }

    def why_loaded(self, name: str) -> dict:
        """Explain why a dictionary is (or is not) loaded in the active workspace."""
        mod = self.workspace.modules.get(name)
        if mod is None:
            # Try case-insensitive lookup
            for mname, mobj in self.workspace.modules.items():
                if mname.casefold() == name.casefold():
                    name = mname
                    mod = mobj
                    break
        rec = self.dictionary_index.get(name)
        if mod is None:
            return {
                "name": rec.name if rec else name,
                "loaded": False,
                "indexed": rec is not None,
                "version": rec.version if rec else None,
                "reasons": [],
                "requires": list(rec.capabilities_required) if rec else [],
            }
        # Find aliases in root_env pointing to this module
        aliases = [
            k for k, v in self.workspace.root_env.bindings.items()
            if isinstance(v, UypoModule) and v.name == mod.name
        ]
        graph = self.dictionary_index.dependency_graph(f"{mod.name}@{mod.version}") or {}
        loaded_dependents = [
            d for d in graph.get("dependents", []) if d in self.workspace.modules
        ]
        return {
            "name": mod.name,
            "loaded": True,
            "indexed": rec is not None,
            "version": mod.version,
            "aliases": aliases,
            "reasons": list(self._load_reasons.get(mod.name, ())),
            "loaded_dependents": loaded_dependents,
            "requires": list(mod.requires),
        }

    def context_report(self, query: str = "", *, token_budget: int = 750) -> dict:
        """Inspect active workspace context and budgeted hierarchical dictionary slice."""
        if query.strip() or self._last_context_slice is None:
            mgr = ContextBudgetManager(self.dictionary_index)
            ctx = DiscoveryContext(
                query=query,
                workspace_types=self.active_workspace_types(),
                loaded_modules=tuple(self.workspace.modules.keys()),
                exclude_loaded=True,
            )
            cslice = mgr.pack(ctx, token_budget=token_budget)
        else:
            cslice = self._last_context_slice
        return {
            "revision": self.revision,
            "loaded_modules": sorted(f"{m.name}@{m.version}" for m in self.workspace.modules.values()),
            "workspace_types": list(self.active_workspace_types()),
            "indexed_dictionaries": len(self.dictionary_index),
            "catalog_slice": cslice.to_dict(),
            "rendered_catalog": cslice.rendered,
        }

    def schema(self, *, max_chars=4800):
        """Expose signatures for public bindings only, with their actual session names."""
        modules = {}
        names = []
        for alias, value in self.workspace.root_env.bindings.items():
            if isinstance(value, UypoModule):
                modules[value.name] = set(value.exports)
                names.append(f"{alias} = {value.name}@{value.version}")
            elif isinstance(value, (FunctionDef, StructureDef)) and value.module_name in self.workspace.modules:
                modules.setdefault(value.module_name, set()).add(value.name)
                names.append(f"{alias} = {value.module_name}.{value.name}")
            else:
                names.append(f"{alias}: {self.loader.evaluator._value_type_name(value)}")
        parts = [", ".join(names)]
        for name, visible in modules.items():
            module = self.workspace.modules[name]
            desc = self.loader.index[name, module.version]
            decl = next(s for s in desc.program.statements if isinstance(s, DictionaryDecl))
            items = tuple(s for s in decl.items
                          if (isinstance(s, RelationDecl) and s.target_path[0] in visible)
                          or (isinstance(s, (StructureDecl, FunctionDecl)) and s.name in visible))
            attrs = tuple((k, v) for k, v in decl.attrs if k in ("Version", "Requires"))
            public = replace(decl, attrs=attrs, items=items)
            program = replace(desc.program, statements=(public,))
            parts.append(project_module_schemas(program, max_chars=max_chars))
        return "\n".join(parts)[:max_chars]
