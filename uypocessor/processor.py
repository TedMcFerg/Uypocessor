"""Project API with a deterministic, append-only SQLite program journal."""
from __future__ import annotations

from copy import copy
import json
import sqlite3
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from .evaluator import (
    FunctionDef, StructureDef, UypoEvaluator, UypoModule, UypoStall, stable_ids, to_plain_data,
)
from .relation_discovery import Discovery
from . import relation_generator, relation_reviewer, relation_validator
from .relation_resolver import RelationResolver, Resolution
from .uypo_loader import UypoLoader
from .uypo_parser import DictionaryDecl, FunctionDecl, RelationDecl, StructureDecl, UypoParser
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
                 reviewer_identity: relation_reviewer.IdentityProvider | None = None):
        self.resolver = RelationResolver(language, mode)
        self._last_relation_miss: Result | None = None
        self._reviewer_identity = reviewer_identity
        self._review_receipt = None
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
        return relation_generator.generate_relation(self, failure, **contract)

    def validate_relation(self, candidate: relation_generator.Candidate, *, example, counterexample):
        """Check explicit fixtures in disposable replays, without accepting the draft."""
        return relation_validator.validate_relation(
            self, candidate, example=example, counterexample=counterexample)

    def discard_relation_review(self):
        """Forget the session trial and verdict without changing the program journal."""
        self._review_receipt = None

    def _remember_trial(self, candidate, trial):
        relation_reviewer._remember(self, candidate, trial)

    def review_relation(self, candidate: relation_generator.Candidate, trial: relation_validator.Trial,
                        *, decision: str) -> relation_reviewer.ReviewResult:
        """Make an explicit session decision. No declaration is installed."""
        return relation_reviewer.review_relation(self, candidate, trial, decision=decision)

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

    def _reset(self):
        # Share only frozen ASTs. Replaying with fresh environments also restores
        # closures, dictionaries, snapshot aliases and the identity of live instances.
        indexed = self.loader
        evaluator = UypoEvaluator(parser=self.parser, max_steps=self.max_steps, resolver=self.resolver)
        self.loader = UypoLoader(indexed.search_paths, evaluator=evaluator)
        self.loader.index = indexed.index
        self.loader.by_name = indexed.by_name
        self.revision = 0
        self.startup = None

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
            result = self._evaluate(parsed.program, row["seed"], row["budget"])
            if not result.ok or self._pins() != pins:
                raise ProjectError(f"Replay failed at revision {row['seq']}: {result.stall}")
            if row["boot"]:
                self.startup = row["source"]
            self.revision = row["seq"]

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
                result = self._evaluate(parsed.program, seed, self.max_steps)
                if result.ok and not preview:
                    cursor = self.db.execute(
                        "INSERT INTO uypo_programs(seed,source,pins,budget,boot) VALUES (?,?,?,?,?)",
                        (seed, parsed.compiled_source, json.dumps(self._pins()), self.max_steps, int(boot)),
                    )
            if result.ok and not preview:
                self.revision = cursor.lastrowid
                if boot:
                    self.startup = parsed.compiled_source
                dirty = False
            result = replace(result, surface=parsed.surface, revision=self.revision,
                             emitted=() if preview else result.emitted)
            if result.resolution and result.resolution.action == "Request_Relation_Draft":
                self._last_relation_miss = result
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
