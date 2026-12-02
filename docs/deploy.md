# Deploying Vektor so it stays up

## 1. Two pieces, two different kinds of host

| Piece | What it is | Where it can live |
|---|---|---|
| `frontend/` | Next.js app plus a same-origin proxy to the API | Vercel (current project: `vektor-frontend`) |
| `src/` | FastAPI process with server-sent events and a database connection | **any long-running container host** — not Vercel |

Vercel runs functions per request. The API holds a process-wide HTTP client and database
engine, streams response bodies for as long as an answer takes, and serves a proxy that
calls it. A serverless function cannot do that, so **a Vercel-only deploy leaves the backend
switched off entirely** — the frontend then shows the backend as unreachable, which is the
symptom of "sudah deploy tapi tidak on".

## 2. Why a deploy can look up but stay off

| Symptom | Cause | Fix |
|---|---|---|
| Build succeeds, service never serves | container listens on `8000` while the platform routes to `$PORT` | the `Dockerfile` now runs uvicorn on `${PORT:-8000}` |
| Service up, then dead after ~15 minutes | the platform scales to zero on idle | use an always-on instance, or keep it warm (section 5) |
| Requests 500 after a redeploy | `VEKTOR_DB_AUTO_CREATE` with SQLite on an ephemeral disk: the database is recreated empty | Postgres, `VEKTOR_DB_AUTO_CREATE=false`, `alembic upgrade head` once per release |
| Healthcheck passes, app is broken | `/health` is liveness only | point the check at `/health/ready` |

## 3. Backend environment

Minimum for `VEKTOR_APP_ENV=production` (startup fails closed without the first two):

```env
VEKTOR_APP_ENV=production
VEKTOR_API_KEYS=<long-random-key>            # or VEKTOR_SUPABASE_* for browser login
VEKTOR_DATABASE_URL=postgresql+asyncpg://user:pass@host:5432/vektor
VEKTOR_DB_AUTO_CREATE=false
VEKTOR_KMS_MASTER_KEY=<32+ random chars>     # encrypts saved provider keys at rest
VEKTOR_PUBLIC_FRONTEND_URL=https://<frontend-host>
VEKTOR_CORS_ORIGINS=https://<frontend-host>
VEKTOR_LLM_API_KEY=<provider key>
```

`VEKTOR_AUTH_SESSION_SECRET` may stand in for `VEKTOR_KMS_MASTER_KEY`. With neither set,
saving a provider key is refused instead of being stored in the clear.

Release step (once per migration, not on every boot):

```bash
uv run alembic upgrade head
```

## 4. Frontend environment (Vercel)

```env
VEKTOR_BACKEND_URL=https://<backend-host>
VEKTOR_ALLOWED_BACKEND_ORIGINS=https://<backend-host>
```

Redeploy after changing either; the proxy reads them at request time.

## 4b. A backend that stays on, start to finish

The stack in `deploy/` is Caddy (TLS) in front of the API container and Postgres, all with
`restart: unless-stopped`. On any Docker host:

```bash
cd deploy
cp .env.deploy.example .env.deploy        # fill in, never commit
docker compose up -d --build
docker compose ps                          # api must read "healthy"
```

Migrations are a release step, not a boot step, and the image does not ship `alembic`:

```bash
# from a checkout on any machine, pointed at the deployed database
export VEKTOR_DATABASE_URL="postgresql+asyncpg://vektor:<pass>@<host>:5432/vektor"
uv run alembic upgrade head
```

Then in Vercel set `VEKTOR_BACKEND_URL=https://<VEKTOR_API_DOMAIN>` and redeploy the
frontend. `docker compose up -d` alone survives process crashes; surviving a reboot needs
the Docker service enabled at boot (`systemctl enable docker`).

## 5. Healthchecks and keeping it warm

| Endpoint | Use it for |
|---|---|
| `GET /health` | liveness: the process is running |
| `GET /health/ready` | readiness: the database answered `SELECT 1` (503 when it did not) |

Point the platform healthcheck **and** an uptime monitor at `/health/ready`. A free monitor
that pings every 5 minutes (UptimeRobot, cron-job.org, or a GitHub Actions schedule) is what
keeps a scale-to-zero instance from sleeping, and it is also how you find out that a deploy
died instead of hearing it from a user.

```bash
curl -fsS https://<backend-host>/health/ready
```

## 6. Smoke test after a deploy

```bash
curl -fsS https://<backend-host>/health/ready                  # {"status":"ready","database":"ok"}
curl -fsS -H "X-API-Key: $KEY" https://<backend-host>/api/v1/me   # principal + roles
curl -fsS -H "X-API-Key: $KEY" https://<backend-host>/api/v1/usage
```

Then open the frontend, send one message, and confirm the answer streams. If the stream hangs
while `curl` works, the proxy URL or `VEKTOR_ALLOWED_BACKEND_ORIGINS` is wrong.
