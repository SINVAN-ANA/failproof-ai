# Failproof AI — Architecture and Implementation Plan

**Status:** Baseline architecture, written before implementation  
**Version:** 0.1.0  
**Related specification:** [PROJECT_SPEC.md](PROJECT_SPEC.md)

## 1. Architecture overview

Failproof AI is a stateless-at-the-API-boundary asynchronous HTTP service. FastAPI owns HTTP routing and validation. A routing service maps public model aliases to ordered upstream targets. A resilience layer applies bounded deadlines, retries, circuit-breaker decisions, and concurrency limits. A provider adapter performs authenticated HTTP calls and normalizes failures. The service does not persist prompts or completions.

```text
OpenAI-compatible client
       |
       | POST /v1/chat/completions + optional proxy bearer token
       v
FastAPI middleware / request ID / input limits / auth
       |
       v
Request validation -> alias router -> ordered targets
                               |
                               v
                    Resilience orchestrator
                    | deadline / bulkhead
                    | circuit breaker
                    | retry + jitter
                    | provider fallback
                    v
             Provider adapter (HTTPX async)
              /          |          \
      Provider A    Provider B    Provider N
              \          |          /
               normalized success/error
                               |
               OpenAI-compatible response
```

The first implementation supports non-streaming, text-based chat completions over OpenAI-compatible upstream endpoints. Provider-specific adapters can be introduced later behind the same interface without changing the public API.

## 2. Runtime component boundaries

| Component | Proposed module | Responsibility |
| --- | --- | --- |
| Application factory and lifecycle | `app/main.py` | Construct settings and shared services, register lifespan cleanup, middleware, routers, and exception handlers. |
| Typed configuration | `app/config.py` | Parse and validate environment variables, provider definitions, model routes, timeouts, security, and resilience limits. |
| API schemas | `app/schemas.py` | Validate supported chat request fields and define response/error shapes. |
| HTTP endpoints | `app/api/routes.py` | Health, model list, and chat-completions route; translate service results to HTTP. |
| Authentication and request context | `app/middleware.py` | Optional inbound bearer auth, request IDs, bounded body size, safe response headers. |
| Domain errors | `app/errors.py` | Typed local, client, timeout, authentication, and upstream error categories with safe public representations. |
| Alias routing | `app/routing.py` | Resolve public model aliases into immutable, ordered provider targets. |
| Provider interface and HTTP implementation | `app/providers/base.py`, `app/providers/openai_compatible.py` | Build upstream requests, add configured provider auth, enforce timeouts, decode responses, and classify upstream results. |
| Retry policy | `app/resilience/retry.py` | Determine retryability and compute capped exponential delays with jitter / `Retry-After`. |
| Circuit breaker | `app/resilience/circuit_breaker.py` | Track provider state and decide whether calls are permitted. |
| Concurrency limits | `app/resilience/limits.py` | Apply global and per-provider async semaphores. |
| Orchestration | `app/service.py` | Execute each target's retry budget, coordinate deadline and breaker, and fall back in route order. |
| Sanitized observability | `app/observability.py` | Structured request summaries and safe operational status; no prompt/provider body logging. |
| Automated tests | `tests/` | Unit and API-level tests with mocked transport and deterministic time/sleep/random sources. |

## 3. Request flow and state transitions

