"""Small structured logging helpers that intentionally omit request/response bodies."""

import json
import logging
from typing import Any

logger = logging.getLogger("failproof_ai")


def log_request_summary(
    *,
    request_id: str,
    model: str | None,
    attempts: list[dict[str, Any]],
    outcome: str,
    status_code: int,
    duration_ms: float,
) -> None:
    """Log only operational metadata; never pass prompt or provider response content."""
    logger.info(
        json.dumps(
            {
                "event": "proxy_request",
                "request_id": request_id,
                "model": model,
                "attempts": attempts,
                "outcome": outcome,
                "status_code": status_code,
                "duration_ms": round(duration_ms, 2),
            },
            separators=(",", ":"),
            sort_keys=True,
        )
    )
