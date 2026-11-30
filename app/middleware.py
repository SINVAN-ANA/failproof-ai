"""ASGI middleware for request IDs, bearer auth, and bounded request bodies."""

from __future__ import annotations

import hmac
import uuid
from typing import Any

from starlette.responses import JSONResponse


class ProxyMiddleware:
    """Pure ASGI middleware buffers only bounded request bodies and replays them downstream."""

    def __init__(self, app, api_token: str, max_request_bytes: int) -> None:
        self.app = app
        self.api_token = api_token
        self.max_request_bytes = max_request_bytes

    async def __call__(self, scope: dict[str, Any], receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        request_id = headers.get(b"x-request-id", b"").decode("latin-1")
        if not request_id or len(request_id) > 128 or any(ord(char) < 32 for char in request_id):
            request_id = str(uuid.uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        path = scope.get("path", "")

        if path.startswith("/v1/") and self.api_token:
            supplied = headers.get(b"authorization", b"").decode("latin-1")
            if not hmac.compare_digest(supplied, f"Bearer {self.api_token}"):
                response = JSONResponse(
                    status_code=401,
                    content={
                        "error": {
                            "message": "A valid bearer token is required.",
                            "type": "authentication_error",
                            "code": "invalid_api_key",
                            "request_id": request_id,
                        }
                    },
                    headers={"WWW-Authenticate": "Bearer", "X-Request-ID": request_id},
                )
                await response(scope, receive, send)
                return

        length = headers.get(b"content-length", b"")
        if length.isdigit() and int(length) > self.max_request_bytes:
            await self._too_large(scope, receive, send, request_id)
            return

        saved_messages: list[dict[str, Any]] = []
        total = 0
        if scope.get("method") in {"POST", "PUT", "PATCH"}:
            while True:
                message = await receive()
                saved_messages.append(message)
                if message["type"] == "http.request":
                    total += len(message.get("body", b""))
                    if total > self.max_request_bytes:
                        await self._too_large(scope, receive, send, request_id)
                        return
                    if not message.get("more_body", False):
                        break
                else:
                    break

        async def replay_receive():
            if saved_messages:
                return saved_messages.pop(0)
            return await receive()

        async def add_request_id(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                response_headers = list(message.get("headers", []))
                if not any(key.lower() == b"x-request-id" for key, _ in response_headers):
                    response_headers.append((b"x-request-id", request_id.encode("latin-1")))
                message["headers"] = response_headers
            await send(message)

        await self.app(scope, replay_receive, add_request_id)

    @staticmethod
    async def _too_large(scope, receive, send, request_id: str) -> None:
        response = JSONResponse(
            status_code=413,
            content={
                "error": {
                    "message": "Request body is too large.",
                    "type": "invalid_request_error",
                    "code": "request_too_large",
                    "request_id": request_id,
                }
            },
            headers={"X-Request-ID": request_id},
        )
        await response(scope, receive, send)
