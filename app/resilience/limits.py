"""Global and provider-scoped concurrency limits."""

from __future__ import annotations

import asyncio

from app.errors import ProxyOverloadedError


class ConcurrencyLimits:
    def __init__(
        self, global_limit: int, per_provider_limit: int, admission_timeout: float = 0.1
    ) -> None:
        self.global_sem = asyncio.Semaphore(global_limit)
        self.per_provider_limit = per_provider_limit
        self.provider_sems: dict[str, asyncio.Semaphore] = {}
        self.admission_timeout = admission_timeout
        self._lock = asyncio.Lock()

    async def _provider_sem(self, provider: str) -> asyncio.Semaphore:
        async with self._lock:
            if provider not in self.provider_sems:
                self.provider_sems[provider] = asyncio.Semaphore(self.per_provider_limit)
            return self.provider_sems[provider]

    async def acquire(self, provider: str) -> tuple[asyncio.Semaphore, asyncio.Semaphore]:
        provider_sem = await self._provider_sem(provider)
        try:
            await asyncio.wait_for(self.global_sem.acquire(), timeout=self.admission_timeout)
            try:
                await asyncio.wait_for(provider_sem.acquire(), timeout=self.admission_timeout)
            except TimeoutError:
                self.global_sem.release()
                raise
        except TimeoutError as exc:
            raise ProxyOverloadedError() from exc
        return self.global_sem, provider_sem

    @staticmethod
    def release(semaphores: tuple[asyncio.Semaphore, asyncio.Semaphore]) -> None:
        global_sem, provider_sem = semaphores
        provider_sem.release()
        global_sem.release()