1. Middleware assigns or validates a bounded request ID, rejects oversized bodies, and applies inbound authentication before business routing.
2. Pydantic validates the request shape and supported feature subset. Streaming and unsupported sampling choices are rejected as client errors.
3. The routing service resolves the requested public alias (or configured default alias). An unknown alias fails locally and must never cause upstream traffic.
4. The orchestrator establishes an overall deadline and iterates the ordered target list, subject to the maximum fallback count.
5. Before each target, the circuit breaker is consulted. An open circuit skips that target; a half-open circuit admits only its configured probe capacity.
6. A per-provider semaphore and global semaphore bound active work. Each attempt receives a finite HTTP timeout no greater than remaining overall time.
7. Retryable failures update breaker state and are retried with capped exponential full jitter and a valid, bounded `Retry-After` when provided. Non-retryable provider 4xx responses stop retries for that target; policy then determines whether the route can safely try another configured target.
8. Once a target's retry budget is exhausted, the orchestrator records a sanitized failure and tries the next configured target. A valid success closes/resets breaker failure state and ends routing.
9. If all targets are unavailable or exhausted, the service selects the appropriate gateway error (502 for upstream exhaustion, 504 for deadline exhaustion), returns a stable error envelope, and includes the request ID.
10. A `finally` path releases semaphores and records a content-free request summary regardless of success or failure.

The circuit breaker starts `closed`. Retryable failure increments its consecutive-failure count; reaching the threshold transitions it to `open` until cooldown expiry. After expiry, a bounded half-open probe is permitted. Probe success returns to `closed` and clears the failure count; probe failure returns to `open` and restarts cooldown. Local validation/auth errors must not affect provider breaker state.

## 4. Configuration and data model

Provider definitions contain an identifier, normalized base URL, API-key environment-variable name (resolved into memory at startup), and optional static headers. Routes contain a public alias and one or more ordered targets with a provider identifier and upstream model name. The runtime should store immutable provider and route records to prevent request-time configuration mutation.

Example `.env.example` shape (illustrative; exact JSON contract is defined by implementation):

```dotenv
APP_ENV=development
HOST=0.0.0.0
PORT=8000
API_AUTH_TOKEN=
PROVIDERS_JSON={"openai":{"base_url":"https://api.openai.com/v1","api_key_env":"OPENAI_API_KEY"},"groq":{"base_url":"https://api.groq.com/openai/v1","api_key_env":"GROQ_API_KEY"}}
MODEL_ROUTES_JSON={"reliable-chat":[{"provider":"openai","model":"gpt-4o-mini"},{"provider":"groq","model":"llama-3.3-70b-versatile"}]}
DEFAULT_MODEL=reliable-chat
REQUEST_TIMEOUT_SECONDS=60
UPSTREAM_TIMEOUT_SECONDS=30
MAX_RETRIES_PER_PROVIDER=2
MAX_FALLBACKS=2
```

Credentials must not be embedded in the provider JSON. A provider is usable only if its referenced key is present (unless the adapter explicitly supports keyless operation). Startup validation should report the missing environment-variable name, never a secret value. Readiness should account for routes whose targets actually have usable provider credentials.

## 5. Public API and error mapping

The public API presents an OpenAI-compatible subset. Alias names are public stable identifiers; upstream provider/model names remain configuration details. Successful responses preserve upstream choices, usage, finish reason, and ID when available; the returned `model` is normalized to the requested alias.

| Failure category | Public status | Public code | Retry policy |
| --- | ---: | --- | --- |
| Invalid request or unsupported feature | 400 | `invalid_request` / `unsupported_feature` | Never |
| Missing/invalid configured inbound token | 401 | `authentication_error` | Never |
| Unknown alias | 404 | `unknown_model` | Never |
| Local overload | 503 | `proxy_overloaded` | Never at proxy boundary |
| Upstream retryable status/transport failure | 502 after fallback exhaustion | `all_providers_failed` | Retry then fallback |
| Upstream deadline exhausted | 504 | `upstream_timeout` | Bounded by remaining deadline |
| No configured usable route | 503 readiness / gateway response | `no_provider_available` | No request attempt |

An upstream non-retryable client response should not be exposed verbatim. Translate it into a safe upstream error category and continue to the next explicitly configured target if policy permits; do not attempt random providers outside the alias route.

## 6. Reliability controls and limits

