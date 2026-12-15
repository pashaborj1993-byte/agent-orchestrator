# Agent Orchestrator

A multi-agent system where a **supervisor agent** breaks a task into parts and hands them to
**worker agents**. Workers use tools, remember past work, and **escalate to a human** when
they are unsure. Tasks run on a queue, so traffic spikes slow things down instead of
crashing anything.

> Status: milestone 1 of 6 (project skeleton). See the [roadmap](#roadmap).

## Architecture (target)

```mermaid
flowchart LR
    UI[React UI] -->|REST + SSE| API[FastAPI]
    API -->|enqueue| Q[(Redis)]
    Q --> W1[Celery worker]
    Q --> W2[Celery worker]
    W1 & W2 --> G[LangGraph supervisor]
    G --> R[Researcher] & C[Coder] & Wr[Writer]
    G -->|low confidence| H[Human approval]
    G --> PG[(PostgreSQL<br/>task history)]
    G --> CH[(ChromaDB<br/>semantic memory)]
    G --> LLM{{OpenAI → Anthropic → Ollama}}
```

## Quick start

```bash
cp .env.example .env          # API keys are optional
docker compose up --build     # API on http://localhost:8080
curl localhost:8080/health/ready
```

No API keys? Run a local model instead:
`docker compose --profile local-llm up --build`.

| Endpoint | Purpose |
|---|---|
| `GET /health/live` | Process is up (never touches dependencies) |
| `GET /health/ready` | Postgres, Redis and ChromaDB all answer; `503` otherwise |
| `GET /docs` | OpenAPI docs |

## Development

```bash
cd backend
uv sync
make -C .. test lint
```

## Roadmap

- [x] **M1** Skeleton: FastAPI, Docker Compose, health checks, CI
- [ ] **M2** LangGraph supervisor and workers, model fallback chain
- [ ] **M3** Tools and memory (PostgreSQL + ChromaDB)
- [ ] **M4** Celery queue, retries, human-in-the-loop escalation
- [ ] **M5** React UI with optimistic updates and rollback
- [ ] **M6** Load tests with measured thresholds

## License

MIT
