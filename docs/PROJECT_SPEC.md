# Failproof AI — Project Specification

**Status:** Initial baseline (implementation follows this specification)  
**Product:** Failproof AI  
**Version:** 0.1.0

## 1. Product summary

Failproof AI is a self-hostable AI proxy and reliability layer for production services that call large language models (LLMs). A client sends an OpenAI-compatible chat-completions request to Failproof AI; the service routes it to a configured provider, retries eligible transient failures, and falls back through an ordered set of alternatives. It returns a normalized response and exposes operational health information without leaking prompts or provider secrets.

The initial release focuses on the reliable request path and its failure-handling logic. It does not claim to detect or repair arbitrary application pipeline errors; it provides resilient LLM access that production pipelines can use.

## 2. Goals

1. Provide a small, documented FastAPI service that accepts OpenAI-compatible chat-completions requests.
2. Support multiple configurable OpenAI-compatible providers and deterministic ordered fallback.
3. Retry temporary failures with bounded exponential backoff and jitter; never retry ordinary client errors by default.
4. Bound request duration, response size, concurrent calls, retries, and fallback attempts.
5. Return a stable, provider-independent error envelope when all upstream choices fail.
6. Expose liveness/readiness and provider diagnostics suitable for operations.
7. Keep provider credentials server-side, redact sensitive information from logs, and make unauthenticated use an explicit local-development mode.
8. Make policy decisions observable through sanitized response headers and structured logs.

## 3. Non-goals for the initial release

- Automatic code changes or arbitrary repair of customer pipeline logic.
- Provider-specific fine-tuning, embeddings, image/audio generation, tool execution, or streaming responses.
- Durable request queues, background replay, or exactly-once delivery.
- Persistent analytics, user accounts, tenant billing, or a hosted control plane.
- Guaranteeing that a retried generation is semantically identical or free of duplicate provider-side work.
- Automatic discovery of credentials or providers.

## 4. Users and primary workflow

A platform engineer configures one or more providers and model aliases through environment variables, starts the API, and points an OpenAI-compatible client at `/v1`. The engineer sends a chat-completions request including a model alias; the proxy follows the alias's ordered provider route, applies retry and timeout policy, and returns the first valid upstream response. When all routes fail, the engineer receives a stable error response and a correlation ID for log lookup.

## 5. Functional requirements

### 5.1 HTTP API

- `GET /health/live`: process liveness; succeeds while the process can serve HTTP.
- `GET /health/ready`: readiness; reports configured routing capability and returns unavailable when no provider route is usable.
- `GET /health/providers`: sanitized configured-provider status; never returns keys or secret values.
- `GET /v1/models`: list configured public model aliases.
- `POST /v1/chat/completions`: validate an OpenAI-style chat-completions payload and return an OpenAI-style response.
- `GET /`: concise service identity and API-doc links.
- FastAPI-generated OpenAPI docs are available at `/docs` unless disabled by deployment configuration.

The initial proxy supports non-streaming `POST /v1/chat/completions` only. `stream=true` must fail clearly with HTTP 400 and an `unsupported_feature` error rather than silently returning an incomplete stream.

### 5.2 Configuration and routing

- Providers are declared explicitly in environment configuration; secrets are read only at process startup and are never returned by diagnostics.
- Each provider has a stable identifier, base URL, API key, and optional default headers.
- A model alias maps to one or more ordered `(provider, upstream model)` targets.
- Provider and model names are validated; base URLs must use HTTPS except for localhost/private development targets explicitly permitted by configuration.
- A default route may be selected when the request omits a model; otherwise missing/unknown aliases are client errors and do not trigger fallback.
- Configuration errors fail startup with actionable, secret-free messages.

### 5.3 Retry and fallback

- Apply an overall request deadline and a per-upstream-attempt timeout.
- Retry connection errors, timeouts, HTTP 408, 409, 425, 429, and 5xx responses, subject to configured retry and deadline budgets.
- Do not retry other 4xx responses; do not retry invalid requests, unknown model aliases, or local validation errors.
- Use bounded exponential backoff with full jitter and honor a valid upstream `Retry-After` value, capped by the overall deadline and configured maximum delay.
- After a target exhausts its retry budget, move to the next target in the model's ordered route.
- Never retry a non-idempotent streaming request in the initial release; streaming is unsupported.
- Stop immediately when the overall deadline is exhausted.
- If a candidate returns a malformed or non-JSON response, treat it as an upstream failure and continue to the next candidate.
- Each incoming request receives a correlation ID; include it in the response and sanitized logs.

### 5.4 Circuit breaker and bulkheads

- Maintain an in-process circuit breaker per provider: closed, open, and half-open states.
- Count retryable transport/upstream failures; open after a configurable consecutive-failure threshold, then permit a limited probe after a cooldown.
- A provider-specific failure must not prevent attempts to a different healthy provider.
- Provide global concurrency bounds and a per-provider concurrency bound to prevent resource exhaustion.
- The initial circuit breaker is process-local and resets on restart; distributed coordination is out of scope.

### 5.5 Error contract

All proxy-generated errors use an OpenAI-compatible envelope:

```json
{
  "error": {
    "message": "All configured upstreams failed.",
    "type": "upstream_error",
    "code": "all_providers_failed",
    "request_id": "<correlation-id>"
  }
}
```

- Client errors use a 4xx status and an actionable code.
- Exhausted upstream routing returns HTTP 502 by default; a deadline exhaustion returns HTTP 504.
- Never include API keys, authorization headers, full upstream bodies, or user prompts in error messages.
- Forward only safe response metadata (for example, a sanitized retry hint when meaningful); do not expose upstream credentials or internal URLs.

