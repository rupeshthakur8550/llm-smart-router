import time
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException

from llm_playground.api.base import BaseLLMProvider, ProviderError
from llm_playground.api.client_registry import provider_client_registry
from llm_playground.api.factory import create_provider_adapter
from llm_playground.api.registry import ProviderSpec, get_provider
from llm_playground.config import Settings
from llm_playground.dao.base import (
    CapabilityVerificationRecord,
    ConnectionDAO,
    ConnectionRecord,
    ModelRecord,
)
from llm_playground.helpers.security import (
    CredentialCipher,
    SecurityError,
    assert_public_egress,
    encrypt_config_secrets,
    mask_api_key,
    redact_config_secrets,
    validate_base_url,
)
from llm_playground.schemas.connections import (
    ConnectionCreateRequest,
    ConnectionOut,
    ConnectionUpdateRequest,
    ConnectionValidateRequest,
    ConnectionValidateResponse,
)
from llm_playground.schemas.models import (
    ModelOut,
    ModelsSummaryResponse,
    ModelSyncResponse,
    ModelTestResponse,
    ProviderSummaryItem,
)


def _to_connection_out(record: ConnectionRecord) -> ConnectionOut:
    return ConnectionOut(
        id=record.id,
        provider_code=record.provider_code,
        connection_name=record.connection_name,
        base_url=record.base_url,
        masked_api_key=record.masked_api_key,
        additional_config=redact_config_secrets(record.additional_config),
        connection_status=record.connection_status,
        last_verified_at=record.last_verified_at,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _to_model_out(record: ModelRecord) -> ModelOut:
    return ModelOut(
        id=record.id,
        connection_id=record.connection_id,
        provider_code=record.provider_code,
        model_id=record.model_id,
        display_name=record.display_name,
        model_type=record.model_type,
        context_window=record.context_window,
        capabilities=record.capabilities,
        access_status=record.access_status,  # type: ignore[arg-type]
        is_enabled=record.is_enabled,
        metadata=record.metadata,
        last_synced_at=record.last_synced_at,
    )


class ConnectionService:
    """Business logic for provider connection validation, CRUD, sync, and model verification."""

    def __init__(
        self,
        *,
        dao: ConnectionDAO,
        cipher: CredentialCipher,
        settings: Settings,
    ) -> None:
        self._store = dao
        self._cipher = cipher
        self._settings = settings

    def _require_provider(self, provider_code: str) -> ProviderSpec:
        spec = get_provider(provider_code)
        if spec is None or not spec.is_active:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown or inactive provider '{provider_code}'.",
            )
        return spec

    def _resolve_and_validate_url(self, spec: ProviderSpec, base_url: str | None) -> str | None:
        candidate = base_url or spec.default_base_url
        if not candidate:
            return None
        try:
            return validate_base_url(
                candidate,
                allow_private=self._settings.allow_private_base_urls,
            )
        except SecurityError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def _build_adapter(
        self,
        *,
        spec: ProviderSpec,
        api_key: str | None,
        base_url: str | None,
        client_scope: str = "ephemeral",
        connection_version: int = 0,
    ) -> BaseLLMProvider:
        try:
            return create_provider_adapter(
                spec=spec,
                api_key=api_key,
                base_url=base_url,
                timeout=self._settings.request_timeout_seconds,
                allow_private_base_urls=self._settings.allow_private_base_urls,
                client_scope=client_scope,
                connection_version=connection_version,
            )
        except ProviderError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

    def get_adapter_for_record(self, record: ConnectionRecord) -> BaseLLMProvider:
        spec = self._require_provider(record.provider_code)
        try:
            assert_public_egress(
                record.base_url, allow_private=self._settings.allow_private_base_urls
            )
        except SecurityError as exc:
            raise HTTPException(
                status_code=502, detail="Provider endpoint is not permitted."
            ) from exc
        plaintext_key = (
            self._cipher.decrypt(record.encrypted_api_key) if record.encrypted_api_key else None
        )
        return self._build_adapter(
            spec=spec,
            api_key=plaintext_key,
            base_url=record.base_url,
            client_scope=f"conn:{record.id}",
            connection_version=record.connection_version,
        )

    async def validate_credentials(
        self,
        payload: ConnectionValidateRequest,
    ) -> ConnectionValidateResponse:
        spec = self._require_provider(payload.provider_code)
        resolved_url = self._resolve_and_validate_url(spec, payload.base_url)
        adapter = self._build_adapter(spec=spec, api_key=payload.api_key, base_url=resolved_url)
        valid, message = await adapter.validate_connection()
        return ConnectionValidateResponse(
            valid=valid,
            provider_code=spec.provider_code,
            resolved_base_url=resolved_url,
            message=message,
        )

    async def create_connection(
        self, payload: ConnectionCreateRequest, *, tenant_id: str = "default"
    ) -> ConnectionOut:
        spec = self._require_provider(payload.provider_code)
        resolved_url = self._resolve_and_validate_url(spec, payload.base_url)

        now = datetime.now(UTC)
        encrypted_key = self._cipher.encrypt(payload.api_key) if payload.api_key else ""
        record = ConnectionRecord(
            id=uuid4(),
            tenant_id=tenant_id,
            provider_code=spec.provider_code,
            connection_name=payload.connection_name,
            base_url=resolved_url,
            encrypted_api_key=encrypted_key,
            masked_api_key=mask_api_key(payload.api_key),
            additional_config=encrypt_config_secrets(payload.additional_config, self._cipher),
            connection_status="unverified",
            last_verified_at=None,
            created_at=now,
            updated_at=now,
        )
        self._store.add_connection(record)

        if payload.auto_discover:
            try:
                await self.sync_models(record.id, tenant_id=tenant_id)
                record = self._require_connection(record.id)
            except HTTPException:
                record.connection_status = "error"
                record.updated_at = datetime.now(UTC)
                self._store.update_connection(record)

        return _to_connection_out(record)

    def list_connections(self, *, tenant_id: str | None = None) -> list[ConnectionOut]:
        return [_to_connection_out(c) for c in self._store.list_connections(tenant_id=tenant_id)]

    def get_connection(self, connection_id: UUID, *, tenant_id: str | None = None) -> ConnectionOut:
        record = self._require_connection(connection_id, tenant_id=tenant_id)
        return _to_connection_out(record)

    def update_connection(
        self,
        connection_id: UUID,
        payload: ConnectionUpdateRequest,
        *,
        tenant_id: str | None = None,
    ) -> ConnectionOut:
        record = self._require_connection(connection_id, tenant_id=tenant_id)
        spec = self._require_provider(record.provider_code)

        credentials_changed = False
        if payload.connection_name is not None:
            record.connection_name = payload.connection_name
        if payload.base_url is not None:
            record.base_url = self._resolve_and_validate_url(spec, payload.base_url)
            credentials_changed = True
        if payload.api_key is not None:
            record.encrypted_api_key = self._cipher.encrypt(payload.api_key)
            record.masked_api_key = mask_api_key(payload.api_key)
            credentials_changed = True
        if credentials_changed:
            record.connection_status = "unverified"
            record.connection_version += 1
            record.last_verified_at = None
        if payload.additional_config is not None:
            record.additional_config = encrypt_config_secrets(
                payload.additional_config, self._cipher
            )
            credentials_changed = True
            record.connection_status = "unverified"
            record.connection_version += 1
            record.last_verified_at = None

        record.updated_at = datetime.now(UTC)
        if not self._store.update_connection(record, tenant_id=tenant_id):
            raise HTTPException(status_code=404, detail="Connection not found.")
        if credentials_changed:
            self._store.invalidate_connection_models(connection_id, tenant_id=tenant_id)
            provider_client_registry.retire_scope(
                f"conn:{connection_id}", minimum_version=record.connection_version
            )
        return _to_connection_out(record)

    def delete_connection(self, connection_id: UUID, *, tenant_id: str | None = None) -> None:
        self._require_connection(connection_id, tenant_id=tenant_id)
        if not self._store.delete_connection(connection_id, tenant_id=tenant_id):
            raise HTTPException(status_code=404, detail="Connection not found.")
        provider_client_registry.retire_scope(f"conn:{connection_id}", minimum_version=2**31)

    async def sync_models(
        self, connection_id: UUID, *, tenant_id: str | None = None
    ) -> ModelSyncResponse:
        record = self._require_connection(connection_id, tenant_id=tenant_id)
        adapter = self.get_adapter_for_record(record)
        try:
            discovered = await adapter.list_models()
        except ProviderError as exc:
            record.connection_status = "error"
            record.updated_at = datetime.now(UTC)
            if not self._store.update_connection(record, tenant_id=tenant_id):
                raise HTTPException(status_code=404, detail="Connection not found.") from exc
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc

        now = datetime.now(UTC)
        record.connection_status = "connected"
        record.last_verified_at = now
        record.updated_at = now
        if not self._store.update_connection(record, tenant_id=tenant_id):
            raise HTTPException(status_code=404, detail="Connection not found.")

        synced = self._store.upsert_models(record, discovered)
        return ModelSyncResponse(
            connection_id=record.id,
            total_models=len(synced),
            models=[_to_model_out(m) for m in synced],
        )

    def list_connection_models(
        self, connection_id: UUID, *, tenant_id: str | None = None
    ) -> list[ModelOut]:
        self._require_connection(connection_id, tenant_id=tenant_id)
        return [_to_model_out(m) for m in self._store.list_models(connection_id)]

    async def test_model_access(
        self,
        connection_id: UUID,
        model_id: str,
        *,
        tenant_id: str | None = None,
    ) -> ModelTestResponse:
        record = self._require_connection(connection_id, tenant_id=tenant_id)
        model_rec = self._store.get_model(connection_id, model_id)
        if model_rec is None:
            raise HTTPException(status_code=404, detail="Model not found on connection.")
        adapter = self.get_adapter_for_record(record)
        probe_conn_version = record.connection_version
        started = time.perf_counter()
        status, detail = await adapter.verify_model(model_id)
        latency_ms = int((time.perf_counter() - started) * 1000)

        # Guard against stale probe races: if credentials/config changed mid-probe, do not persist
        latest_conn = self._require_connection(connection_id, tenant_id=tenant_id)
        if latest_conn.connection_version != probe_conn_version:
            raise HTTPException(
                status_code=409,
                detail="Connection configuration changed during verification probe; please retry.",
            )

        if not self._store.update_model_access_status(
            connection_id,
            model_id,
            status,
            latency_ms=latency_ms,
            tenant_id=tenant_id,
        ):
            raise HTTPException(status_code=404, detail="Model not found on connection.")

        now = datetime.now(UTC)
        ttl = max(0, self._settings.model_verification_ttl_seconds)
        cap_name = "embeddings" if model_rec.model_type == "embedding" else "chat"
        cap_status = (
            "VERIFIED"
            if status == "VERIFIED"
            else ("UNSUPPORTED" if status == "ACCESS_DENIED" else "FAILED")
        )
        self._store.upsert_capability_verification(
            CapabilityVerificationRecord(
                id=uuid4(),
                connection_id=connection_id,
                connection_version=record.connection_version,
                model_id=model_id,
                capability=cap_name,
                status=cap_status,
                verified_at=now,
                expires_at=(now + timedelta(seconds=ttl)) if ttl > 0 else None,
                probe_version="v1",
                latency_ms=latency_ms,
                failure_code=None if status == "VERIFIED" else status,
            )
        )

        return ModelTestResponse(
            connection_id=connection_id,
            model_id=model_id,
            access_status=status,  # type: ignore[arg-type]
            detail=detail,
        )

    def list_all_models(self, *, tenant_id: str | None = None) -> list[ModelOut]:
        return [_to_model_out(m) for m in self._store.list_models(tenant_id=tenant_id)]

    def get_models_summary(self, *, tenant_id: str | None = None) -> ModelsSummaryResponse:
        connections = self._store.list_connections(tenant_id=tenant_id)
        all_models = self._store.list_models(tenant_id=tenant_id)

        total_discovered = len(all_models)
        total_verified = sum(1 for m in all_models if m.access_status == "VERIFIED")
        total_unverified = total_discovered - total_verified
        active_connections = sum(1 for c in connections if c.connection_status == "connected")

        provider_items: list[ProviderSummaryItem] = []
        for conn in connections:
            conn_models = [m for m in all_models if m.connection_id == conn.id]
            provider_items.append(
                ProviderSummaryItem(
                    provider=conn.provider_code,
                    connection_status=conn.connection_status,
                    discovered_models=len(conn_models),
                    verified_models=sum(1 for m in conn_models if m.access_status == "VERIFIED"),
                )
            )

        return ModelsSummaryResponse(
            total_connections=len(connections),
            active_connections=active_connections,
            total_discovered_models=total_discovered,
            total_verified_models=total_verified,
            total_unverified_models=total_unverified,
            providers=provider_items,
        )

    def _require_connection(
        self, connection_id: UUID, *, tenant_id: str | None = None
    ) -> ConnectionRecord:
        record = self._store.get_connection(connection_id, tenant_id=tenant_id)
        if record is None:
            raise HTTPException(status_code=404, detail="Connection not found.")
        return record
