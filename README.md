# Agent Orchestrator

A multi-agent system where a **supervisor agent** breaks a task into parts and hands them to
**worker agents**. Workers use tools, remember past work, and **escalate to a human** when
they are unsure. Tasks run on a queue, so traffic spikes slow things down instead of
crashing anything.

> Status: milestone 3 of 6 (tools and memory). See the [roadmap](#roadmap).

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
| `POST /tasks/run` | Run a task through the agents and wait for the answer |
| `GET /tasks/{id}` | One task with its plan, each worker's tool calls and the answer |
| `GET /tasks?limit=&before=` | Newest first, keyset pagination |
| `GET /docs` | OpenAPI docs |

Try it with no keys and no model download (offline mock model):

```bash
LLM_PROVIDERS=mock docker compose up --build
curl -s localhost:8080/tasks/run -H 'content-type: application/json' \
  -d '{"task": "Research Redis vs Postgres queues and write Python code for one"}'
```

## How the agents work

```mermaid
flowchart LR
    S([task]) --> M[Recall similar past tasks] --> P[Supervisor: plan]
    P -->|Send| R[researcher]
    P -->|Send| C[coder]
    P -->|Send| W[writer]
    R & C & W --> Y[Supervisor: synthesize]
    Y --> E([answer])
```

0. **Recall.** Similar past tasks are fetched from ChromaDB and shown to the supervisor.
1. **Plan.** The supervisor splits the task into 1 to 5 subtasks, each for one worker
   (researcher, coder or writer). The model must answer in a validated schema, so a bad
   plan fails loudly instead of silently.
2. **Fan out.** LangGraph's `Send` runs every subtask **in parallel**. Each worker also
   reports a confidence score, which milestone 4 uses to escalate to a human.
3. **Synthesize.** Results are put back in plan order (whatever order they finished in) and
   combined into one answer. The task, plan, every tool call and the answer are stored in
   PostgreSQL, and the task and answer are added to ChromaDB for future recall.

### Tools

Each worker runs a short loop: call one tool, read the result, repeat, then answer. It has
a budget of 4 tool calls, and tool errors come back as text so the agent can recover.

| Worker | Tools |
|---|---|
| researcher | `web_search` (Wikipedia API, no key), `memory_search` |
| coder | `run_python`, `calculator` |
| writer | `memory_search` |

- `calculator` walks the Python AST and allows only numbers and math operators: no `eval`.
- `run_python` runs code in a separate process with CPU, memory, file size and process
  limits, a 5 s timeout, an empty temp directory and **no environment variables** (so no API
  keys). That limits damage but is not a full sandbox: run workers in a locked-down
  container, or set `ENABLE_CODE_EXEC=false`.

### Memory

| Store | Holds | Why |
|---|---|---|
| PostgreSQL | tasks, status, plan, results, tool calls, answer | Source of truth, queryable |
| ChromaDB | task + answer embeddings | "Have we done something like this before?" |

Embeddings use OpenAI when a key is set. Otherwise they use an offline hashing embedder, so
the demo needs no downloads (set `EMBEDDINGS=ollama` for a local semantic model). Memory is
best effort: if ChromaDB is down, tasks still run, just without recall.

Every task row has a `version` that goes up on each write. Updates can require the version
the client last saw, so two writers can't silently overwrite each other. The UI's optimistic
updates (milestone 5) are built on this.

### Model fallback

Every model call goes through `FallbackLLM`: OpenAI, then Anthropic, then a local Ollama
model. A provider that errors or times out is skipped for that call. After 3 failures in a
row its **circuit breaker** opens and it is skipped for 30 s, so a provider outage doesn't add
a timeout to every request. If every provider fails, the API answers `503` with each
provider's error.

## Development

```bash
cd backend
uv sync
make -C .. test lint
```

## Roadmap

- [x] **M1** Skeleton: FastAPI, Docker Compose, health checks, CI
- [x] **M2** LangGraph supervisor and workers, model fallback chain
- [x] **M3** Tools and memory (PostgreSQL + ChromaDB)
- [ ] **M4** Celery queue, retries, human-in-the-loop escalation
- [ ] **M5** React UI with optimistic updates and rollback
- [ ] **M6** Load tests with measured thresholds

## License

MIT
