from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Iterable

import psycopg

from .mapper import SampleRecord

logger = logging.getLogger(__name__)


class TimescaleWriter:
    """Writes batched samples into TimescaleDB with an in-memory metrics_catalog cache."""

    def __init__(self, dsn: str, compress_safe_days: int = 13) -> None:
        self.dsn = dsn
        self.compress_safe_days = compress_safe_days
        self._conn: psycopg.Connection | None = None
        self._catalog_cache: dict[tuple[str, str, str], int] = {}

    def connect(self) -> None:
        if self._conn is not None and not self._conn.closed:
            return
        self._conn = psycopg.connect(self.dsn, autocommit=False)
        logger.info("Connected to TimescaleDB")

    def close(self) -> None:
        if self._conn is not None and not self._conn.closed:
            self._conn.close()
        self._conn = None

    def _reset_connection(self) -> None:
        try:
            self.close()
        except Exception:
            self._conn = None

    def _resolve_metric_id(self, cur: psycopg.Cursor, record: SampleRecord) -> int:
        key = (record.source, record.device, record.metric)
        cached = self._catalog_cache.get(key)
        if cached is not None:
            return cached

        cur.execute(
            """
            INSERT INTO metrics_catalog (source, device, metric, metric_type, unit, tags)
            VALUES (%s, %s, %s, %s, %s, %s::jsonb)
            ON CONFLICT (source, device, metric) DO NOTHING
            RETURNING metric_id
            """,
            (
                record.source,
                record.device,
                record.metric,
                record.metric_type,
                record.unit,
                json.dumps(record.tags, separators=(",", ":")),
            ),
        )
        row = cur.fetchone()
        if row is None:
            cur.execute(
                """
                SELECT metric_id
                FROM metrics_catalog
                WHERE source = %s AND device = %s AND metric = %s
                """,
                key,
            )
            row = cur.fetchone()

        metric_id = int(row[0])
        self._catalog_cache[key] = metric_id
        return metric_id

    def write_batch(self, records: Iterable[SampleRecord]) -> int:
        items = list(records)
        if not items:
            return 0

        try:
            self.connect()
            assert self._conn is not None

            cutoff = datetime.now(timezone.utc) - timedelta(days=self.compress_safe_days)
            recent_rows: list[tuple[datetime, int, float]] = []
            old_rows: list[tuple[datetime, int, float]] = []

            with self._conn.cursor() as cur:
                for rec in items:
                    metric_id = self._resolve_metric_id(cur, rec)
                    row = (rec.timestamp, metric_id, rec.value)
                    if rec.timestamp >= cutoff:
                        recent_rows.append(row)
                    else:
                        old_rows.append(row)

                if recent_rows:
                    cur.executemany(
                        """
                        INSERT INTO metric_samples (time, metric_id, value)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (metric_id, time) DO UPDATE
                        SET value = EXCLUDED.value
                        """,
                        recent_rows,
                    )

                if old_rows:
                    cur.executemany(
                        """
                        INSERT INTO metric_samples (time, metric_id, value)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (metric_id, time) DO NOTHING
                        """,
                        old_rows,
                    )

            self._conn.commit()
            return len(items)
        except Exception:
            if self._conn is not None and not self._conn.closed:
                try:
                    self._conn.rollback()
                except Exception:
                    pass
            self._reset_connection()
            raise
