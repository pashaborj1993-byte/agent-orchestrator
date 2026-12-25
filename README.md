# Agent Orchestrator

A multi-agent system where a **supervisor agent** breaks a task into parts and hands them to
**worker agents**. Workers use tools, remember past work, and **escalate to a human** when
they are unsure. Tasks run on a queue, so traffic spikes slow things down instead of
crashing anything.

**Stack:** LangGraph · FastAPI · Celery + Redis · PostgreSQL · ChromaDB · React 19 +
TanStack Query · OpenAI / Anthropic / Ollama · Docker Compose

![Human review in the UI](docs/ui-review.png)

**Highlights**
- Supervisor plans, workers run **in parallel**, each with its own tools
- **Human-in-the-loop**: unsure results pause the run; it resumes after review, on any worker
- **Model fallback** with circuit breakers: OpenAI → Anthropic → local Ollama
- **Queue with backpressure**: spikes get `429`, never timeouts; workers scale linearly
- **Optimistic UI** with rollback and version checks; live updates over SSE
- **Load-tested**: thresholds below are measured, and the tests found two real limits

## Architecture

```mermaid
flowchart LR
    UI[React UI + nginx] -->|REST + SSE| API[FastAPI]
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

## Performance: measured, not claimed

One 4-vCPU VM ran everything, including the load generator, with a mock model at 0.5 s per
call. Method and raw results are in [`loadtest/`](loadtest/).

| What | Result |
|---|---|
| **API, 50 users** | 467 req/s, p99 **18 ms**, 0 errors |
| **API, 100 users** | 857 req/s, p99 94 ms (submit p99 120 ms), 0 errors |
| **API, 200 users** | 969 req/s, p99 320 ms, 0 errors. This is the limit of one 4-core box. |
| **Overload** (200 users, queue limit 200) | 14,481 submits: 304 accepted, the rest got a fast `429` (p99 170 ms). 0 errors, 0 timeouts |
| **Worker scaling** | 4 → 8 → 16 → 32 worker processes: **1.9 → 3.7 → 7.2 → 13.9 tasks/s**, almost linear |
| **Live viewers** | 1,000 open streams: every viewer saw a new task in p99 **259 ms**. 5,000 streams: p99 3.8 s, all delivered |

### Thresholds and what to do at each

| Limit | Where it hits | What happens | Fix |
|---|---|---|---|
| API CPU | ~950 req/s per 4 cores | Latency rises, nothing fails | Add API replicas behind a load balancer (stateless) |
| Queue backlog | `MAX_QUEUE_DEPTH` (default 1,000) | New tasks get `429` + `Retry-After` | Add workers, or raise the limit |
| Worker throughput | concurrency ÷ task time (≈ 2 s here, 10 to 60 s with real models) | Tasks wait longer in the queue | `docker compose up --scale worker=N` |
| Postgres connections | `max_connections` (200) | API returns `503` + `Retry-After`, not `500` | Budget: API processes × 22 + worker processes × 3. Beyond ~60 worker processes, add PgBouncer |
| Model provider rate limits | Your provider's tier | Fallback to the next provider, then retry with backoff | Higher tier, or more providers in the chain |

With real models, the model is the bottleneck, not this system: a 30-second task on 32
worker processes gives about 1 task/s (3,600 an hour) per machine.

### Problems the load tests found (and fixed)

1. **Postgres ran out of connections at 32 workers.** Each worker process had opened up to
   7 connections. Now each opens at most 3, the API answers `503` instead of `500` when the
   database is saturated, and the README states the connection budget.
2. **Live updates failed at about 800 viewers.** Each browser had its own Redis
   subscription, so Redis refused new connections. Now each API process keeps **one**
   subscription and fans events out in memory. 5,000 viewers use 2 Redis connections. A
   viewer that falls 256 events behind is disconnected so it can't slow the others.
   Browsers reconnect on their own.

## Quick start

```bash
cp .env.example .env          # API keys are optional
docker compose up --build     # UI on http://localhost:3000, API on :8080
curl localhost:8080/health/ready
```

No API keys? Run a local model instead:
`docker compose --profile local-llm up --build`.

| Endpoint | Purpose |
|---|---|
| `GET /health/live` | Process is up (never touches dependencies) |
| `GET /health/ready` | Postgres, Redis and ChromaDB all answer; `503` otherwise |
| `POST /tasks` | Queue a task; returns `202` at once, or `429` + `Retry-After` if the queue is full |
| `POST /tasks/{id}/review` | Approve, revise (with feedback) or reject a task waiting for a human |
| `POST /tasks/{id}/cancel` | Cancel a queued or waiting task |
| `GET /events` | Server-sent events for every task change (live UI) |
| `GET /queue` | Current queue depth |
| `POST /tasks/run` | Run a task inside the request, skipping the queue (demos) |
| `GET /tasks/{id}` | One task with its plan, each worker's tool calls and the answer |
| `GET /tasks?limit=&before=` | Newest first, keyset pagination |
| `GET /docs` | OpenAPI docs |

Try it with no keys and no model download (offline mock model):

```bash
LLM_PROVIDERS=mock docker compose up --build
curl -s localhost:8080/tasks/run -H 'content-type: application/json' \
  -d '{"task": "Research Redis vs Postgres queues and write Python code for one"}'

