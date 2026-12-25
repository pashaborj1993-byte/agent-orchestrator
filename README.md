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
- **Accounts and private workspaces**: nobody sees another user's tasks, live updates or memory
- **Monthly budgets** per user and in total, checked before every model call
- **Sandboxed code**: what agents write runs in a container with no network and no secrets
- **Load-tested**: thresholds below are measured, and the tests found real limits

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
    G -->|code| SB[Sandbox<br/>no network]
    G --> CH[(ChromaDB<br/>semantic memory)]
    G --> LLM{{OpenAI → Anthropic → Ollama}}
```

## With real models

| Model (through OpenRouter) | Correct | Time per task | Cost of all five |
|---|---|---|---|
| GPT-6.1 Terra | 5 of 5 | 11 to 64 s | $0.033 |
| Claude Sonnet 5.5 | 5 of 5 | 7 to 19 s | $0.079 |

Five small tasks with answers that can be checked, one run each
([script](scripts/real_model_test.py), [output](docs/real-model-test.txt)). That shows the system
works; it is not a benchmark of the models. The recorded cost matched OpenRouter's bill.

## Performance: measured, not claimed

One 4-vCPU VM ran everything, including the load generator, with a mock model at 0.5 s per
call. Method and raw results are in [`loadtest/`](loadtest/).

| What | Result |
|---|---|
| **API, 50 users** | 351 req/s, median 10 ms, 0 errors |
| **API, 100 users** | 407 req/s, median 69 ms, 0 errors |
| **API, 200 users** | 471 req/s, median 110 ms, 0 errors. This is the limit of one 4-core box. |
| **Overload** (200 users, queue limit 200) | 2,631 submits: 260 accepted, the rest got a `429` (p99 1.3 s). 0 errors, 0 timeouts |
| **Worker scaling** | 4 → 8 → 16 → 32 worker processes: **1.9 → 3.7 → 7.2 → 13.9 tasks/s**, almost linear |
| **Live viewers** | 1,000 open streams: every one got a new task in p99 **486 ms** |

The API rows are from version 0.2. Version 0.1, which had no accounts or limits, handled 619
req/s with 100 users on this same machine: checking who
owns what, the limits and the budget costs about a third of the throughput. The overload and
live viewer rows were measured just before the crash recovery below was added. The worker scaling row was measured with version 0.1.
One check with 8 workers on 0.2 gave 3.4 tasks/s.

### Thresholds and what to do at each

| Limit | Where it hits | What happens | Fix |
|---|---|---|---|
| API CPU | ~300 req/s per 4 cores | Latency rises, nothing fails | Add API replicas behind a load balancer (stateless) |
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

Create an account in the UI, and start a task. To put it on a public server, see
[DEPLOY.md](DEPLOY.md).

No API keys? Run a local model instead:
`docker compose --profile local-llm up --build`.

The small default model, Llama 3.2 3B, is good enough to see the system work, not to rely on. In
one run of [`real_model_test.py`](scripts/real_model_test.py) on 4 CPU cores it ran real code in
the sandbox and recovered from its errors, but got 2 of the 4 finished answers wrong. Set
`LLM_MAX_OUTPUT_TOKENS=600` with it, because it sometimes rambles until the time limit.

| Endpoint | Purpose |
|---|---|
| `POST /auth/signup`, `/auth/signin`, `/auth/signout` | Accounts. Signing in sets a cookie that every call below needs |
| `GET /me` | Who is signed in, and this month's cost by model |
| `GET /health/live` | Process is up (never touches dependencies) |
| `GET /health/ready` | Postgres, Redis and ChromaDB all answer; `503` otherwise |
| `POST /tasks` | Queue a task; returns `202` at once, `429` + `Retry-After` if the queue is full or you have too many running, or `402` if your budget is used up |
| `POST /tasks/{id}/review` | Approve, revise (with feedback) or reject a task waiting for a human |
| `POST /tasks/{id}/cancel` | Cancel a queued or waiting task |
| `GET /events` | Server-sent events for every change to your tasks (live UI) |
| `GET /queue` | Current queue depth |
| `POST /tasks/run` | Run a task inside the request, skipping the queue. Off unless `ENABLE_INLINE_RUN=true` |
| `GET /tasks/{id}` | One task with its plan, each worker's tool calls and the answer |
| `GET /tasks?limit=&before=` | Newest first, keyset pagination |
| `GET /docs` | OpenAPI docs |

Try it with no keys and no model download (offline mock model):

```bash
LLM_PROVIDERS=mock docker compose up --build -d
curl -c jar -s localhost:8080/auth/signup -H 'content-type: application/json' \
  -d '{"email": "me@example.com", "password": "at least ten"}'

