"""FastAPI application factory and shared resource lifecycle."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.routes import register_exception_handlers, router
from app.config import Settings, get_settings
from app.errors import ProxyOverloadedError, UnknownModelError
from app.middleware import ProxyMiddleware
from app.providers.openai_compatible import OpenAICompatibleProvider
from app.resilience.circuit_breaker import CircuitBreaker
from app.resilience.limits import ConcurrencyLimits
from app.routing import ModelRouter
from app.service import CompletionService


def create_app(
    settings: Settings | None = None, http_client: httpx.AsyncClient | None = None
) -> FastAPI:
    config = settings or get_settings()
    config.validate_routing()
    logging.basicConfig(level=config.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        client = http_client or httpx.AsyncClient()
        app.state.http_client = client
        app.state.settings = config
        providers = config.providers()
        routes = config.routes()
        app.state.router = ModelRouter(routes, providers, config.default_model)
        app.state.breaker = CircuitBreaker(
            config.circuit_failure_threshold,
            config.circuit_cooldown_seconds,
            config.circuit_half_open_max_calls,
        )
        app.state.limits = ConcurrencyLimits(
            config.max_concurrent_requests, config.max_concurrent_per_provider
        )
        adapter = OpenAICompatibleProvider(
            providers,
            client,
            config.backoff_max_seconds,
            config.max_response_bytes,
        )
        app.state.service = CompletionService(
            config, app.state.router, adapter, app.state.breaker, app.state.limits
        )
        app.state.owns_http_client = http_client is None
        try:
            yield
        finally:
            if app.state.owns_http_client:
                await client.aclose()

    app = FastAPI(title="Failproof AI", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        ProxyMiddleware, api_token=config.api_auth_token, max_request_bytes=config.max_request_bytes
    )
    app.include_router(router)
    register_exception_handlers(app)

    @app.exception_handler(UnknownModelError)
    async def unknown_model_handler(request: Request, exc: UnknownModelError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "message": exc.public_message,
                    "type": exc.error_type,
                    "code": exc.code,
                    "request_id": getattr(request.state, "request_id", None),
                }
            },
        )

    @app.exception_handler(ProxyOverloadedError)
    async def overloaded_handler(request: Request, exc: ProxyOverloadedError) -> JSONResponse:
        response = JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "message": exc.public_message,
                    "type": exc.error_type,
                    "code": exc.code,
                    "request_id": getattr(request.state, "request_id", None),
                }
            },
        )
        response.headers["Retry-After"] = "1"
        return response

    return app


app = create_app()
