"""Adapter for upstream providers exposing an OpenAI-compatible chat-completions API."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import ProviderConfig
from app.resilience.retry import is_retryable_status, parse_retry_after


@dataclass
class UpstreamFailure(Exception):
    provider: str
    retryable: bool
    status_code: int | None = None
    retry_after: float | None = None

    def __str__(self) -> str:
        return f"upstream failure for provider {self.provider}"


class OpenAICompatibleProvider:
    def __init__(
        self,
        providers: dict[str, ProviderConfig],
        client: httpx.AsyncClient,
        max_retry_after: float = 30.0,
        max_response_bytes: int = 10_485_760,
    ) -> None:
        self.providers = providers
        self.client = client
        self.max_retry_after = max_retry_after
        self.max_response_bytes = max_response_bytes

    async def chat_completion(
        self,
        provider_id: str,
        upstream_model: str,
        payload: dict[str, Any],
        timeout_seconds: float,
    ) -> dict[str, Any]:
        config = self.providers[provider_id]
        headers = dict(config.headers)
        if config.api_key:
            headers["Authorization"] = f"Bearer {config.api_key}"
        request_body = {**payload, "model": upstream_model}
        try:
            async with self.client.stream(
                "POST",
                f"{config.base_url}/chat/completions",
                json=request_body,
                headers=headers,
                timeout=timeout_seconds,
            ) as response:
                if response.status_code < 200 or response.status_code >= 300:
                    hint = parse_retry_after(
                        response.headers.get("Retry-After"), self.max_retry_after
                    )
                    raise UpstreamFailure(
                        provider_id,
                        retryable=is_retryable_status(response.status_code),
                        status_code=response.status_code,
                        retry_after=hint,
                    )
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > self.max_response_bytes:
                        raise UpstreamFailure(
                            provider_id, retryable=False, status_code=response.status_code
                        )
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
            raise UpstreamFailure(provider_id, retryable=True) from exc
        except UpstreamFailure:
            raise
        except httpx.HTTPError as exc:
            raise UpstreamFailure(provider_id, retryable=True) from exc
        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError) as exc:
            raise UpstreamFailure(
                provider_id, retryable=True, status_code=response.status_code
            ) from exc
        if not isinstance(data, dict) or "choices" not in data:
            raise UpstreamFailure(provider_id, retryable=True, status_code=response.status_code)
        return data