curl -b jar -N localhost:8080/events &          # watch it live
curl -b jar -s localhost:8080/tasks -H 'content-type: application/json' \
  -d '{"task": "Research Redis vs Postgres queues and write Python code for one"}'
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
- `run_python` sends the code to the **sandbox**, a separate container. See
  [Running untrusted code](#running-untrusted-code).

### Memory

| Store | Holds | Why |
|---|---|---|
| PostgreSQL | tasks, status, plan, results, tool calls, answer | Source of truth, queryable |
| ChromaDB | task + answer embeddings | "Have we done something like this before?" |

Embeddings use OpenAI when a key is set. Otherwise they use an offline hashing embedder, so
the demo needs no downloads (set `EMBEDDINGS=ollama` for a local semantic model). Memory is
private: a search only ever returns the same user's tasks. It is also best effort: if ChromaDB is down, tasks still run, just without recall.

Every task row has a `version` that goes up on each write. Updates can require the version
the client last saw, so two writers can't silently overwrite each other. The UI's optimistic
updates (milestone 5) are built on this.

### Model fallback

Every model call goes through `FallbackLLM`: OpenAI, then Anthropic, then a local Ollama
model. A provider that errors or times out is skipped for that call. After 3 failures in a
row its **circuit breaker** opens and it is skipped for 30 s, so a provider outage doesn't add
a timeout to every request. If every provider fails, the API answers `503` with each
provider's error.

Both cloud providers are asked for schema-checked JSON rather than a forced tool call, which
current Claude models reject. [`test_providers.py`](backend/tests/test_providers.py) checks the
exact requests against a local fake server.

## Accounts, budgets and private data

- **Everything belongs to a user.** Someone else's task looks like one that doesn't exist
  (`404`). The same holds for live events and for what agents recall from memory.
- **Sessions** are random tokens in an `HttpOnly`, `SameSite=Strict` cookie. The database keeps
  only a hash, and signing out deletes it. Each API process remembers a session for 5 s, so a
  sign-out or a disabled account can take that long to reach the other processes. Passwords are stored with scrypt. Repeated attempts
  get `429`, counted per address and per account.
- **Budgets.** Before every model call, the worker checks the user's monthly budget and the one
  for everybody. Afterwards it records the tokens and cost, also for calls that failed. When a
  budget runs out in the middle of a task, the task fails and says so.
- **What a budget doesn't cover.** Calls already under way are finished, so spending can pass
  the limit a little: each call is capped by `LLM_MAX_OUTPUT_TOKENS`. A call that times out may
  be charged by the provider without us learning the amount. OpenAI embeddings (about $0.02
  per million tokens) aren't counted. So also set a spending limit with the provider.
- **Prices** are in [`config.py`](backend/src/orchestrator/config.py). A paid model without a
  known price is refused at startup.

Operators manage accounts on the command line:

```bash
docker compose run --rm migrate python -m orchestrator.cli usage
docker compose run --rm migrate python -m orchestrator.cli set-budget ada@example.com 20
docker compose run --rm migrate python -m orchestrator.cli reset-password ada@example.com
docker compose run --rm migrate python -m orchestrator.cli --help     # the rest
```

## Running untrusted code

A model writes the code, and a web page or a user can influence the model, so the code is
treated as hostile. The [sandbox](sandbox/server.py) container has:

- no network interface at all; workers reach it through a Unix socket on a shared volume
- no API keys or passwords, and a read-only filesystem
- limits on memory, CPU, processes, output and time (5 s)
- a separate Linux user and an empty folder for each snippet. When it ends, all its processes
  are killed and the folder is deleted.

If the sandbox is down, the agent gets an error. The code never runs on the worker instead.
`make attack` runs [28 checks](sandbox/test_attacks.py) against the running container, such as
opening a connection, becoming root, a fork bomb, and reading another snippet's files.

**The remaining risk** is a bug in the Linux kernel, which containers share with the host. For a
service open to strangers, install [gVisor](https://gvisor.dev) and set `SANDBOX_RUNTIME=runsc`,
or set `CODE_EXEC=off`.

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
- **Time limits.** A run is stopped and marked `failed` after 300 s
  (`TASK_TIMEOUT_S`). If the process is too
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

## Monitoring

`docker compose --profile monitoring up` adds Prometheus and a Grafana dashboard on
http://localhost:3001 (user `admin`): cost, queue, task and model times, errors by provider.
[Alert rules](monitoring/prometheus/alerts.yml) cover a dead API or no workers, a filling queue,
failing providers, crashing workers and a budget that is 80% used. Metrics contain no user data
and aren't reachable from the internet. Logs are JSON, with the task id on each line.

## Database upgrades

The `migrate` service runs before the API and workers start and applies the
[Alembic migrations](backend/src/orchestrator/migrations/versions) in one transaction. A
database from version 0.1 is recognised and upgraded with its data. Its tasks have no owner, so
nobody sees them until you run `python -m orchestrator.cli adopt-tasks <email>`.

`make backup` saves the database, and `make restore FILE=...` puts it back.

## Development

```bash
cd backend
uv sync
make -C .. test lint
TEST_DATABASE_URL=postgresql+asyncpg://... uv run pytest    # also runs the migration tests

LLM_PROVIDERS=mock docker compose up --build -d --wait
make e2e attack                                             # against the running stack
```

## Milestones

- [x] **M1** Skeleton: FastAPI, Docker Compose, health checks, CI
- [x] **M2** LangGraph supervisor and workers, model fallback chain
- [x] **M3** Tools and memory (PostgreSQL + ChromaDB)
- [x] **M4** Celery queue, retries, human-in-the-loop escalation
- [x] **M5** React UI with optimistic updates and rollback
- [x] **M6** Load tests with measured thresholds
- [x] **M7** Accounts, budgets, sandbox, monitoring, migrations, deployment
- [x] **M8** Test with real models: [5 of 5 correct](docs/real-model-test.txt) with GPT-6.1 Terra and with Claude Sonnet 5.5

## License

MIT
