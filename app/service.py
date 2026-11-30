"""Reliability orchestration for routed LLM completion requests."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from app.config import Settings
from app.errors import (
    AllProvidersFailedError,
    NoProviderAvailableError,
    ProxyError,
    UpstreamTimeoutError,
)
from app.observability import log_request_summary
from app.providers.openai_compatible import OpenAICompatibleProvider, UpstreamFailure
from app.resilience.circuit_breaker import CircuitBreaker
from app.resilience.limits import ConcurrencyLimits
from app.resilience.retry import retry_delay
from app.routing import ModelRouter
from app.schemas import ChatCompletionRequest


class CompletionService:
    def __init__(
        self,
        settings: Settings,
        router: ModelRouter,
        provider: OpenAICompatibleProvider,
        breaker: CircuitBreaker,
        limits: ConcurrencyLimits,
        sleep=asyncio.sleep,
    ) -> None:
        self.settings = settings
        self.router = router
        self.provider = provider
        self.breaker = breaker
        self.limits = limits
        self.sleep = sleep

    async def complete(
        self, request: ChatCompletionRequest, request_id: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        started = time.monotonic()
        alias, configured_targets = self.router.resolve(request.model)
        targets = configured_targets[: self.settings.max_fallbacks + 1]
        deadline = started + self.settings.request_timeout_seconds
        attempts: list[dict[str, Any]] = []
        errors: list[UpstreamFailure] = []
        success_provider: str | None = None

        try:
            for target in targets:
                if time.monotonic() >= deadline:
                    break
                if not await self.breaker.allow(target.provider):
                    attempts.append(
                        {"provider": target.provider, "attempts": 0, "result": "circuit_open"}
                    )
                    continue
                try:
                    semaphores = await self.limits.acquire(target.provider)
                except Exception:
                    raise
                target_attempts = 0
                try:
                    for retry_index in range(self.settings.max_retries_per_provider + 1):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        target_attempts += 1
                        try:
                            result = await self.provider.chat_completion(
                                target.provider,
                                target.model,
                                request.to_upstream_payload(target.model),
                                min(self.settings.upstream_timeout_seconds, remaining),
                            )
                            result["model"] = alias
                            await self.breaker.record_success(target.provider)
                            success_provider = target.provider
                            attempts.append(
                                {
                                    "provider": target.provider,
                                    "attempts": target_attempts,
                                    "result": "success",
                                }
                            )
                            log_request_summary(
                                request_id=request_id,
                                model=alias,
                                attempts=attempts,
                                outcome="success",
                                status_code=200,
                                duration_ms=(time.monotonic() - started) * 1000,
                            )
                            return result, {
                                "provider": success_provider,
                                "attempt_count": sum(a["attempts"] for a in attempts),
                                "attempts": attempts,
                            }
                        except UpstreamFailure as failure:
                            errors.append(failure)
                            if not failure.retryable:
                                break
                            if retry_index >= self.settings.max_retries_per_provider:
                                break
                            delay = retry_delay(
                                retry_index,
                                self.settings.backoff_base_seconds,
                                min(
                                    self.settings.backoff_max_seconds,
                                    max(deadline - time.monotonic(), 0),
                                ),
                                str(failure.retry_after)
                                if failure.retry_after is not None
                                else None,
                            )
                            if delay > 0:
                                await self.sleep(min(delay, max(deadline - time.monotonic(), 0)))
                    attempts.append(
                        {
                            "provider": target.provider,
                            "attempts": target_attempts,
                            "result": "failed",
                        }
                    )
                    if target_attempts:
                        await self.breaker.record_failure(target.provider)
                finally:
                    self.limits.release(semaphores)
        except Exception:
            log_request_summary(
                request_id=request_id,
                model=alias,
                attempts=attempts,
                outcome="error",
                status_code=503,
                duration_ms=(time.monotonic() - started) * 1000,
            )
            raise

        elapsed_ms = (time.monotonic() - started) * 1000
        if time.monotonic() >= deadline:
            error: ProxyError = UpstreamTimeoutError()
        elif not attempts and not errors:
            error = NoProviderAvailableError()
        else:
            error = AllProvidersFailedError()
        log_request_summary(
            request_id=request_id,
            model=alias,
            attempts=attempts,
            outcome="failed",
            status_code=error.status_code,
            duration_ms=elapsed_ms,
        )
        raise error
