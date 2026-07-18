from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir = self.data_dir / "snapshots"
        self.runs_dir = self.data_dir / "runs"
        self.snapshots_dir.mkdir(exist_ok=True)
        self.runs_dir.mkdir(exist_ok=True)
        self.database = self.data_dir / "benchmark.sqlite3"
        self._write_lock = threading.Lock()
        self._initialize()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            self.database, timeout=30, isolation_level=None
        )
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    idempotency_key TEXT UNIQUE NOT NULL,
                    trigger_kind TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    estimated_cost_cny REAL NOT NULL DEFAULT 0,
                    actual_cost_cny REAL NOT NULL DEFAULT 0,
                    error TEXT,
                    checkpoint_path TEXT,
                    snapshot_id TEXT
                );
                CREATE TABLE IF NOT EXISTS snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    path TEXT UNIQUE NOT NULL,
                    created_at TEXT NOT NULL,
                    protocol_version TEXT NOT NULL,
                    approved_main INTEGER NOT NULL,
                    sha256 TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runs_status
                    ON runs(status, created_at);
                CREATE INDEX IF NOT EXISTS idx_snapshots_created
                    ON snapshots(created_at DESC);
                """
            )

    @staticmethod
    def row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    def create_run(
        self,
        idempotency_key: str,
        trigger_kind: str,
        mode: str,
        estimated_cost_cny: float,
    ) -> tuple[dict[str, Any], bool]:
        with self._write_lock, self.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM runs WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                connection.execute("COMMIT")
                return dict(existing), False
            run_id = f"run-{uuid.uuid4().hex[:16]}"
            checkpoint = self.runs_dir / run_id / "checkpoint.json"
            checkpoint.parent.mkdir(parents=True, exist_ok=True)
            connection.execute(
                """
                INSERT INTO runs(
                    run_id,idempotency_key,trigger_kind,mode,status,created_at,
                    estimated_cost_cny,checkpoint_path
                ) VALUES(?,?,?,?,?,?,?,?)
                """,
                (
                    run_id,
                    idempotency_key,
                    trigger_kind,
                    mode,
                    "queued",
                    utc_now(),
                    estimated_cost_cny,
                    str(checkpoint),
                ),
            )
            row = connection.execute(
                "SELECT * FROM runs WHERE run_id=?", (run_id,)
            ).fetchone()
            connection.execute("COMMIT")
            return dict(row), True

    def update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        allowed = {
            "status",
            "started_at",
            "finished_at",
            "attempts",
            "actual_cost_cny",
            "error",
            "snapshot_id",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported run fields: {sorted(unknown)}")
        assignments = ", ".join(f"{key}=?" for key in fields)
        with self._write_lock, self.connect() as connection:
            connection.execute(
                f"UPDATE runs SET {assignments} WHERE run_id=?",
                (*fields.values(), run_id),
            )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self.row(
                connection.execute(
                    "SELECT * FROM runs WHERE run_id=?", (run_id,)
                ).fetchone()
            )

    def get_by_idempotency(
        self, idempotency_key: str
    ) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self.row(
                connection.execute(
                    "SELECT * FROM runs WHERE idempotency_key=?",
                    (idempotency_key,),
                ).fetchone()
            )

    def active_run(self) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self.row(
                connection.execute(
                    """
                    SELECT * FROM runs
                    WHERE status IN ('queued','running','retrying')
                    ORDER BY created_at LIMIT 1
                    """
                ).fetchone()
            )

    def recent_runs(self, limit: int = 25) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                )
            ]

    def latest_counted_run(self) -> dict[str, Any] | None:
        with self.connect() as connection:
            return self.row(
                connection.execute(
                    """
                    SELECT * FROM runs
                    WHERE status IN ('complete','mock_complete')
                    ORDER BY finished_at DESC LIMIT 1
                    """
                ).fetchone()
            )

    def cost_today(self) -> float:
        today = datetime.now(timezone.utc).date().isoformat()
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT COALESCE(SUM(actual_cost_cny),0) AS total
                FROM runs
                WHERE substr(COALESCE(finished_at,created_at),1,10)=?
                """,
                (today,),
            ).fetchone()
            return float(row["total"])

    def total_run_cost(self) -> float:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(SUM(actual_cost_cny),0) AS total FROM runs"
            ).fetchone()
            return float(row["total"])

    def register_snapshot(
        self,
        snapshot_id: str,
        path: Path,
        created_at: str,
        protocol_version: str,
        approved_main: bool,
        sha256: str,
    ) -> None:
        with self._write_lock, self.connect() as connection:
            connection.execute(
                """
                INSERT INTO snapshots(
                    snapshot_id,path,created_at,protocol_version,
                    approved_main,sha256
                ) VALUES(?,?,?,?,?,?)
                ON CONFLICT(snapshot_id) DO UPDATE SET
                    path=excluded.path,
                    created_at=excluded.created_at,
                    protocol_version=excluded.protocol_version,
                    approved_main=excluded.approved_main,
                    sha256=excluded.sha256
                """,
                (
                    snapshot_id,
                    str(path),
                    created_at,
                    protocol_version,
                    int(approved_main),
                    sha256,
                ),
            )

    def snapshots(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as connection:
            return [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT snapshot_id,created_at,protocol_version,
                           approved_main,sha256
                    FROM snapshots
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (limit,),
                )
            ]

    def latest_snapshot(self, approved_only: bool = True) -> dict[str, Any]:
        where = "WHERE approved_main=1" if approved_only else ""
        with self.connect() as connection:
            row = connection.execute(
                f"SELECT * FROM snapshots {where} "
                "ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
        if row is None:
            raise FileNotFoundError("no registered benchmark snapshot")
        return json.loads(Path(row["path"]).read_text(encoding="utf-8"))
