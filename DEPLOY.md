# Put it on a public server

One Linux server with Docker is enough: 4 vCPUs and 8 GB of memory for a small team, without a
local model. You also need a domain name.

## 1. Prepare

1. Point an A record for your domain, such as `agents.example.com`, at the server.
2. Allow only ports 22, 80 and 443 (also UDP 443) in the server's firewall.
3. Install [Docker Engine](https://docs.docker.com/engine/install/) with the Compose plugin,
   version 2.24 or newer.
4. **Set a monthly spending limit in your OpenAI or Anthropic account.** The app has its own
   budgets, but the provider's limit also holds if the app has a bug or the key leaks.

## 2. Configure

```bash
git clone https://github.com/pashaborj1993-byte/agent-orchestrator && cd agent-orchestrator
cp .env.example .env && chmod 600 .env
```

Fill in `.env`:

| Setting | Value |
|---|---|
| `DOMAIN` | Your domain, without `https://` |
| `POSTGRES_PASSWORD`, `GRAFANA_PASSWORD` | One each from `openssl rand -hex 24` |
| `SIGNUP_CODE` | Any phrase. People need it to create an account |
| `OPENAI_API_KEY` and/or `ANTHROPIC_API_KEY` | From the provider |
| `LLM_PROVIDERS` | `openai,anthropic`, or only the ones you have a key for |
| `TOTAL_MONTHLY_BUDGET_USD` | The most you want to spend in a month, for all users together |
| `USER_MONTHLY_BUDGET_USD` | The most one user may spend |

Add this line, so that every `docker compose` command uses the public setup:

```bash
echo 'COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml' >> .env
```

## 3. Start

```bash
docker compose up -d --build
docker compose ps                                  # migrate has exited, the rest is up
curl https://agents.example.com/api/health/ready   # {"status":"ok", ...}
```

Caddy gets the HTTPS certificate by itself. Only Caddy is reachable from outside; the API, the
databases and the dashboards are not. Open the site, create your account with the sign-up code,
and start a task. When everybody has an account, set `SIGNUP_ENABLED=false` and run
`docker compose up -d` again.

If strangers can use it, also install [gVisor](https://gvisor.dev/docs/user_guide/install/) and
set `SANDBOX_RUNTIME=runsc`. That setting is not covered by this project's tests, so run
`make attack` afterwards.

## 4. Keep it running

**Back up every night.** Add this to `crontab -e`, and copy the `backups` folder to another
machine. It holds accounts and tasks. The agents' memory of past tasks (ChromaDB) isn't in it.

```
15 3 * * * cd /path/to/agent-orchestrator && ./scripts/backup.sh
```

**Upgrade.** The database is upgraded before the new version starts. If that fails, the database
stays as it was.

```bash
make backup
git pull
docker compose up -d --build
```

**Go back to the previous version.** Check out the older commit and run
`docker compose up -d --build`. From 0.2 on, older code still starts on a newer database. To
undo the data as well, restore the backup: `make restore FILE=backups/<time>.dump`.

**Watch it.** `docker compose --profile monitoring up -d`, then from your own computer
`ssh -L 3001:localhost:3001 you@server` and open http://localhost:3001 (user `admin`). Alerts
show in Prometheus (port 9090, the same way). To receive them by email or chat, add an
Alertmanager in `monitoring/prometheus/prometheus.yml`.

**Handle more load.** `WORKER_CONCURRENCY` in `.env` sets the tasks per worker container, and
`docker compose up -d --scale worker=3` adds containers. The README lists the limits.

## If something is wrong

| You see | Do this |
|---|---|
| `set POSTGRES_PASSWORD in .env` | A required setting is missing. The message names it |
| `password authentication failed` | The password in `.env` changed after the first start. Put the old one back |
| `The database is at revision …` | `docker compose run --rm migrate` |
| `no price known for …` | Add the model to `MODEL_PRICES`, see `.env.example` |
| Tasks stay *Queued* | `docker compose logs worker` |
| No certificate | The domain must point at this server and port 80 must be open: `docker compose logs caddy` |
