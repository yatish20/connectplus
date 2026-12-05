# ConnectPlus

A private social app for close circles (chat, view-once media, calls, bill splitting, games, music, AI assistant) built as a system-design learning project. Python microservices behind an API gateway; TypeScript web and mobile clients.

This repo is at **Phase 0: Foundations**: monorepo, local infrastructure, the auth service, the Kong gateway, a distributed rate limiter, CI, and a web sign-up page.

## Quick start

Prerequisites: Docker, [uv](https://docs.astral.sh/uv/), Node 22 and pnpm.

```bash
make install      # Python + JS dependencies
make up           # Postgres, Redis, 2x auth-svc, Kong  ->  http://localhost:8000
make smoke        # register, /me, refresh, and watch the rate limiter return 429
make web          # web app on http://localhost:3000
```

API docs (dev only): http://localhost:8000/auth/docs

Run without Docker for services: `make infra` starts only Postgres and Redis; then

```bash
cd services/auth
uv run alembic upgrade head
uv run uvicorn auth_svc.main:app --reload --port 8100
```

## What is running

```text
browser ──► Kong :8000 ──► auth-svc (2 replicas) ──► Postgres (auth db)
             │  correlation-id, CORS,      │
             │  size limit, global IP cap  └──► Redis (rate-limit buckets)
```

| Piece | Where | What to look at |
| --- | --- | --- |
| API gateway | `infra/kong/kong.yml` | Routing, request ids, CORS, edge limits in DB-less mode |
| Rate limiter | `libs/py/ratelimit` | Token bucket as an atomic Redis Lua script, shared by every replica |
| Auth service | `services/auth` | Argon2id passwords, 15-min JWTs, rotating refresh tokens with reuse detection, per-device sessions |
| Shared lib | `libs/py/common` | Settings, JSON logs with request ids, `current_user` dependency other services will reuse |
| Migrations | `services/auth/migrations` | Alembic, run as a one-shot container before the service starts |
| Web | `apps/web` | Next.js + Tailwind sign-up, login, devices list, silent token refresh |
| CI | `.github/workflows/ci.yml` | Lint, tests on SQLite and Postgres, migration drift check, Docker build, web build |

## Auth API

| Method | Path | Notes |
| --- | --- | --- |
| POST | `/auth/register` | 5/min per IP. Returns access + refresh tokens |
| POST | `/auth/login` | 10/min per IP. Each login creates a device |
| POST | `/auth/refresh` | Rotates the refresh token. Replaying an old one revokes the whole chain |
| POST | `/auth/logout` | Revokes this device's tokens |
| GET | `/auth/me` | Bearer token |
| GET | `/auth/devices` | Your signed-in devices |
| DELETE | `/auth/devices/{id}` | Sign out another device |

## Concepts to try yourself

1. **Shared rate limiting.** `make smoke` sends 12 bad logins. Two auth replicas answer, yet the 11th gets `429`: the bucket lives in Redis, not in either process. Read `libs/py/ratelimit/src/cp_ratelimit/bucket.py`, then run `test_is_atomic_under_concurrency`.
2. **Refresh-token theft.** Refresh once, then replay the first token. Both tokens die (`test_refresh_token_reuse_revokes_the_whole_family`).
3. **Tracing a request.** Send `X-Request-ID: hello` through Kong and find the same id in `make logs s=auth`.
4. **Readiness vs liveness.** Stop Redis (`docker compose -f infra/docker-compose.yml stop redis`) and compare `/healthz` with `/readyz`.

## Tests

```bash
make infra        # Redis is needed for the rate-limit tests
make test         # SQLite for the DB, so no Postgres setup needed
TEST_DATABASE_URL=postgresql+asyncpg://connectplus:connectplus@localhost:5432/auth uv run pytest services
```

## Known Phase 0 shortcuts

- One shared HS256 JWT secret. Phase 6 moves to RS256 with a JWKS endpoint.
- The web app keeps the refresh token in `sessionStorage`. Move it to an httpOnly cookie before launch.
- Email + password only. Phone OTP and passkeys come with the mobile app.
- Access tokens stay valid for up to 15 minutes after a device is revoked.

## Next: Phase 1, real-time chat

`ws-gateway` (WebSockets + Redis connection registry), `chat-svc` (ScyllaDB), `group-svc`, Kafka fan-out and delivery receipts. Start the extra stores with `make up-full`.
