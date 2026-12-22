import threading
from datetime import datetime, timezone

from src.mapper import SampleRecord
from src.spool import SqliteSpool


def _sample(val: float) -> SampleRecord:
    return SampleRecord(
        source="ts3",
        device="main",
        metric="clients_online",
        metric_type="gauge",
        unit="users",
        value=val,
        timestamp=datetime(2026, 12, 9, 10, 0, int(val) % 60, tzinfo=timezone.utc),
        tags={"env": "test"},
    )


def test_spool_push_peek_and_delete(tmp_path):
    spool = SqliteSpool(tmp_path / "spool.db", max_records=100)
    try:
        pushed = spool.push([_sample(1), _sample(2), _sample(3)])
        assert pushed == 3
        assert spool.count() == 3

        batch = spool.peek_batch(limit=2)
        assert len(batch) == 2
        assert [rec.value for _, rec in batch] == [1.0, 2.0]

        spool.delete_ids([row_id for row_id, _ in batch])
        assert spool.count() == 1

        remaining = spool.peek_batch(limit=10)
        assert len(remaining) == 1
        assert remaining[0][1].value == 3.0
    finally:
        spool.close()


def test_spool_enforces_max_records_by_dropping_oldest(tmp_path):
    spool = SqliteSpool(tmp_path / "spool.db", max_records=3)
    try:
        spool.push([_sample(1), _sample(2), _sample(3), _sample(4), _sample(5)])
        assert spool.count() == 3
        batch = spool.peek_batch(limit=10)
        assert [rec.value for _, rec in batch] == [3.0, 4.0, 5.0]
    finally:
        spool.close()


def test_spool_concurrent_access_is_thread_safe(tmp_path):
    spool = SqliteSpool(tmp_path / "spool.db", max_records=10_000)
    errors: list[Exception] = []

    def worker(offset: int) -> None:
        try:
            for i in range(100):
                spool.push([_sample(offset + i)])
                batch = spool.peek_batch(limit=5)
                if batch:
                    spool.delete_ids([batch[0][0]])
                _ = spool.count()
        except Exception as exc:
            errors.append(exc)

    try:
        threads = [threading.Thread(target=worker, args=(idx * 100,)) for idx in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
    finally:
        spool.close()
