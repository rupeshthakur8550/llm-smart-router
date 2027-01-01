"""Provider SDK clients have bounded reuse and safe in-flight ownership."""

import asyncio
from uuid import uuid4

import pytest

from llm_playground.api.base import ProviderError
from llm_playground.api.client_registry import ProviderClientRegistry, provider_client_registry
from llm_playground.api.clients.openai_compatible import OpenAICompatibleAdapter
from llm_playground.api.registry import get_provider


class _FakeClient:
    def __init__(self) -> None:
        self.closed = 0

    async def close(self) -> None:
        self.closed += 1


def test_registry_close_failure_does_not_hold_active_capacity() -> None:
    class _BrokenClient(_FakeClient):
        async def close(self) -> None:
            self.closed += 1
            raise RuntimeError("close failed")

    async def _run() -> None:
        registry = ProviderClientRegistry(capacity=1)
        broken = _BrokenClient()
        replacement = _FakeClient()
        async with registry.lease(("old", 1), lambda: broken):
            pass
        async with registry.lease(("new", 1), lambda: replacement) as client:
            assert client is replacement
            assert registry.size() == 1
        assert broken.closed == 1
        await registry.aclose()
        assert registry.size() == 0

    asyncio.run(_run())


def test_registry_reuses_client_and_retires_only_after_in_flight_release() -> None:
    async def _run() -> None:
        registry = ProviderClientRegistry(capacity=2)
        built: list[_FakeClient] = []

        def factory() -> _FakeClient:
            client = _FakeClient()
            built.append(client)
            return client

        old_key = ("conn:one", 1)
        async with registry.lease(old_key, factory) as old:
            async with registry.lease(old_key, factory) as same:
                assert same is old
            registry.retire_scope("conn:one", minimum_version=2)
            with pytest.raises(ProviderError, match="obsolete"):
                async with registry.lease(old_key, factory):
                    pass
            assert old.closed == 0
            async with registry.lease(("conn:one", 2), factory) as current:
                assert current is not old
        assert old.closed == 1
        assert len(built) == 2
        await registry.aclose()
        assert built[1].closed == 1
        assert registry.size() == 0

    asyncio.run(_run())


def test_registry_capacity_rejects_when_all_clients_busy_then_evicts_idle() -> None:
    async def _run() -> None:
        registry = ProviderClientRegistry(capacity=1)
        first = _FakeClient()
        second = _FakeClient()
        async with registry.lease(("conn:one", 1), lambda: first):
            with pytest.raises(ProviderError, match="capacity"):
                async with registry.lease(("conn:two", 1), lambda: second):
                    pass
        async with registry.lease(("conn:two", 1), lambda: second):
            assert first.closed == 1
            assert second.closed == 0
        await registry.aclose()
        assert second.closed == 1

    asyncio.run(_run())


def test_openai_adapter_reuses_one_sdk_client_across_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = get_provider("openai")
    assert spec is not None
    adapter = OpenAICompatibleAdapter(
        spec=spec,
        api_key="test-key",
        base_url="https://api.example.com/v1",
        client_scope=f"test:{uuid4()}",
        connection_version=1,
    )
    built: list[_FakeClient] = []

    def factory() -> _FakeClient:
        client = _FakeClient()
        built.append(client)
        return client

    monkeypatch.setattr(adapter, "_new_client", factory)

    async def _run() -> None:
        async with adapter._client() as first:
            pass
        async with adapter._client() as second:
            assert first is second
        assert len(built) == 1
        await provider_client_registry.aclose()
        assert built[0].closed == 1

    asyncio.run(_run())


def test_concurrent_leases_share_one_client_without_early_close() -> None:
    async def _run() -> None:
        registry = ProviderClientRegistry(capacity=1)
        built: list[_FakeClient] = []

        def factory() -> _FakeClient:
            client = _FakeClient()
            built.append(client)
            return client

        async def worker() -> None:
            async with registry.lease(("conn:shared", 1), factory) as client:
                await asyncio.sleep(0.01)
                assert client.closed == 0

        await asyncio.gather(*(worker() for _ in range(12)))
        assert len(built) == 1
        await registry.aclose()
        assert built[0].closed == 1

    asyncio.run(_run())


def test_openai_adapter_reuses_live_tcp_socket_rotates_and_evicts_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify real HTTP/1.1 TCP socket reuse, credential rotation, idle eviction, and shutdown."""
    import json
    import socket

    import llm_playground.api.clients.openai_compatible as oai_mod

    try:
        with socket.create_server(("127.0.0.1", 0)) as probe_srv:
            probe_port = probe_srv.getsockname()[1]
            with socket.create_connection(("127.0.0.1", probe_port), timeout=0.5):
                pass
    except OSError as exc:
        pytest.skip(f"Loopback TCP blocked in sandbox: {exc}")

    spec = get_provider("openai")
    assert spec is not None

    registry = ProviderClientRegistry(capacity=4, idle_seconds=0.05)
    monkeypatch.setattr(oai_mod, "provider_client_registry", registry)

    tcp_accepted = 0
    tcp_closed = 0
    http_requests = 0

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal tcp_accepted, tcp_closed, http_requests
        tcp_accepted += 1
        try:
            while True:
                raw_headers = await reader.readuntil(b"\r\n\r\n")
                header_lines = raw_headers.decode("latin1").split("\r\n")
                content_len = 0
                for line in header_lines[1:]:
                    if line.lower().startswith("content-length:"):
                        content_len = int(line.split(":", 1)[1].strip())
                if content_len:
                    await reader.readexactly(content_len)
                http_requests += 1
                body = json.dumps(
                    {
                        "id": f"cmpl-{http_requests}",
                        "object": "chat.completion",
                        "created": 0,
                        "model": "gpt-4o-mini",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "ok"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
                    }
                ).encode("utf-8")
                resp = (
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Connection: keep-alive\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                    + body
                )
                writer.write(resp)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        finally:
            tcp_closed += 1
            writer.close()

    async def _run() -> None:
        server = await asyncio.start_server(_handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        base_url = f"http://127.0.0.1:{port}/v1"
        scope = f"tcp-test:{uuid4()}"

        try:
            adapter_v1 = OpenAICompatibleAdapter(
                spec=spec,
                api_key="sk-v1",
                base_url=base_url,
                client_scope=scope,
                connection_version=1,
            )
            for _ in range(15):
                res = await adapter_v1.chat_completion(
                    model="gpt-4o-mini",
                    messages=[{"role": "user", "content": "hi"}],
                )
                assert res.content == "ok"
            assert http_requests == 15
            assert tcp_accepted == 1

            # Credential / connection version rotation opens a new socket and closes v1.
            registry.retire_scope(scope, minimum_version=2)
            adapter_v2 = OpenAICompatibleAdapter(
                spec=spec,
                api_key="sk-v2",
                base_url=base_url,
                client_scope=scope,
                connection_version=2,
            )
            for _ in range(5):
                await adapter_v2.chat_completion(
                    model="gpt-4o-mini",
                    messages=[{"role": "user", "content": "hi"}],
                )
            assert http_requests == 20
            assert tcp_accepted == 2

            # Idle eviction closes the idle v2 socket; next request opens a 3rd TCP socket.
            await asyncio.sleep(0.08)
            await adapter_v2.chat_completion(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": "hi"}],
            )
            assert http_requests == 21
            assert tcp_accepted == 3

            await registry.aclose()
            await asyncio.sleep(0.02)
            assert registry.size() == 0
            assert tcp_closed == 3
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(_run())
