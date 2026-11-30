"""HTTP endpoints for health diagnostics and OpenAI-compatible completions."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.errors import ProxyError, UnsupportedFeatureError
from app.schemas import ChatCompletionRequest

router = APIRouter()


@router.get("/")
async def root() -> dict[str, str]:
    return {"service": "Failproof AI", "status": "ok", "docs": "/docs"}


@router.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "alive"}


@router.get("/health/ready")
async def ready(request: Request) -> JSONResponse:
    models = request.app.state.router.public_models()
    status = "ready" if models else "not_ready"
    return JSONResponse(
        status_code=200 if models else 503, content={"status": status, "models": models}
    )


@router.get("/health/providers")
async def provider_health(request: Request) -> dict[str, object]:
    providers = request.app.state.settings.providers()
    snapshot = await request.app.state.breaker.snapshot(list(providers))
    return {
        "providers": {
            name: {"configured": config.configured, "circuit": snapshot[name]}
            for name, config in providers.items()
        }
    }


@router.get("/v1/models")
async def models(request: Request) -> dict[str, object]:
    return {
        "object": "list",
        "data": [
            {"id": alias, "object": "model", "owned_by": "failproof-ai"}
            for alias in request.app.state.router.public_models()
        ],
    }


@router.post("/v1/chat/completions")
async def chat_completions(body: ChatCompletionRequest, request: Request) -> JSONResponse:
    if body.stream:
        error = UnsupportedFeatureError()
        return JSONResponse(
            status_code=error.status_code,
            content={
                "error": {
                    "message": error.public_message,
                    "type": error.error_type,
                    "code": error.code,
                    "request_id": request.state.request_id,
                }
            },
        )
    request_id = request.state.request_id
    result, metadata = await request.app.state.service.complete(body, request_id)
    response = JSONResponse(content=result)
    response.headers["X-Proxy-Attempts"] = str(metadata["attempt_count"])
    if metadata.get("provider"):
        response.headers["X-Proxy-Provider"] = str(metadata["provider"])
    return response


@router.get("/openapi.json", include_in_schema=False)
async def openapi_json(request: Request):
    return request.app.openapi()


def register_exception_handlers(app) -> None:
    @app.exception_handler(RequestValidationError)
    async def handle_request_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={
                "error": {
                    "message": "The request is invalid or contains unsupported fields.",
                    "type": "invalid_request_error",
                    "code": "invalid_request",
                    "request_id": getattr(request.state, "request_id", None),
                }
            },
        )

    @app.exception_handler(ProxyError)
    async def handle_proxy_error(request: Request, exc: ProxyError) -> JSONResponse:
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

    @app.exception_handler(ValueError)
    async def handle_value_error(request: Request, exc: ValueError) -> JSONResponse:
        message = "The request is invalid."
        code = "invalid_request"
        status = 400
        if str(exc) == "Request body is too large":
            message, code, status = "Request body is too large.", "request_too_large", 413
        return JSONResponse(
            status_code=status,
            content={
                "error": {
                    "message": message,
                    "type": "invalid_request_error",
                    "code": code,
                    "request_id": getattr(request.state, "request_id", None),
                }
            },
        )
