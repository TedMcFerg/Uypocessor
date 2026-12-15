"""Unified append-only SQLite program journal and pluggable persistence protocol."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Iterator, Protocol, runtime_checkable
import uuid


@dataclass(frozen=True)
class JournalEntry:
    seq: int
    seed: str
    source: str
    pins: dict[str, list[str]]
    budget: int
    boot: bool


@dataclass(frozen=True)
class SnapshotRecord:
    snapshot_id: str
    label: str
    revision: int
    created_at: str


@runtime_checkable
class WorkspaceStore(Protocol):
    """Minimal persistence contract for Uypocessor sessions."""

    @contextmanager
    def write_transaction(self) -> Iterator[None]: ...

    def entries_after(self, revision: int) -> list[JournalEntry]: ...

    def latest_revision(self) -> int: ...

    def append(
        self,
        *,
        seed: str,
        source: str,
        pins: dict[str, list[str]],
        budget: int,
        boot: bool,
    ) -> int: ...

    def pop_last_non_boot(self) -> JournalEntry | None: ...

    def save_snapshot(self, label: str, revision: int) -> SnapshotRecord: ...

    def get_snapshot(self, snapshot_id_or_label: str) -> SnapshotRecord | None: ...

    def list_snapshots(self) -> list[SnapshotRecord]: ...

    def truncate_after(self, revision: int) -> int: ...

    def close(self) -> None: ...


class SQLiteJournalStore:
    """Deterministic append-only SQLite journal with named revision snapshots."""

    def __init__(self, db: str | Path = ":memory:") -> None:
        if db != ":memory:":
            path = Path(db)
            path.parent.mkdir(parents=True, exist_ok=True)
            db_arg = str(path)
        else:
            db_arg = ":memory:"
        self.path = db_arg
        self.db = sqlite3.connect(db_arg, timeout=15)
        self.db.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self.db:
            self.db.execute(
                """
                CREATE TABLE IF NOT EXISTS uypo_programs (
                    seq INTEGER PRIMARY KEY,
                    seed TEXT UNIQUE NOT NULL,
                    source TEXT NOT NULL,
                    pins TEXT NOT NULL,
                    budget INTEGER NOT NULL,
                    boot INTEGER NOT NULL
                )
                """
            )
            self.db.execute(
                """
                CREATE TABLE IF NOT EXISTS uypo_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    @contextmanager
    def write_transaction(self) -> Iterator[None]:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def latest_revision(self) -> int:
        row = self.db.execute("SELECT COALESCE(MAX(seq), 0) AS rev FROM uypo_programs").fetchone()
        return int(row["rev"]) if row is not None else 0

    def entries_after(self, revision: int) -> list[JournalEntry]:
        rows = self.db.execute(
            "SELECT seq, seed, source, pins, budget, boot FROM uypo_programs WHERE seq > ? ORDER BY seq",
            (revision,),
        ).fetchall()
        return [
            JournalEntry(
                seq=int(r["seq"]),
                seed=str(r["seed"]),
                source=str(r["source"]),
                pins=json.loads(r["pins"]),
                budget=int(r["budget"]),
                boot=bool(r["boot"]),
            )
            for r in rows
        ]

    def append(
        self,
        *,
        seed: str,
        source: str,
        pins: dict[str, list[str]],
        budget: int,
        boot: bool,
    ) -> int:
        cursor = self.db.execute(
            "INSERT INTO uypo_programs(seed, source, pins, budget, boot) VALUES (?, ?, ?, ?, ?)",
            (seed, source, json.dumps(pins, sort_keys=True), int(budget), int(boot)),
        )
        return int(cursor.lastrowid)

    def pop_last_non_boot(self) -> JournalEntry | None:
        row = self.db.execute(
            "SELECT seq, seed, source, pins, budget, boot FROM uypo_programs ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        if row is None or bool(row["boot"]):
            return None
        entry = JournalEntry(
            seq=int(row["seq"]),
            seed=str(row["seed"]),
            source=str(row["source"]),
            pins=json.loads(row["pins"]),
            budget=int(row["budget"]),
            boot=bool(row["boot"]),
        )
        self.db.execute("DELETE FROM uypo_programs WHERE seq = ?", (entry.seq,))
        return entry

    def save_snapshot(self, label: str, revision: int) -> SnapshotRecord:
        snap_id = f"snap-{uuid.uuid4().hex[:10]}"
        clean_label = label.strip() or snap_id
        created_at = datetime.now(timezone.utc).isoformat()
        with self.db:
            self.db.execute(
                "INSERT INTO uypo_snapshots(snapshot_id, label, revision, created_at) VALUES (?, ?, ?, ?)",
                (snap_id, clean_label, int(revision), created_at),
            )
        return SnapshotRecord(snap_id, clean_label, int(revision), created_at)

    def get_snapshot(self, snapshot_id_or_label: str) -> SnapshotRecord | None:
        row = self.db.execute(
            "SELECT snapshot_id, label, revision, created_at FROM uypo_snapshots "
            "WHERE snapshot_id = ? OR label = ? ORDER BY rowid DESC LIMIT 1",
            (snapshot_id_or_label, snapshot_id_or_label),
        ).fetchone()
        if row is None:
            return None
        return SnapshotRecord(
            snapshot_id=str(row["snapshot_id"]),
            label=str(row["label"]),
            revision=int(row["revision"]),
            created_at=str(row["created_at"]),
        )

    def list_snapshots(self) -> list[SnapshotRecord]:
        rows = self.db.execute(
            "SELECT snapshot_id, label, revision, created_at FROM uypo_snapshots ORDER BY rowid ASC"
        ).fetchall()
        return [
            SnapshotRecord(
                snapshot_id=str(r["snapshot_id"]),
                label=str(r["label"]),
                revision=int(r["revision"]),
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

    def truncate_after(self, revision: int) -> int:
        cursor = self.db.execute("DELETE FROM uypo_programs WHERE seq > ?", (int(revision),))
        return int(cursor.rowcount)

    def close(self) -> None:
        self.db.close()