- Set finite connection, read, write, and pool timeouts for HTTPX; set an overall service deadline independent of individual attempt timeouts.
- Use a reusable `httpx.AsyncClient` per application lifecycle rather than creating a client for every request.
- Bound total concurrent requests and per-provider active requests. Return 503 with a retry hint when admission cannot occur within the short admission budget.
- Bound retries, fallbacks, request size, streamed upstream response size, and `Retry-After`; no unbounded loops or sleeps.
- Use process-local breaker state and make that scope explicit in docs/health output.
- Inject clock, sleep, and random functions into resilience policy for deterministic tests.
- Close async clients cleanly during FastAPI lifespan shutdown.

## 7. Security and privacy architecture

- Inbound proxy auth is checked before alias routing. If configured, accept only a bearer token and compare using constant-time comparison.
- Upstream credentials are taken only from server-side environment variables; inbound caller headers are not copied upstream.
- Configuration is the only way to define upstream hosts; clients cannot submit URLs or provider IDs directly.
- Logs contain request ID, model alias, provider identifier, attempt number, status class, and latency only. No body content, arbitrary response body, or secret-bearing headers.
- Public error descriptions are static or sanitized and do not contain raw exception text or upstream URLs.
- `/health/providers` returns provider ID, configuration presence, and breaker state; never key material or arbitrary header values.
- Set a configurable request-body limit and reject oversized payloads before Pydantic processing where possible.
- Default CORS policy is absent; deployment should use TLS and network access controls at the edge.

## 8. Proposed repository layout

```text
failproof-ai/
├── app/
│   ├── __init__.py
│   ├── main.py
│   ├── config.py
│   ├── schemas.py
│   ├── errors.py
│   ├── middleware.py
│   ├── observability.py
│   ├── routing.py
│   ├── service.py
│   ├── api/routes.py
│   ├── providers/base.py
│   ├── providers/openai_compatible.py
│   └── resilience/{retry,circuit_breaker,limits}.py
├── tests/
├── docs/PROJECT_SPEC.md
├── docs/ARCHITECTURE.md
├── .env.example
├── .gitignore
├── Dockerfile
├── pyproject.toml
└── README.md
```

## 9. Implementation phases

### Phase 1 — Project foundation

Replace stale frontend-oriented ignore rules with Python/environment/build rules. Add packaging and pinned or bounded dependencies, `.env.example`, service entry point, and documentation. Add settings parsing that fails safely on malformed provider/route JSON and invalid limits.

### Phase 2 — Public API and provider transport

Add request/response schemas, health and model endpoints, authentication/request-ID middleware, a reusable HTTPX client, and one OpenAI-compatible provider adapter. Use mocks for all tests.

### Phase 3 — Reliability orchestration

Implement retry classification, bounded exponential backoff/jitter, `Retry-After`, overall deadlines, per-provider and global semaphores, ordered fallback, and circuit breaker state. Ensure local errors do not count as provider failures.

### Phase 4 — Operational hardening

Complete sanitized error mapping and structured logs, add secure defaults/documentation, create a non-root container image, and exercise the complete mocked failure matrix. Confirm secrets and prompt content do not appear in observable output.

### Phase 5 — Delivery

Run formatting/linting/type checks where configured and the full test suite. Validate a clean startup with no providers, configured startup with mock credentials (without contacting them), and health/API responses through a local test client. Review the diff, commit to the repository's main branch, and push if the authenticated GitHub remote permits it.

## 10. Key tradeoffs and future extension points

The implementation favors a minimal asynchronous monolith over a queue or distributed proxy cluster because it lowers deployment burden and keeps the first reliability layer understandable. In-memory breaker state is sufficient for a single instance but loses state on restart and differs across replicas. Model aliases decouple clients from provider naming. OpenAI-compatible HTTP transport minimizes SDK coupling; new provider-specific adapters can be added behind the provider interface for incompatible APIs. Streaming, metrics export, persistence, distributed breaker coordination, tenant policy, and provider-aware token budgeting should be considered only after the non-streaming reliability contract is proven.
