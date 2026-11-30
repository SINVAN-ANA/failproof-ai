# Failproof AI

Failproof AI is a self-hostable FastAPI proxy that makes production LLM calls more resilient through bounded retries, ordered provider fallback, per-provider circuit breakers, and concurrency limits. The initial release provides an OpenAI-compatible, non-streaming chat-completions API for explicitly configured OpenAI-compatible upstreams.

## Project design

The product requirements, API contract, threat/privacy constraints, and acceptance criteria are in [the project specification](docs/PROJECT_SPEC.md). Module boundaries, request flow, resilience state, and implementation decisions are in [the architecture plan](docs/ARCHITECTURE.md). Those documents were committed before application code was written.

## Run locally

Use Python 3.11 or later. Create a virtual environment and install the project:

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

The service can start with empty provider routes so its liveness endpoint and API documentation remain available; readiness reports `not_ready` until at least one configured route has usable credentials. Edit `.env` to configure providers and model aliases. Do not commit `.env` or real API keys.

Example configuration (replace with actual provider account keys in your private environment):

```dotenv
PROVIDERS_JSON={"openai":{"base_url":"https://api.openai.com/v1","api_key_env":"OPENAI_API_KEY"},"groq":{"base_url":"https://api.groq.com/openai/v1","api_key_env":"GROQ_API_KEY"}}
MODEL_ROUTES_JSON={"reliable-chat":[{"provider":"openai","model":"gpt-4o-mini"},{"provider":"groq","model":"llama-3.3-70b-versatile"}]}
DEFAULT_MODEL=reliable-chat
```

Then set `OPENAI_API_KEY` and `GROQ_API_KEY` in the process environment. Route order is fallback order. Missing credentials make that configured target unavailable. In production, set `APP_ENV=production` and a strong `API_AUTH_TOKEN`; production startup rejects an empty inbound token or missing model routes.

## API

- `GET /health/live` — process liveness.
- `GET /health/ready` — routing readiness and usable aliases.
- `GET /health/providers` — configured status and circuit states (no keys).
- `GET /v1/models` — public model aliases.
- `POST /v1/chat/completions` — supported OpenAI-compatible chat completions.
- `GET /docs` — interactive OpenAPI docs.

Example call:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H 'Authorization: Bearer local-development-token' \
  -H 'Content-Type: application/json' \
  -d '{"model":"reliable-chat","messages":[{"role":"user","content":"Hello"}]}'
```

Set `API_AUTH_TOKEN=local-development-token` for the example above. The service returns `X-Request-ID`, `X-Proxy-Attempts`, and `X-Proxy-Provider` metadata. Error bodies use a stable OpenAI-style envelope and never return raw upstream bodies.

## Reliability behavior

The proxy retries network errors, timeouts, HTTP 408/409/425/429, and 5xx responses up to the configured per-provider limit using bounded exponential full jitter. It then follows the alias's ordered route, up to `MAX_FALLBACKS`. A process-local circuit breaker skips an unhealthy provider during its cooldown and admits a bounded half-open probe afterward. Overall deadlines, upstream timeouts, request/response byte caps, and global/per-provider concurrency limits bound resource use. Normal 4xx upstream responses are not retried. Streaming is not supported and is rejected explicitly.

## Tests and checks

```bash
pytest
ruff check .
```

Tests use mocked HTTP transport; no live provider calls or credentials are required.

## Deployment

The included `Dockerfile` runs as a non-root user and honors `PORT` (default 8000). Pass provider credentials and proxy authentication through the deployment platform's secret manager. Terminate TLS at a trusted ingress. Do not expose the service publicly without inbound authentication or an authenticated gateway. The circuit breaker and concurrency limits are process-local; multi-replica deployments do not share breaker state.

## Scope and limitations

This is a reliable LLM proxy, not an automatic general-purpose code repair system. Retries can cause duplicate upstream work or charges if an upstream completed generation but its response was lost. The initial release handles non-streaming text chat only and only targets explicitly configured OpenAI-compatible APIs; it does not persist prompts/completions or guarantee exactly-once processing.
