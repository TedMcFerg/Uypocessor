"""Persistent lifecycle audit log and operational usage telemetry for dynamic v7 relations.

Tracks the complete 9-state relation lifecycle:
    Unknown -> Discovered -> Proposed -> Validated -> Reviewed
    -> Installed -> Active -> Deprecated -> Revoked

Keeps operational execution telemetry (successful uses, failed uses, step
counts, elapsed wall-clock milliseconds) strictly separate from semantic
confidence scores.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import sqlite3
from typing import Any

LIFECYCLE_STATES: tuple[str, ...] = (
    "Unknown",
    "Discovered",
    "Proposed",
    "Validated",
    "Reviewed",
    "Installed",
    "Active",
    "Deprecated",
    "Revoked",
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class HistoryEvent:
    """One immutable lifecycle transition recorded in ``uypo_relation_events``."""

    event_id: int
    relation_key: str
    version: int
    candidate_id: str
    state: str
    actor: str
    detail: dict[str, Any]
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class UsageMetrics:
    """Operational runtime telemetry for one installed relation version (independent of confidence)."""

    relation_key: str
    version: int
    success_count: int = 0
    failure_count: int = 0
    total_steps: int = 0
    total_ms: float = 0.0
    last_used_revision: int | None = None
    last_error: str | None = None

    @property
    def total_uses(self) -> int:
        return self.success_count + self.failure_count

    @property
    def avg_ms(self) -> float:
        return round(self.total_ms / self.total_uses, 4) if self.total_uses else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "relation_key": self.relation_key,
            "version": self.version,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "total_uses": self.total_uses,
            "total_steps": self.total_steps,
            "total_ms": round(self.total_ms, 4),
            "avg_ms": self.avg_ms,
            "last_used_revision": self.last_used_revision,
            "last_error": self.last_error,
        }


class RelationHistoryStore:
    """SQLite-backed audit history and usage telemetry store inside the workspace DB."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db
        self.ensure_schema()

    def ensure_schema(self) -> None:
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS uypo_relation_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                relation_key TEXT NOT NULL,
                version INTEGER NOT NULL,
                candidate_id TEXT NOT NULL,
                state TEXT NOT NULL,
                actor TEXT NOT NULL,
                detail_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )"""
        )
        self.db.execute(
            """CREATE INDEX IF NOT EXISTS idx_uypo_relation_events_key
               ON uypo_relation_events(relation_key, event_id)"""
        )
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS uypo_relation_metrics (
                relation_key TEXT NOT NULL,
                version INTEGER NOT NULL,
                success_count INTEGER NOT NULL DEFAULT 0,
                failure_count INTEGER NOT NULL DEFAULT 0,
                total_steps INTEGER NOT NULL DEFAULT 0,
                total_ms REAL NOT NULL DEFAULT 0.0,
                last_used_revision INTEGER,
                last_error TEXT,
                PRIMARY KEY (relation_key, version)
            )"""
        )

    def record_event(
        self,
        relation_key: str,
        *,
        state: str,
        version: int = 0,
        candidate_id: str = "",
        actor: str = "system",
        detail: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> HistoryEvent:
        if state not in LIFECYCLE_STATES:
            raise ValueError(f"Unknown relation lifecycle state: {state!r}")
        now = utc_now_iso()
        payload = json.dumps(detail or {}, sort_keys=True, ensure_ascii=False)
        if commit and not self.db.in_transaction:
            with self.db:
                cur = self.db.execute(
                    """INSERT INTO uypo_relation_events
                       (relation_key, version, candidate_id, state, actor, detail_json, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (relation_key, int(version), candidate_id, state, actor, payload, now),
                )
                eid = int(cur.lastrowid)
        else:
            cur = self.db.execute(
                """INSERT INTO uypo_relation_events
                   (relation_key, version, candidate_id, state, actor, detail_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (relation_key, int(version), candidate_id, state, actor, payload, now),
            )
            eid = int(cur.lastrowid)
        return HistoryEvent(
            event_id=eid,
            relation_key=relation_key,
            version=int(version),
            candidate_id=candidate_id,
            state=state,
            actor=actor,
            detail=dict(detail or {}),
            created_at=now,
        )

    def events(self, relation_key: str | None = None, *, limit: int = 100) -> list[HistoryEvent]:
        if relation_key:
            rows = self.db.execute(
                """SELECT * FROM uypo_relation_events
                   WHERE relation_key = ?
                   ORDER BY event_id ASC LIMIT ?""",
                (relation_key, int(limit)),
            ).fetchall()
        else:
            rows = self.db.execute(
                """SELECT * FROM uypo_relation_events
                   ORDER BY event_id ASC LIMIT ?""",
                (int(limit),),
            ).fetchall()
        out: list[HistoryEvent] = []
        for r in rows:
            try:
                det = json.loads(r["detail_json"])
            except json.JSONDecodeError:
                det = {}
            out.append(HistoryEvent(
                event_id=int(r["event_id"]),
                relation_key=str(r["relation_key"]),
                version=int(r["version"]),
                candidate_id=str(r["candidate_id"]),
                state=str(r["state"]),
                actor=str(r["actor"]),
                detail=det if isinstance(det, dict) else {},
                created_at=str(r["created_at"]),
            ))
        return out

    def init_metrics(self, relation_key: str, version: int, *, commit: bool = False) -> None:
        sql = """INSERT OR IGNORE INTO uypo_relation_metrics
                 (relation_key, version, success_count, failure_count, total_steps, total_ms)
                 VALUES (?, ?, 0, 0, 0, 0.0)"""
        if commit and not self.db.in_transaction:
            with self.db:
                self.db.execute(sql, (relation_key, int(version)))
        else:
            self.db.execute(sql, (relation_key, int(version)))

    def record_use(
        self,
        relation_key: str,
        version: int,
        *,
        ok: bool,
        steps: int = 0,
        elapsed_ms: float = 0.0,
        revision: int | None = None,
        error: str | None = None,
    ) -> None:
        succ = 1 if ok else 0
        fail = 0 if ok else 1
        sql_init = """INSERT OR IGNORE INTO uypo_relation_metrics
                      (relation_key, version, success_count, failure_count, total_steps, total_ms)
                      VALUES (?, ?, 0, 0, 0, 0.0)"""
        sql_upd = """UPDATE uypo_relation_metrics
                     SET success_count = success_count + ?,
                         failure_count = failure_count + ?,
                         total_steps = total_steps + ?,
                         total_ms = total_ms + ?,
                         last_used_revision = COALESCE(?, last_used_revision),
                         last_error = CASE WHEN ? IS NOT NULL THEN ? ELSE last_error END
                     WHERE relation_key = ? AND version = ?"""
        params = (succ, fail, int(max(0, steps)), float(max(0.0, elapsed_ms)), revision, error, error, relation_key, int(version))
        if not self.db.in_transaction:
            with self.db:
                self.db.execute(sql_init, (relation_key, int(version)))
                self.db.execute(sql_upd, params)
        else:
            self.db.execute(sql_init, (relation_key, int(version)))
            self.db.execute(sql_upd, params)

    def get_metrics(self, relation_key: str, version: int | None = None) -> UsageMetrics | None:
        if version is not None:
            row = self.db.execute(
                "SELECT * FROM uypo_relation_metrics WHERE relation_key = ? AND version = ?",
                (relation_key, int(version)),
            ).fetchone()
        else:
            row = self.db.execute(
                "SELECT * FROM uypo_relation_metrics WHERE relation_key = ? ORDER BY version DESC LIMIT 1",
                (relation_key,),
            ).fetchone()
        if row is None:
            return None
        return UsageMetrics(
            relation_key=str(row["relation_key"]),
            version=int(row["version"]),
            success_count=int(row["success_count"]),
            failure_count=int(row["failure_count"]),
            total_steps=int(row["total_steps"]),
            total_ms=float(row["total_ms"]),
            last_used_revision=row["last_used_revision"],
            last_error=row["last_error"],
        )

    def all_metrics(self) -> list[UsageMetrics]:
        rows = self.db.execute(
            "SELECT * FROM uypo_relation_metrics ORDER BY relation_key ASC, version DESC"
        ).fetchall()
        return [
            UsageMetrics(
                relation_key=str(r["relation_key"]),
                version=int(r["version"]),
                success_count=int(r["success_count"]),
                failure_count=int(r["failure_count"]),
                total_steps=int(r["total_steps"]),
                total_ms=float(r["total_ms"]),
                last_used_revision=r["last_used_revision"],
                last_error=r["last_error"],
            )
            for r in rows
        ]
