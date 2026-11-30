from __future__ import annotations

import json
import os

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import ProviderConfig, Settings
from app.main import create_app
from app.providers.openai_compatible import OpenAICompatibleProvider, UpstreamFailure
from app.resilience.circuit_breaker import CircuitBreaker, CircuitState
from app.resilience.retry import is_retryable_status, parse_retry_after, retry_delay


def settings(**overrides) -> Settings:
    values = {
        "app_env": "test",
        "providers_json": json.dumps(
            {
                "primary": {
                    "base_url": "http://localhost:9001/v1",
                    "api_key_env": "TEST_PRIMARY_KEY",
                },
                "backup": {
                    "base_url": "http://localhost:9002/v1",
                    "api_key_env": "TEST_BACKUP_KEY",
                },
            }
        ),
        "model_routes_json": json.dumps(
            {
                "reliable": [
                    {"provider": "primary", "model": "first-model"},
                    {"provider": "backup", "model": "backup-model"},
                ]
            }
        ),
        "default_model": "reliable",
        "max_retries_per_provider": 1,
        "max_fallbacks": 1,
        "backoff_base_seconds": 0,
        "backoff_max_seconds": 0,
        "request_timeout_seconds": 2,
        "upstream_timeout_seconds": 1,
    }
    values.update(overrides)
    return Settings(**values)


def completion(model: str) -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1,
        "model": model,
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
        ],
    }


def test_retry_classification_and_delay() -> None:
    assert is_retryable_status(429)
    assert is_retryable_status(503)
    assert not is_retryable_status(400)
    assert retry_delay(2, 1, 5, random_value=0.5) == 2
    assert retry_delay(0, 1, 5, "4", random_value=0) == 4
    assert parse_retry_after("not-a-date", 4) is None


@pytest.mark.asyncio
async def test_oversized_upstream_response_is_rejected() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [], "extra": "x" * 100})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        {"test": ProviderConfig(base_url="http://localhost:9000/v1")},
        client,
        max_response_bytes=32,
    )
    with pytest.raises(UpstreamFailure) as failure:
        await provider.chat_completion("test", "model", {"messages": []}, 1)
    assert failure.value.retryable is False
    await client.aclose()


def test_production_requires_auth_and_route() -> None:
    with pytest.raises(ValueError, match="API_AUTH_TOKEN"):
        Settings(app_env="production")
    with pytest.raises(ValueError, match="(?i)at least one model route"):
        Settings(app_env="production", api_auth_token="secret").validate_routing()


@pytest.mark.asyncio
async def test_circuit_breaker_opens_and_recovers() -> None:
    now = [10.0]
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=5, clock=lambda: now[0])
    assert await breaker.allow("p")
    await breaker.record_failure("p")
    await breaker.record_failure("p")
    assert await breaker.state("p") == CircuitState.OPEN
    assert not await breaker.allow("p")
    now[0] += 6
    assert await breaker.allow("p")
    await breaker.record_success("p")
    assert await breaker.state("p") == CircuitState.CLOSED


def test_auth_and_health() -> None:
    os.environ["TEST_PRIMARY_KEY"] = "not-a-real-key"
    os.environ["TEST_BACKUP_KEY"] = "not-a-real-key"
    app = create_app(settings(api_auth_token="proxy-secret"))
    with TestClient(app) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").json()["status"] == "ready"
        assert client.get("/v1/models").status_code == 401
        headers = {"Authorization": "Bearer proxy-secret"}
        assert client.get("/v1/models", headers=headers).json()["data"][0]["id"] == "reliable"
    os.environ.pop("TEST_PRIMARY_KEY", None)
    os.environ.pop("TEST_BACKUP_KEY", None)


def test_unsupported_streaming_and_oversized_request() -> None:
    os.environ["TEST_PRIMARY_KEY"] = "not-a-real-key"
    os.environ["TEST_BACKUP_KEY"] = "not-a-real-key"
    app = create_app(settings(api_auth_token="proxy-secret", max_request_bytes=1024))
    with TestClient(app) as client:
        headers = {"Authorization": "Bearer proxy-secret"}
        streaming = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "reliable",
                "stream": True,
                "messages": [{"role": "user", "content": "hello"}],
            },
        )
        oversized = client.post(
            "/v1/chat/completions",
            headers={**headers, "Content-Length": "2048"},
            content=b"{}",
        )
    assert streaming.status_code == 400
    assert streaming.json()["error"]["code"] == "unsupported_feature"
    assert oversized.status_code == 413
    assert oversized.json()["error"]["code"] == "request_too_large"
    os.environ.pop("TEST_PRIMARY_KEY", None)
    os.environ.pop("TEST_BACKUP_KEY", None)


def test_fallback_after_retry_and_secret_redaction() -> None:
    os.environ["TEST_PRIMARY_KEY"] = "provider-secret-one"
    os.environ["TEST_BACKUP_KEY"] = "provider-secret-two"
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if "9001" in str(request.url):
            return httpx.Response(
                503, json={"error": "private upstream body", "authorization": "secret"}
            )
        return httpx.Response(200, json=completion("backup-model"))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = create_app(settings(), http_client=client)
    headers = {"Authorization": "Bearer proxy-secret"}
    with TestClient(app) as test_client:
        response = test_client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"messages": [{"role": "user", "content": "hello"}]},
        )
    assert response.status_code == 200
    assert response.json()["model"] == "reliable"
    assert response.headers["X-Proxy-Provider"] == "backup"
    assert len(calls) == 3  # primary retry + ordered fallback
    assert "provider-secret" not in response.text
    os.environ.pop("TEST_PRIMARY_KEY", None)
    os.environ.pop("TEST_BACKUP_KEY", None)
    # TestClient's lifespan leaves externally supplied clients owned by the test.
    import asyncio

    asyncio.run(client.aclose())


def test_all_providers_failed_is_sanitized() -> None:
    os.environ["TEST_PRIMARY_KEY"] = "provider-secret"
    os.environ["TEST_BACKUP_KEY"] = "provider-secret"

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "upstream-private-payload"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = create_app(settings(max_retries_per_provider=0), http_client=client)
    with TestClient(app) as test_client:
        response = test_client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer proxy-secret"},
            json={"model": "reliable", "messages": [{"role": "user", "content": "do not log"}]},
        )
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "all_providers_failed"
    assert response.headers["X-Request-ID"]
    assert "upstream-private-payload" not in response.text
    assert "provider-secret" not in response.text
    os.environ.pop("TEST_PRIMARY_KEY", None)
    os.environ.pop("TEST_BACKUP_KEY", None)
    import asyncio

    asyncio.run(client.aclose())
