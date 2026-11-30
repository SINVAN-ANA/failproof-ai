# Failproof AI

Failproof AI is a self-hostable FastAPI proxy that makes production LLM calls more resilient through bounded retries, ordered provider fallback, and circuit breaking. The initial release provides an OpenAI-compatible, non-streaming chat-completions API for explicitly configured upstreams.

## Project design

The product requirements and acceptance criteria are in [the project specification](docs/PROJECT_SPEC.md). Module boundaries, request flow, security model, repository layout, and implementation phases are documented in [the architecture plan](docs/ARCHITECTURE.md). These documents were created before application code and define the initial implementation scope.

## Status

Planning baseline complete; backend implementation is the next phase.
