"""Memory-management: idle rate-limit buckets and terminal reservation rows are reclaimed."""

import time
from pathlib import Path

from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.main import _sweep_once
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.governance_service import GovernanceService


def test_rate_limiter_drops_idle_buckets_keeps_active() -> None:
    limiter = TokenBucketLimiter()
    for i in range(1000):  # 1000 distinct users -> 1000 buckets
        limiter.consume(bucket_key=f"user:{i}", rpm_limit=60)
    assert len(limiter._buckets) == 1000

    # Nothing is old enough yet: a huge threshold prunes nothing.
    assert limiter.prune_idle(max_idle_seconds=10_000) == 0
    assert len(limiter._buckets) == 1000

    # Age all buckets, then touch one so it stays active; only the idle 999 are dropped.
    time.sleep(0.05)
    limiter.consume(bucket_key="user:0", rpm_limit=60)
    dropped = limiter.prune_idle(max_idle_seconds=0.02)
    assert dropped == 999
    assert set(limiter._buckets) == {"user:0"}


def test_dropped_bucket_reappears_full_so_eviction_is_safe() -> None:
    limiter = TokenBucketLimiter()
    # Exhaust a 1-rpm/1-burst bucket, then evict it; next use starts full again.
    assert limiter.consume(bucket_key="k", rpm_limit=1, burst_capacity=1)[0] is True
    assert limiter.consume(bucket_key="k", rpm_limit=1, burst_capacity=1)[0] is False
    limiter.prune_idle(max_idle_seconds=0.0)
    assert "k" not in limiter._buckets
    assert limiter.consume(bucket_key="k", rpm_limit=1, burst_capacity=1)[0] is True


def test_terminal_reservations_pruned_pending_kept(tmp_path: Path) -> None:
    dao = SqliteDAO(Database(str(tmp_path / "prune.db")))
    gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="p")
    created = gov.create_key(VirtualKeyCreateRequest(name="k", max_tokens_budget=10**9))
    rec = gov.authenticate_key(created.api_key)

    # One settled reservation (terminal) and one live PENDING reservation.
    rid, rm, rt = gov.authorize_resolved_request(
        record=rec, resolved_model="gpt-4o-mini", user_id="u", input_tokens=5, max_output_tokens=5
    )
    gov.settle_usage(
        record=rec,
        user_id="u",
        model="gpt-4o-mini",
        provider_code="openai",
        prompt_tokens=5,
        completion_tokens=5,
        total_tokens=10,
        reserved_micro_usd=rm,
        reserved_tokens=rt,
        reservation_id=rid,
    )
    pending_id = dao.reserve_budget(created.id, 0, reserve_tokens=10)
    assert pending_id is not None

    def _count() -> int:
        with dao._db.lock:
            return dao._db.conn.execute("SELECT COUNT(*) AS c FROM usage_reservations").fetchone()[
                "c"
            ]

    assert _count() == 2
    # Retention in the future prunes nothing; older_than_seconds <= 0 prunes terminal rows only.
    assert dao.prune_terminal_reservations(older_than_seconds=3600) == 0
    assert dao.prune_terminal_reservations(older_than_seconds=0) == 1
    assert _count() == 1  # the PENDING row survives


def test_sweep_once_runs_all_housekeeping(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import llm_playground.main as m

    dao = SqliteDAO(Database(str(tmp_path / "sweep.db")))
    limiter = TokenBucketLimiter()
    limiter.consume(bucket_key="old", rpm_limit=60)
    monkeypatch.setattr(m, "get_dao", lambda: dao)
    monkeypatch.setattr(m, "get_rate_limiter", lambda: limiter)
    monkeypatch.setattr(m, "_BUCKET_MAX_IDLE_SECONDS", 0.0)
    time.sleep(0.01)
    _sweep_once()  # must not raise, and should drop the idle bucket
    assert len(limiter._buckets) == 0
