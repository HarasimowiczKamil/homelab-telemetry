from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .mapper import SampleRecord

logger = logging.getLogger(__name__)


class SqliteSpool:
    """Durable local SQLite buffer for samples when TimescaleDB is temporarily unreachable."""

    def __init__(self, db_path: str | Path, max_records: int = 100_000) -> None:
        self.db_path = Path(db_path)
        self.max_records = max_records
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS spool_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    device TEXT NOT NULL,
                    metric TEXT NOT NULL,
                    metric_type TEXT NOT NULL,
                    unit TEXT NOT NULL,
                    value REAL NOT NULL,
                    ts TEXT NOT NULL,
                    tags TEXT NOT NULL
                )
                """
            )

    def push(self, records: Iterable[SampleRecord]) -> int:
        rows = [
            (
                r.source,
                r.device,
                r.metric,
                r.metric_type,
                r.unit,
                r.value,
                r.timestamp.astimezone(timezone.utc).isoformat(),
                json.dumps(r.tags, separators=(",", ":")),
            )
            for r in records
        ]
        if not rows:
            return 0

        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO spool_samples (source, device, metric, metric_type, unit, value, ts, tags)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            cur = self._conn.execute("SELECT COUNT(*) FROM spool_samples")
            total = cur.fetchone()[0]
            overflow = total - self.max_records
            if overflow > 0:
                logger.warning("Spool overflow (%d > %d); dropping %d oldest records", total, self.max_records, overflow)
                self._conn.execute(
                    """
                    DELETE FROM spool_samples
                    WHERE id IN (
                        SELECT id FROM spool_samples ORDER BY id ASC LIMIT ?
                    )
                    """,
                    (overflow,),
                )
        return len(rows)

    def count(self) -> int:
        with self._lock:
            cur = self._conn.execute("SELECT COUNT(*) FROM spool_samples")
            return int(cur.fetchone()[0])

    def peek_batch(self, limit: int = 500) -> list[tuple[int, SampleRecord]]:
        with self._lock:
            cur = self._conn.execute(
                """
                SELECT id, source, device, metric, metric_type, unit, value, ts, tags
                FROM spool_samples
                ORDER BY id ASC
                LIMIT ?
                """,
                (limit,),
            )
            rows = cur.fetchall()
        result: list[tuple[int, SampleRecord]] = []
        for row_id, source, device, metric, metric_type, unit, value, ts_str, tags_str in rows:
            ts = datetime.fromisoformat(ts_str)
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            tags = json.loads(tags_str) if tags_str else {}
            result.append(
                (
                    int(row_id),
                    SampleRecord(
                        source=source,
                        device=device,
                        metric=metric,
                        metric_type=metric_type,
                        unit=unit,
                        value=float(value),
                        timestamp=ts.astimezone(timezone.utc),
                        tags=tags,
                    ),
                )
            )
        return result

    def delete_ids(self, ids: list[int]) -> None:
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        with self._lock, self._conn:
            self._conn.execute(f"DELETE FROM spool_samples WHERE id IN ({placeholders})", ids)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