# Or queue it like production traffic, and watch it live:
curl -N localhost:8080/events &
curl -s localhost:8080/tasks -H 'content-type: application/json' -d '{"task": "Write a haiku"}'
```

## How the agents work

```mermaid
flowchart LR
    S([task]) --> M[Recall similar past tasks] --> P[Supervisor: plan]
    P -->|Send| R[researcher]
    P -->|Send| C[coder]
    P -->|Send| W[writer]
    R & C & W --> V{Anyone unsure?}
    V -->|no| Y[Supervisor: synthesize]
    V -->|yes| H[[Pause: human review]]
    H -->|approve / revise| Y
    H -->|reject| X([cancelled])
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

4. **Review.** If any worker's confidence is under `ESCALATION_THRESHOLD` (0.6), the graph
   **pauses** with LangGraph's `interrupt` and the task becomes `awaiting_human`. The
   checkpoint is in Postgres, so the run can resume hours later on any worker. The reviewer
   can approve, revise (their notes override the workers) or reject.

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

## Queue and task lifecycle

```mermaid
stateDiagram-v2
    [*] --> queued: POST /tasks (202)
    queued --> running: worker claims it
    running --> completed
    running --> failed
    running --> awaiting_human: a worker is unsure
    awaiting_human --> queued: review (approve / revise / reject)
    queued --> cancelled: cancel
    awaiting_human --> cancelled: cancel
    running --> queued: all model providers down, retry with backoff
    running --> queued: worker died, lease expired
```

- **API never runs agents.** It stores the task, puts its id on a Redis queue and answers
  `202`. Celery workers do the slow work, so the API stays fast whatever the load.
- **Backpressure.** If more than `MAX_QUEUE_DEPTH` tasks are waiting, new ones get `429`
  with `Retry-After` instead of piling up and timing out.
- **Scale out.** `docker compose up --scale worker=8`. Workers share nothing but Redis and
  Postgres.
- **Duplicate messages are harmless.** Each run starts with a compare-and-set from `queued`
  to `running`, so only one worker gets the task.
- **Worker crashes.** A running task holds a 60 s lease that its worker keeps renewing. If the
  worker dies, the lease runs out and a sweeper in the API (every 30 s) puts the task back on
  the queue. The next worker **continues from the last LangGraph checkpoint**, so finished
  steps are not paid for twice. A task that kills its worker 4 times is marked `failed`.
- **A worker that froze and came back can't do damage.** Every write from a run checks that the
  run still owns the task (`attempts` is the fencing token). If not, its result is dropped.
- **Lost messages.** The task row is stored before the message is sent. If Redis fails in
  between, or loses its data, the sweeper finds the row and sends the message again.
- **What is still at-least-once:** the step that was running when a worker died runs again, so
  a tool call or model call in that step can happen twice. Today's tools only read or compute.
  A tool that sends or pays would need an idempotency key.
- **Retries.** If every model provider is down, the task goes back to `queued` and retries
  after 10 s, 20 s and 40 s. Other errors fail the task at once with the error stored.
- **Time limits.** A run is stopped and marked `failed` after 300 s. If the process is too
  stuck to stop itself, Celery kills it 30 s later and the sweeper picks the task up.
- **Optimistic concurrency.** Review and cancel must send the `version` the client saw. If
  someone else changed the task first, the API answers `409` with the current task, so the
  client can roll back. Two reviewers clicking at once: exactly one wins.
- **Live updates.** Every change is published on Redis pub/sub and streamed on
  `GET /events`, so any API replica can serve any browser.

## The UI

React 19 + TanStack Query, served by nginx (which also proxies `/api` and the event stream).
Start tasks, watch each agent step live, read every tool call, and review escalations.

### Optimistic updates

Every action changes the screen **immediately**, then reconciles with the server:

| Action | Shown at once | If the server says no |
|---|---|---|
| Start task | Task appears in the list as *Queued …* | `429` queue full: removed, with a message |
| Approve / revise / reject | Review panel closes, status *Queued …* | `409` conflict: shows the server's current task |
| Cancel | Status *Cancelled …* | Network error: restores exactly the previous state |

The `…` marks data the server hasn't confirmed yet. How it works
([`useTasks.ts`](frontend/src/hooks/useTasks.ts)):

1. `onMutate` snapshots the cache and writes the expected result, marked `pending`.
2. `onError` rolls back. On `409`, the API returns the current task in the error body,
   so the UI shows the truth instead of the stale snapshot.
3. `onSuccess` replaces the guess with the server's copy.
4. Live events only overwrite the cache with a **newer `version`**, so a late event can't
   undo a fresher state.

These flows have unit tests (Vitest) and were checked in Chrome against the real stack
(`scripts/ui-demo.mjs`): the new task showed in about 5 ms and the review panel closed in
about 70 ms, before the server replied.

## Development

```bash
cd backend
uv sync
make -C .. test lint
```

## Milestones

- [x] **M1** Skeleton: FastAPI, Docker Compose, health checks, CI
- [x] **M2** LangGraph supervisor and workers, model fallback chain
- [x] **M3** Tools and memory (PostgreSQL + ChromaDB)
- [x] **M4** Celery queue, retries, human-in-the-loop escalation
- [x] **M5** React UI with optimistic updates and rollback
- [x] **M6** Load tests with measured thresholds

## License

MIT
