"""Persistent workspace extension registry and portable dictionary exporter for installed v7 relations.

Stores approved, versioned relations inside the workspace SQLite database
(``uypo_installed_relations``) without ever modifying original dictionary
files on disk, and supports exporting selected learned relations into clean,
parse-verified reusable ``.uypo`` dictionaries.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Sequence

from .relation_history import utc_now_iso
from .uypo_parser import UypoParser

_DICT_IDENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class InstalledRelation:
    """Persistent record for one installed version of a learned relation."""

    relation_key: str  # "<Receiver_Type>.<Member>"
    version: int
    receiver_type: str
    member: str
    extension_dict: str
    state: str  # "Installed" | "Active" | "Deprecated" | "Revoked"
    source: str
    source_hash: str
    effect: str
    origin: str
    candidate_id: str
    trial_id: str
    review: dict[str, Any]
    evidence: dict[str, Any]
    dependencies: dict[str, Any]
    request: dict[str, Any]
    journal_seq: int | None
    installed_at: str
    updated_at: str
    superseded_by: int | None = None
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "relation_key": self.relation_key,
            "version": self.version,
            "receiver_type": self.receiver_type,
            "member": self.member,
            "extension_dict": self.extension_dict,
            "state": self.state,
            "source": self.source,
            "source_hash": self.source_hash,
            "effect": self.effect,
            "origin": self.origin,
            "candidate_id": self.candidate_id,
            "trial_id": self.trial_id,
            "review": self.review,
            "evidence": self.evidence,
            "dependencies": self.dependencies,
            "request": self.request,
            "journal_seq": self.journal_seq,
            "installed_at": self.installed_at,
            "updated_at": self.updated_at,
            "superseded_by": self.superseded_by,
            "notes": self.notes,
        }


def _row_to_record(row: sqlite3.Row) -> InstalledRelation:
    return InstalledRelation(
        relation_key=str(row["relation_key"]),
        version=int(row["version"]),
        receiver_type=str(row["receiver_type"]),
        member=str(row["member"]),
        extension_dict=str(row["extension_dict"]),
        state=str(row["state"]),
        source=str(row["source"]),
        source_hash=str(row["source_hash"]),
        effect=str(row["effect"]),
        origin=str(row["origin"]),
        candidate_id=str(row["candidate_id"]),
        trial_id=str(row["trial_id"]),
        review=json.loads(row["review_json"]),
        evidence=json.loads(row["evidence_json"]),
        dependencies=json.loads(row["dependencies_json"]),
        request=json.loads(row["request_json"]),
        journal_seq=row["journal_seq"],
        installed_at=str(row["installed_at"]),
        updated_at=str(row["updated_at"]),
        superseded_by=row["superseded_by"],
        notes=str(row["notes"] or ""),
    )


class RelationRegistry:
    """SQLite-backed workspace extension registry for installed relations."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db
        self.ensure_schema()

    def ensure_schema(self) -> None:
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS uypo_installed_relations (
                relation_key TEXT NOT NULL,
                version INTEGER NOT NULL,
                receiver_type TEXT NOT NULL,
                member TEXT NOT NULL,
                extension_dict TEXT NOT NULL,
                state TEXT NOT NULL,
                source TEXT NOT NULL,
                source_hash TEXT NOT NULL,
                effect TEXT NOT NULL,
                origin TEXT NOT NULL,
                candidate_id TEXT NOT NULL,
                trial_id TEXT NOT NULL,
                review_json TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                dependencies_json TEXT NOT NULL,
                request_json TEXT NOT NULL,
                journal_seq INTEGER,
                installed_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                superseded_by INTEGER,
                notes TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (relation_key, version)
            )"""
        )

    def next_version(self, relation_key: str) -> int:
        row = self.db.execute(
            "SELECT MAX(version) FROM uypo_installed_relations WHERE relation_key = ?",
            (relation_key,),
        ).fetchone()
        return int(row[0] or 0) + 1

    def insert(self, rec: InstalledRelation, *, commit: bool = False) -> None:
        sql = """INSERT INTO uypo_installed_relations (
                    relation_key, version, receiver_type, member, extension_dict,
                    state, source, source_hash, effect, origin, candidate_id, trial_id,
                    review_json, evidence_json, dependencies_json, request_json,
                    journal_seq, installed_at, updated_at, superseded_by, notes
                 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"""
        params = (
            rec.relation_key,
            rec.version,
            rec.receiver_type,
            rec.member,
            rec.extension_dict,
            rec.state,
            rec.source,
            rec.source_hash,
            rec.effect,
            rec.origin,
            rec.candidate_id,
            rec.trial_id,
            json.dumps(rec.review, sort_keys=True, ensure_ascii=False),
            json.dumps(rec.evidence, sort_keys=True, ensure_ascii=False),
            json.dumps(rec.dependencies, sort_keys=True, ensure_ascii=False),
            json.dumps(rec.request, sort_keys=True, ensure_ascii=False),
            rec.journal_seq,
            rec.installed_at,
            rec.updated_at,
            rec.superseded_by,
            rec.notes,
        )
        if commit and not self.db.in_transaction:
            with self.db:
                self.db.execute(sql, params)
        else:
            self.db.execute(sql, params)

    def get_active(self, relation_key: str) -> InstalledRelation | None:
        """Return the latest Active or Deprecated version of ``relation_key``."""
        row = self.db.execute(
            """SELECT * FROM uypo_installed_relations
               WHERE relation_key = ? AND state IN ('Active', 'Deprecated')
               ORDER BY version DESC LIMIT 1""",
            (relation_key,),
        ).fetchone()
        return _row_to_record(row) if row is not None else None

    def get_version(self, relation_key: str, version: int) -> InstalledRelation | None:
        row = self.db.execute(
            "SELECT * FROM uypo_installed_relations WHERE relation_key = ? AND version = ?",
            (relation_key, int(version)),
        ).fetchone()
        return _row_to_record(row) if row is not None else None

    def versions(self, relation_key: str) -> list[InstalledRelation]:
        rows = self.db.execute(
            "SELECT * FROM uypo_installed_relations WHERE relation_key = ? ORDER BY version ASC",
            (relation_key,),
        ).fetchall()
        return [_row_to_record(r) for r in rows]

    def list_relations(
        self,
        *,
        include_revoked: bool = False,
        state: str | None = None,
        receiver_type: str | None = None,
        latest_only: bool = False,
    ) -> list[InstalledRelation]:
        clauses: list[str] = []
        params: list[Any] = []
        if state is not None:
            clauses.append("state = ?")
            params.append(state)
        elif not include_revoked:
            clauses.append("state != 'Revoked'")
        if receiver_type is not None:
            clauses.append("receiver_type = ?")
            params.append(receiver_type)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self.db.execute(
            f"SELECT * FROM uypo_installed_relations {where} ORDER BY relation_key ASC, version DESC",
            params,
        ).fetchall()
        recs = [_row_to_record(r) for r in rows]
        if latest_only:
            seen: set[str] = set()
            deduped: list[InstalledRelation] = []
            for r in recs:
                if r.relation_key not in seen:
                    seen.add(r.relation_key)
                    deduped.append(r)
            return deduped
        return recs

    def active_map(self) -> dict[str, InstalledRelation]:
        """Return ``{relation_key: latest_record}`` for every relation that has ever been installed."""
        rows = self.db.execute(
            "SELECT * FROM uypo_installed_relations ORDER BY relation_key ASC, version DESC"
        ).fetchall()
        out: dict[str, InstalledRelation] = {}
        for row in rows:
            rec = _row_to_record(row)
            if rec.relation_key not in out:
                out[rec.relation_key] = rec
            elif out[rec.relation_key].state == "Revoked" and rec.state in ("Active", "Deprecated"):
                # A rolled-back newer version can sit above a restored Active older version.
                out[rec.relation_key] = rec
        return out

    def update_state(
        self,
        relation_key: str,
        version: int,
        new_state: str,
        *,
        superseded_by: int | None = None,
        notes: str | None = None,
        commit: bool = False,
    ) -> InstalledRelation:
        now = utc_now_iso()
        sql = """UPDATE uypo_installed_relations
                 SET state = ?,
                     updated_at = ?,
                     superseded_by = COALESCE(?, superseded_by),
                     notes = CASE WHEN ? IS NOT NULL THEN ? ELSE notes END
                 WHERE relation_key = ? AND version = ?"""
        params = (new_state, now, superseded_by, notes, notes, relation_key, int(version))
        if commit and not self.db.in_transaction:
            with self.db:
                self.db.execute(sql, params)
        else:
            self.db.execute(sql, params)
        updated = self.get_version(relation_key, version)
        if updated is None:
            raise ValueError(f"Unknown installed relation {relation_key} v{version}.")
        return updated

    def find_dependents(self, relation_key: str) -> list[InstalledRelation]:
        """Return all Active/Deprecated installed relations that reference ``relation_key``."""
        dependents: list[InstalledRelation] = []
        target_member = relation_key.rpartition(".")[-1]
        for rec in self.list_relations(include_revoked=False, latest_only=True):
            if rec.relation_key == relation_key:
                continue
            dep_rels = rec.dependencies.get("relations") or []
            if relation_key in dep_rels or f"Self.{target_member}" in dep_rels:
                dependents.append(rec)
        return dependents

    def export_dictionary(
        self,
        dictionary_name: str,
        *,
        version: str = "1.0.0",
        relation_keys: Sequence[str] | None = None,
        description: str = "",
        output_path: str | Path | None = None,
        parser: UypoParser | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Render selected active learned relations into a reusable, parse-verified portable ``.uypo`` dictionary."""
        clean_name = dictionary_name.strip()
        if not _DICT_IDENT_RE.match(clean_name):
            raise ValueError(f"Invalid dictionary name: {dictionary_name!r}")

        if relation_keys:
            selected: list[InstalledRelation] = []
            for key in relation_keys:
                rec = self.get_active(key)
                if rec is None:
                    raise ValueError(f"No active installed relation found for {key!r}.")
                selected.append(rec)
        else:
            selected = [
                r for r in self.list_relations(include_revoked=False, latest_only=True)
                if r.state == "Active"
            ]

        if not selected:
            raise ValueError("No active installed relations available to export.")

        # Collect module dependencies and alias imports used by the selected relations
        dep_pins: list[str] = []
        dep_imports: list[str] = []
        seen_deps: set[str] = set()
        exported_targets: list[str] = []
        seen_targets: set[str] = set()
        for rec in selected:
            mod_pins = rec.dependencies.get("modules") or {}
            aliases = rec.dependencies.get("aliases") or {}
            for mod_name, pin_info in sorted(mod_pins.items()):
                mod_ver = pin_info[0] if isinstance(pin_info, list) and pin_info else str(pin_info)
                pin_str = f"{mod_name}@{mod_ver}"
                if pin_str not in seen_deps:
                    seen_deps.add(pin_str)
                    dep_pins.append(pin_str)
                    alias = aliases.get(mod_name) or mod_name
                    dep_imports.append(f'    Import {mod_name}@"{mod_ver}" as {alias}')
            root_target = rec.receiver_type.split(".")[0]
            if root_target and root_target not in seen_targets:
                seen_targets.add(root_target)
                exported_targets.append(root_target)

        desc_text = description.strip() or f"Exported workspace extension dictionary containing {len(selected)} verified relation(s)."
        depends_literal = "[" + ", ".join(json.dumps(d) for d in dep_pins) + "]"

        lines: list[str] = [
            "// @uypo-kind: dictionary",
            f"// Exported by Uypocessor RelationRegistry ({utc_now_iso()})",
            f"Dictionary {clean_name} {{",
            f"    {json.dumps(desc_text, ensure_ascii=False)}",
            f'    Version = "{version}"',
            '    Language = "6.1"',
            "    Mode = Strict",
            f"    Depends = {depends_literal}",
            "    Requires = []",
            "    Exports = []",
            "",
            "    Boundary {",
            f'        Models = {json.dumps(desc_text, ensure_ascii=False)}',
            '        Does_Not_Grant = ["Host_IO", "Mutation", "Silent_Capability_Escalation"]',
            "    }",
        ]
        if dep_imports:
            lines.append("")
            lines.extend(dep_imports)

        for rec in selected:
            reviewer = rec.review.get("Reviewer", "unknown")
            lines.append("")
            lines.append(
                f"    // Learned relation {rec.relation_key} v{rec.version} | "
                f"origin={rec.origin} | reviewer={reviewer} | sha256={rec.source_hash[:16]}"
            )
            indented = "\n".join("    " + ln if ln.strip() else "" for ln in rec.source.splitlines())
            lines.append(indented)

        lines.append("}")
        rendered = "\n".join(lines) + "\n"

        # Verify exported dictionary parses cleanly in Strict mode before returning/writing
        p = parser or UypoParser()
        parsed = p.parse(rendered, mode="Strict")
        if not parsed.ok:
            detail = parsed.stall.detail if parsed.stall else "Parse error"
            raise ValueError(f"Exported dictionary failed Strict parse verification: {detail}")

        digest = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
        written_path: str | None = None
        if output_path is not None:
            out_p = Path(output_path)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(rendered, encoding="utf-8", newline="\n")
            written_path = str(out_p.resolve())

        meta = {
            "dictionary_name": clean_name,
            "version": version,
            "relations": [f"{r.relation_key}@v{r.version}" for r in selected],
            "dependencies": dep_pins,
            "sha256": digest,
            "output_path": written_path,
        }
        return rendered, meta
