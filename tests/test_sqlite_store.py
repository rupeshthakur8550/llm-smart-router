from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from llm_playground.api.base import DiscoveredModel
from llm_playground.dao.base import ConnectionRecord, UsageLogRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database
from llm_playground.helpers.rate_limiter import TokenBucketLimiter
from llm_playground.schemas.keys import VirtualKeyCreateRequest
from llm_playground.services.governance_service import GovernanceService


def test_sqlite_persists_connections_models_and_cascades_delete(tmp_path: Path) -> None:
    db_file = str(tmp_path / "playground.db")
    db = Database(db_file)
    dao = SqliteDAO(db)
    now = datetime.now(UTC)

    conn = ConnectionRecord(
        id=uuid4(),
        provider_code="openai",
        connection_name="Persisted OpenAI",
        base_url="https://api.openai.com/v1",
        encrypted_api_key="encrypted-token",
        masked_api_key="sk-t****cdef",
        additional_config={"org": "test"},
        connection_status="connected",
        last_verified_at=now,
        created_at=now,
        updated_at=now,
    )
    dao.add_connection(conn)
    dao.upsert_models(
        conn,
        [
            DiscoveredModel(model_id="gpt-4o-mini", display_name="gpt-4o-mini", owned_by="openai"),
            DiscoveredModel(model_id="gpt-4o", display_name="gpt-4o", owned_by="openai"),
        ],
    )
    dao.update_model_access_status(conn.id, "gpt-4o-mini", "VERIFIED")
    db.close()

    # Re-open from disk to verify persistence across restarts
    reopened_db = Database(db_file)
    reopened_dao = SqliteDAO(reopened_db)
    loaded_conn = reopened_dao.get_connection(conn.id)
    assert loaded_conn is not None
    assert loaded_conn.connection_name == "Persisted OpenAI"
    assert loaded_conn.additional_config == {"org": "test"}

    loaded_models = reopened_dao.list_models(conn.id)
    assert len(loaded_models) == 2
    verified = reopened_dao.get_model(conn.id, "gpt-4o-mini")
    assert verified is not None
    assert verified.access_status == "VERIFIED"

    # Upserting same model_id updates instead of duplicating
    reopened_dao.upsert_models(
        loaded_conn,
        [DiscoveredModel(model_id="gpt-4o-mini", display_name="GPT-4o Mini", owned_by="openai")],
    )
    assert len(reopened_dao.list_models(conn.id)) == 2

    # Deleting connection cascades to llm_models
    assert reopened_dao.delete_connection(conn.id) is True
    assert reopened_dao.list_models(conn.id) == []
    reopened_db.close()


def test_sqlite_settlement_is_reservation_bound_and_idempotent(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "settlement.db"))
    try:
        dao = SqliteDAO(db)
        gov = GovernanceService(dao=dao, limiter=TokenBucketLimiter(), key_pepper="settle")
        first = gov.create_key(VirtualKeyCreateRequest(name="first", max_tokens_budget=1000))
        second = gov.create_key(VirtualKeyCreateRequest(name="second", max_tokens_budget=1000))
        first_key = gov.authenticate_key(first.api_key)
        second_key = gov.authenticate_key(second.api_key)
        reservation = dao.reserve_budget(
            first_key.id, 100, reserve_tokens=20, user_id="alice", request_id="settle-1"
        )
        assert reservation is not None

        def _log(key_id, user_id="alice"):  # type: ignore[no-untyped-def]
            return UsageLogRecord(
                id=uuid4(),
                request_id="http-request-id",
                virtual_key_id=key_id,
                user_id=user_id,
                model="gpt-4o-mini",
                provider_code="openai",
                prompt_tokens=4,
                completion_tokens=6,
                total_tokens=10,
                reserved_cost_micro_usd=100,
                actual_cost_micro_usd=50,
                status="success",
                created_at=datetime.now(UTC),
            )

        dao.settle_usage(_log(second_key.id), reservation_id=reservation)
        dao.release_reservation(second_key.id, 100, reserve_tokens=20, reservation_id=reservation)
        assert dao.list_usage_logs(first_key.id) == []
        assert dao.list_usage_logs(second_key.id) == []
        pending = dao.get_virtual_key(first_key.id)
        assert pending is not None and pending.reserved_tokens == 20

        dao.settle_usage(_log(first_key.id, "mallory"), reservation_id=reservation)
        dao.settle_usage(_log(first_key.id), reservation_id=reservation)
        settled = dao.get_virtual_key(first_key.id)
        assert settled is not None and settled.tokens_used == 10 and settled.reserved_tokens == 0
        assert len(dao.list_usage_logs(first_key.id)) == 1
        assert dao.list_usage_logs(first_key.id)[0].request_id == "settle-1"
        assert dao.list_usage_logs(first_key.id)[0].user_id == "alice"
    finally:
        db.close()
