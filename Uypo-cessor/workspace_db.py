"""workspace_db.py — Machine-oriented SQLite Workspace & FIFO Queue for Uypocode v6."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from typing import Any


def _canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, ensure_ascii=False)


def _checksum(payload_json: str) -> str:
    return hashlib.sha256(payload_json.encode("utf-8")).hexdigest()[:16]


class WorkspaceDB:
    def __init__(self, db_path: str = "workspace.db") -> None:
        self.savepoint_depth = 0
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            PRAGMA foreign_keys = ON;
            PRAGMA journal_mode = WAL;

            CREATE TABLE IF NOT EXISTS meta (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            -- 1. Immutable Registry (declared Dictionaries, Structures, Relations)
            CREATE TABLE IF NOT EXISTS registry_modules (
                module_name      TEXT NOT NULL,
                version          TEXT NOT NULL,
                source_sha256    TEXT NOT NULL,
                canonical_source TEXT NOT NULL,
                ast_json         TEXT NOT NULL,
                loaded_at_tick   INTEGER NOT NULL,
                PRIMARY KEY (module_name, version)
            );

            CREATE TABLE IF NOT EXISTS structures (
                name        TEXT PRIMARY KEY,
                module_name TEXT NOT NULL,
                parent_name TEXT,
                mode        TEXT NOT NULL DEFAULT 'Strict',
                extensible  INTEGER NOT NULL DEFAULT 0,
                read_only   INTEGER NOT NULL DEFAULT 0,
                abstract    INTEGER NOT NULL DEFAULT 0,
                fields_json TEXT NOT NULL
            );

            -- 2. Persistent FIFO Instruction Queue
            CREATE TABLE IF NOT EXISTS instruction_queue (
                seq              INTEGER PRIMARY KEY AUTOINCREMENT,
                surface          TEXT NOT NULL,
                route            TEXT NOT NULL,
                raw_source       TEXT NOT NULL,
                canonical_source TEXT,
                ast_json         TEXT NOT NULL,
                status           TEXT NOT NULL DEFAULT 'Pending'
                                 CHECK (status IN (
                                     'Pending', 'Running', 'Done',
                                     'Stalled', 'Waiting_Proposal', 'Rejected'
                                 )),
                proposal_id      TEXT,
                result_json      TEXT,
                created_tick     INTEGER NOT NULL
            );

            -- 3. Live Machine Workspace (checksummed instance envelopes + bindings)
            CREATE TABLE IF NOT EXISTS state_envelopes (
                instance_id      TEXT PRIMARY KEY,
                structure_name   TEXT NOT NULL,
                mode             TEXT NOT NULL,
                extensible       INTEGER NOT NULL,
                read_only        INTEGER NOT NULL,
                payload_json     TEXT NOT NULL,
                payload_checksum TEXT NOT NULL,
                captured_tick    INTEGER NOT NULL,
                tombstoned       INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS bindings (
                name         TEXT PRIMARY KEY,
                value_json   TEXT NOT NULL,
                updated_tick INTEGER NOT NULL
            );

            -- 4. Epistemic Records (Stalls, Productive_Stalls, Semantic_Proposals)
            CREATE TABLE IF NOT EXISTS epistemic_records (
                record_id    TEXT PRIMARY KEY,
                kind         TEXT NOT NULL CHECK (kind IN ('Stall', 'Productive_Stall', 'Semantic_Proposal')),
                status       TEXT NOT NULL CHECK (status IN ('Active', 'Persistent', 'Pending', 'Accepted', 'Rejected', 'Resolved')),
                source_seq   INTEGER REFERENCES instruction_queue(seq),
                payload_json TEXT NOT NULL,
                created_tick INTEGER NOT NULL
            );

            -- 5. Append-Only Snapshots & Execution Log
            CREATE TABLE IF NOT EXISTS snapshots (
                snapshot_id      TEXT PRIMARY KEY,
                instance_id      TEXT NOT NULL,
                structure_name   TEXT NOT NULL,
                label            TEXT NOT NULL DEFAULT '',
                payload_json     TEXT NOT NULL,
                payload_checksum TEXT NOT NULL,
                captured_tick    INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS execution_log (
                log_seq     INTEGER PRIMARY KEY AUTOINCREMENT,
                tick        INTEGER NOT NULL,
                queue_seq   INTEGER REFERENCES instruction_queue(seq),
                route       TEXT NOT NULL,
                event_kind  TEXT NOT NULL,
                detail_json TEXT NOT NULL
            );

            CREATE TRIGGER IF NOT EXISTS trg_no_update_exec_log
            BEFORE UPDATE ON execution_log
            BEGIN SELECT RAISE(ABORT, 'Ledger_History_Rewrite'); END;

            CREATE TRIGGER IF NOT EXISTS trg_no_delete_exec_log
            BEFORE DELETE ON execution_log
            BEGIN SELECT RAISE(ABORT, 'Ledger_History_Rewrite'); END;

            CREATE TRIGGER IF NOT EXISTS trg_no_update_snapshots
            BEFORE UPDATE ON snapshots
            BEGIN SELECT RAISE(ABORT, 'Ledger_History_Rewrite'); END;

            CREATE TRIGGER IF NOT EXISTS trg_no_delete_snapshots
            BEFORE DELETE ON snapshots
            BEGIN SELECT RAISE(ABORT, 'Ledger_History_Rewrite'); END;
            """
        )
        self.conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('tick', '0')")
        self.commit()

    def commit(self) -> None:
        """Leave explicit Transaction savepoints under the evaluator's control."""
        if not self.savepoint_depth:
            self.conn.commit()

    def current_tick(self) -> int:
        row = self.conn.execute("SELECT value FROM meta WHERE key = 'tick'").fetchone()
        return int(row["value"]) if row else 0

    def next_tick(self) -> int:
        t = self.current_tick() + 1
        self.conn.execute("UPDATE meta SET value = ? WHERE key = 'tick'", (str(t),))
        self.commit()
        return t

    # --- FIFO Queue Operations ---

    def enqueue(
        self,
        surface: str,
        route: str,
        raw_source: str,
        canonical_source: str | None,
        ast_dict: dict[str, Any],
    ) -> int:
        tick = self.next_tick()
        cur = self.conn.execute(
            """INSERT INTO instruction_queue
               (surface, route, raw_source, canonical_source, ast_json, status, created_tick)
               VALUES (?, ?, ?, ?, ?, 'Pending', ?)""",
            (surface, route, raw_source, canonical_source, _canonical_json(ast_dict), tick),
        )
        seq = int(cur.lastrowid)
        self.log(tick, seq, route, "ENQUEUED", {"surface": surface, "source": raw_source[:120]})
        self.commit()
        return seq

    def claim_next_pending(self) -> sqlite3.Row | None:
        """Pops the oldest Pending instruction (strict FIFO)."""
        row = self.conn.execute(
            "SELECT * FROM instruction_queue WHERE status = 'Pending' ORDER BY seq ASC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        self.conn.execute(
            "UPDATE instruction_queue SET status = 'Running' WHERE seq = ?",
            (row["seq"],),
        )
        self.commit()
        return row

    def finish_queue_item(
        self,
        seq: int,
        status: str,
        result: Any,
        proposal_id: str | None = None,
    ) -> None:
        self.conn.execute(
            """UPDATE instruction_queue
               SET status = ?, result_json = ?, proposal_id = COALESCE(?, proposal_id)
               WHERE seq = ?""",
            (status, _canonical_json(result), proposal_id, seq),
        )
        self.commit()

    def list_queue(self, limit: int = 25) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM instruction_queue ORDER BY seq DESC LIMIT ?",
            (limit,),
        ).fetchall()

    # --- Registry Operations ---

    def save_module(
        self,
        module_name: str,
        version: str,
        canonical_source: str,
        ast_dict: dict[str, Any],
    ) -> None:
        tick = self.current_tick()
        sha = hashlib.sha256(canonical_source.encode("utf-8")).hexdigest()
        self.conn.execute(
            """INSERT OR REPLACE INTO registry_modules
               (module_name, version, source_sha256, canonical_source, ast_json, loaded_at_tick)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (module_name, version, sha, canonical_source, _canonical_json(ast_dict), tick),
        )
        self.commit()

    def save_structure(
        self,
        name: str,
        module_name: str,
        parent_name: str | None,
        mode: str,
        extensible: bool,
        read_only: bool,
        abstract: bool,
        fields: dict[str, Any],
    ) -> None:
        self.conn.execute(
            """INSERT OR REPLACE INTO structures
               (name, module_name, parent_name, mode, extensible, read_only, abstract, fields_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                name,
                module_name,
                parent_name,
                mode,
                int(extensible),
                int(read_only),
                int(abstract),
                _canonical_json(fields),
            ),
        )
        self.commit()

    def get_structure(self, name: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM structures WHERE name = ?", (name,)).fetchone()

    def all_registry_sources(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT canonical_source FROM registry_modules ORDER BY loaded_at_tick ASC"
        ).fetchall()
        return [r["canonical_source"] for r in rows]

    # --- Workspace Instances, Bindings & Snapshots ---

    def create_instance(
        self,
        structure_name: str,
        mode: str,
        extensible: bool,
        read_only: bool,
        fields: dict[str, Any],
    ) -> str:
        inst_id = f"inst-{uuid.uuid4().hex[:8]}"
        payload = _canonical_json(fields)
        tick = self.current_tick()
        self.conn.execute(
            """INSERT INTO state_envelopes
               (instance_id, structure_name, mode, extensible, read_only,
                payload_json, payload_checksum, captured_tick)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                inst_id,
                structure_name,
                mode,
                int(extensible),
                int(read_only),
                payload,
                _checksum(payload),
                tick,
            ),
        )
        self.commit()
        return inst_id

    def get_instance(self, instance_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM state_envelopes WHERE instance_id = ? AND tombstoned = 0",
            (instance_id,),
        ).fetchone()

    def update_instance_fields(self, instance_id: str, fields: dict[str, Any]) -> None:
        payload = _canonical_json(fields)
        tick = self.current_tick()
        self.conn.execute(
            """UPDATE state_envelopes
               SET payload_json = ?, payload_checksum = ?, captured_tick = ?
               WHERE instance_id = ?""",
            (payload, _checksum(payload), tick, instance_id),
        )
        self.commit()

    def set_binding(self, name: str, value: Any) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO bindings (name, value_json, updated_tick) VALUES (?, ?, ?)",
            (name, _canonical_json(value), self.current_tick()),
        )
        self.commit()

    def get_binding(self, name: str) -> tuple[bool, Any]:
        row = self.conn.execute("SELECT value_json FROM bindings WHERE name = ?", (name,)).fetchone()
        if row is None:
            return False, None
        return True, json.loads(row["value_json"])

    def list_bindings(self) -> dict[str, Any]:
        rows = self.conn.execute("SELECT name, value_json FROM bindings ORDER BY name ASC").fetchall()
        return {r["name"]: json.loads(r["value_json"]) for r in rows}

    def list_instances(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM state_envelopes WHERE tombstoned = 0 ORDER BY captured_tick DESC"
        ).fetchall()

    def save_snapshot(
        self,
        instance_id: str,
        structure_name: str,
        label: str,
        fields: dict[str, Any],
    ) -> str:
        snap_id = f"snap-{uuid.uuid4().hex[:8]}"
        payload = _canonical_json(fields)
        self.conn.execute(
            """INSERT INTO snapshots
               (snapshot_id, instance_id, structure_name, label,
                payload_json, payload_checksum, captured_tick)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (snap_id, instance_id, structure_name, label, payload, _checksum(payload), self.current_tick()),
        )
        self.commit()
        return snap_id

    def get_snapshot(self, snapshot_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM snapshots WHERE snapshot_id = ?",
            (snapshot_id,),
        ).fetchone()

    # --- Epistemic Records & Append-Only Audit Log ---

    def add_epistemic(
        self,
        kind: str,
        status: str,
        payload: dict[str, Any],
        source_seq: int | None = None,
    ) -> str:
        prefix = {"Stall": "stl", "Productive_Stall": "pstl", "Semantic_Proposal": "prop"}[kind]
        rec_id = f"{prefix}-{uuid.uuid4().hex[:8]}"
        self.conn.execute(
            """INSERT INTO epistemic_records
               (record_id, kind, status, source_seq, payload_json, created_tick)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (rec_id, kind, status, source_seq, _canonical_json(payload), self.current_tick()),
        )
        self.commit()
        return rec_id

    def get_epistemic(self, record_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM epistemic_records WHERE record_id = ?",
            (record_id,),
        ).fetchone()

    def update_epistemic_status(self, record_id: str, status: str) -> None:
        self.conn.execute(
            "UPDATE epistemic_records SET status = ? WHERE record_id = ?",
            (status, record_id),
        )
        self.commit()

    def list_epistemic(self, kind: str | None = None, status: str | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM epistemic_records WHERE 1=1"
        params: list[Any] = []
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        if status:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY created_tick DESC"
        return self.conn.execute(sql, params).fetchall()

    def log(
        self,
        tick: int,
        queue_seq: int | None,
        route: str,
        event_kind: str,
        detail: dict[str, Any],
    ) -> None:
        self.conn.execute(
            """INSERT INTO execution_log (tick, queue_seq, route, event_kind, detail_json)
               VALUES (?, ?, ?, ?, ?)""",
            (tick, queue_seq, route, event_kind, _canonical_json(detail)),
        )

    def recent_logs(self, limit: int = 25) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM execution_log ORDER BY log_seq DESC LIMIT ?",
            (limit,),
        ).fetchall()

    # --- Compact Workspace Slice for LLM & Human Debug Markdown Dump ---

    def build_workspace_slice(self, max_chars: int = 1200) -> str:
        lines: list[str] = ["ACTIVE WORKSPACE STATE:"]
        bindings = self.list_bindings()
        inst_map = {r["instance_id"]: r for r in self.list_instances()}
        for name, val in bindings.items():
            if isinstance(val, dict) and val.get("__uypo__") == "InstanceRef":
                row = inst_map.get(val["instance_id"])
                fields = row["payload_json"] if row else "{}"
                line = f"  {name} ({val['structure_name']}, id={val['instance_id']}): {fields}"
            else:
                line = f"  {name} = {_canonical_json(val)}"
            if sum(len(x) for x in lines) + len(line) > max_chars:
                lines.append("  # [TRUNCATED]")
                break
            lines.append(line)
        return "\n".join(lines)

    def render_markdown_dump(self) -> str:
        """On-demand human-readable debug view rendered from SQLite."""
        lines = [
            f"# Uypocode Workspace Debug Dump (Tick {self.current_tick()})",
            "",
            "## Registered Structures",
        ]
        structs = self.conn.execute("SELECT * FROM structures ORDER BY name ASC").fetchall()
        if not structs:
            lines.append("_None_")
        for s in structs:
            lines.append(
                f"- **{s['name']}** (`{s['module_name']}`, mode=`{s['mode']}`, "
                f"extensible={bool(s['extensible'])}, read_only={bool(s['read_only'])}): "
                f"`{s['fields_json']}`"
            )

        lines.extend(["", "## Live Bindings & Instances"])
        inst_map = {r["instance_id"]: r for r in self.list_instances()}
        bindings = self.list_bindings()
        if not bindings:
            lines.append("_None_")
        for name, val in bindings.items():
            if isinstance(val, dict) and val.get("__uypo__") == "InstanceRef":
                row = inst_map.get(val["instance_id"])
                payload = row["payload_json"] if row else "{}"
                chk = row["payload_checksum"] if row else "-"
                lines.append(f"- **{name}** -> `{val['structure_name']}` (`{val['instance_id']}`, sha=`{chk}`): `{payload}`")
            else:
                lines.append(f"- **{name}** = `{_canonical_json(val)}`")

        lines.extend(["", "## Epistemic Records (Proposals, Stalls, Productive Stalls)"])
        recs = self.list_epistemic()
        if not recs:
            lines.append("_None_")
        for r in recs:
            lines.append(f"- `{r['record_id']}` [{r['kind']} / {r['status']}]: `{r['payload_json']}`")

        lines.extend(["", "## Recent FIFO Queue"])
        for q in reversed(self.list_queue(20)):
            lines.append(
                f"- #{q['seq']} [{q['status']}] ({q['surface']} -> {q['route']}): "
                f"`{q['raw_source'].splitlines()[0]}`"
            )

        lines.extend(["", "## Recent Execution Log"])
        for lg in reversed(self.recent_logs(25)):
            lines.append(
                f"- log#{lg['log_seq']} (tick {lg['tick']}, q#{lg['queue_seq']}) "
                f"**{lg['event_kind']}** [{lg['route']}]: `{lg['detail_json']}`"
            )

        return "\n".join(lines) + "\n"