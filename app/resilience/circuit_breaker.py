"""Process-local circuit breaker for upstream provider isolation."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class _Circuit:
    state: CircuitState = CircuitState.CLOSED
    failures: int = 0
    opened_at: float = 0.0
    probes: int = 0


class CircuitBreaker:
    def __init__(
        self,
        failure_threshold: int = 3,
        cooldown_seconds: float = 30.0,
        half_open_max_calls: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self.half_open_max_calls = half_open_max_calls
        self.clock = clock
        self._circuits: dict[str, _Circuit] = {}
        self._lock = asyncio.Lock()

    async def allow(self, provider: str) -> bool:
        async with self._lock:
            circuit = self._circuits.setdefault(provider, _Circuit())
            if circuit.state == CircuitState.CLOSED:
                return True
            if circuit.state == CircuitState.OPEN:
                if self.clock() - circuit.opened_at < self.cooldown_seconds:
                    return False
                circuit.state = CircuitState.HALF_OPEN
                circuit.probes = 0
            if circuit.probes >= self.half_open_max_calls:
                return False
            circuit.probes += 1
            return True

    async def record_success(self, provider: str) -> None:
        async with self._lock:
            self._circuits[provider] = _Circuit()

    async def record_failure(self, provider: str) -> None:
        async with self._lock:
            circuit = self._circuits.setdefault(provider, _Circuit())
            if circuit.state == CircuitState.HALF_OPEN:
                circuit.state = CircuitState.OPEN
                circuit.opened_at = self.clock()
                circuit.probes = 0
                return
            circuit.failures += 1
            if circuit.failures >= self.failure_threshold:
                circuit.state = CircuitState.OPEN
                circuit.opened_at = self.clock()

    async def state(self, provider: str) -> CircuitState:
        async with self._lock:
            circuit = self._circuits.setdefault(provider, _Circuit())
            if (
                circuit.state == CircuitState.OPEN
                and self.clock() - circuit.opened_at >= self.cooldown_seconds
            ):
                return CircuitState.HALF_OPEN
            return circuit.state

    async def snapshot(self, providers: list[str]) -> dict[str, str]:
        return {provider: (await self.state(provider)).value for provider in providers}