### 5.6 Observability

- Emit one structured request summary with correlation ID, selected alias, attempts per provider, final outcome, status, and duration.
- Do not log prompts, completions, authorization headers, API keys, or full upstream response bodies.
- Return `X-Request-ID`, `X-Proxy-Attempts`, and `X-Proxy-Provider` response headers where applicable. These headers must not disclose secrets.
- Provider health diagnostics expose breaker state and configured/eligible status, not credentials.
- Metrics backend/exporter integration is deferred; metric-friendly internal counters should remain possible.

## 6. API request/response compatibility

`POST /v1/chat/completions` accepts the standard subset: `model` (alias), `messages` (non-empty list of `{role, content}`), `temperature`, `top_p`, `max_tokens` or `max_completion_tokens`, `stop`, `presence_penalty`, `frequency_penalty`, and `n=1`. Unsupported or malformed fields must be rejected explicitly rather than silently dropped. Initial content supports text and the common string form; multimodal content is out of scope.

Successful responses preserve the OpenAI chat-completions shape from the upstream provider where possible. The proxy adds no synthetic completion content. The public model alias remains the requested model identifier in the returned object when normalization is needed.

## 7. Security and privacy

- Bind to a configurable host and port; container deployments should bind to `0.0.0.0` and honor `PORT`.
- Optional inbound bearer-token authentication is configurable. Production guidance requires it or a trusted authenticated gateway; no token configured is intended only for local development and must be visibly reported in readiness/startup diagnostics.
- Provider credentials are environment secrets and are never included in API responses, model listings, exception strings, or logs.
- Do not forward the caller's authorization header to upstream providers. Construct upstream authentication only from configured provider credentials.
- Restrict provider URLs to approved configuration; do not accept arbitrary client-supplied upstream URLs, avoiding SSRF.
- Set request size limits and finite timeouts; validate input before contacting providers.
- CORS is disabled by default. TLS termination is expected at the deployment gateway.

## 8. Configuration reference

The implementation should provide a documented `.env.example` without real credentials. At minimum:

- `APP_ENV`, `HOST`, `PORT`, `LOG_LEVEL`
- `API_AUTH_TOKEN` (optional locally; recommended/required by production deployment policy)
- `PROVIDERS_JSON` (provider ID, base URL, API key environment-variable reference, optional headers)
- `MODEL_ROUTES_JSON` (public alias and ordered provider/upstream-model targets)
- `DEFAULT_MODEL`
- `REQUEST_TIMEOUT_SECONDS`, `UPSTREAM_TIMEOUT_SECONDS`
- `MAX_RETRIES_PER_PROVIDER`, `MAX_FALLBACKS`, `BACKOFF_BASE_SECONDS`, `BACKOFF_MAX_SECONDS`
- `CIRCUIT_FAILURE_THRESHOLD`, `CIRCUIT_COOLDOWN_SECONDS`, `CIRCUIT_HALF_OPEN_MAX_CALLS`
- `MAX_CONCURRENT_REQUESTS`, `MAX_CONCURRENT_PER_PROVIDER`, `MAX_REQUEST_BYTES`, `MAX_RESPONSE_BYTES`

All settings must be typed, validated, and documented with safe defaults. Production startup must reject unsafe or contradictory settings.

## 9. Quality requirements

- Python 3.11+ with type annotations and formatting/linting conventions.
- FastAPI, Pydantic settings/models, and HTTPX async transport.
- Unit tests for configuration, validation, retry classification/backoff, circuit breaker state transitions, routing/fallback, auth, and error redaction.
- Integration-style API tests with mocked upstream HTTP responses; tests must not call live providers or require secrets.
- Deterministic tests using injected clock/sleep/randomness where timing behavior is asserted.
- CI-ready test/lint/type-check commands and a Docker image suitable for production.
- Graceful shutdown of HTTP clients and bounded resource usage.

## 10. Acceptance criteria

1. A clean checkout can install dependencies and start the FastAPI service using documented commands.
2. Health endpoints are available without contacting a model provider; readiness accurately reports whether any configured route is usable.
3. Model aliases route only to configured provider/model targets.
4. Eligible transient failures retry within configured limits; non-retryable client errors do not retry.
5. Exhausted retries trigger ordered fallback, and success from an alternate target returns a valid chat-completions response.
6. When all targets fail, callers get a stable sanitized error response with a request ID and appropriate gateway status.
7. Circuit breakers suppress calls to open providers while allowing healthy alternatives, and permit a half-open probe after cooldown.
8. Authentication is enforced whenever an inbound token is configured; missing/invalid credentials are rejected before upstream work.
9. Logs, health endpoints, error responses, and headers do not disclose provider secrets or prompt/completion contents.
10. Tests cover failure paths without external provider access; project documentation explains configuration, operation, limitations, and deployment.

## 11. Risks and design decisions requiring later review

- LLM generation retries may create duplicate upstream work or charges if a provider completes a request but its response is lost. The proxy can bound retries but cannot guarantee exactly-once generation.
- Provider-specific limits and response quirks differ; initial compatibility is limited to OpenAI-compatible chat-completions endpoints.
- A process-local circuit breaker and concurrency control do not coordinate across replicas.
- Provider credentials must be managed by the deployment platform and rotated operationally.
- Inbound authentication is optional for convenient local development; production deployments must enforce it at the application or trusted gateway boundary.
