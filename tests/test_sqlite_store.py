from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from llm_playground.api.base import DiscoveredModel
from llm_playground.dao.base import ConnectionRecord
from llm_playground.dao.sqlite_dao import SqliteDAO
from llm_playground.db.database import Database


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
