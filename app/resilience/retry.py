"""Retry predicates and bounded delay calculations."""

from __future__ import annotations

import random
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

RETRYABLE_STATUS_CODES = {408, 409, 425, 429}


def is_retryable_status(status_code: int) -> bool:
    return status_code in RETRYABLE_STATUS_CODES or status_code >= 500


def parse_retry_after(
    value: str | None, maximum: float, now: datetime | None = None
) -> float | None:
    if not value:
        return None
    try:
        return min(max(float(value), 0.0), maximum)
    except ValueError:
        try:
            target = parsedate_to_datetime(value)
            if target.tzinfo is None:
                target = target.replace(tzinfo=UTC)
            current = now or datetime.now(UTC)
            return min(max((target - current).total_seconds(), 0.0), maximum)
        except (TypeError, ValueError, OverflowError):
            return None


def retry_delay(
    retry_index: int,
    base_seconds: float,
    max_seconds: float,
    retry_after: str | None = None,
    random_value: float | None = None,
) -> float:
    """Return full-jitter exponential delay, honoring a bounded upstream hint."""
    hinted = parse_retry_after(retry_after, max_seconds)
    if hinted is not None:
        return hinted
    ceiling = min(base_seconds * (2**retry_index), max_seconds)
    sample = random.random() if random_value is None else min(max(random_value, 0.0), 1.0)
    return ceiling * sample
