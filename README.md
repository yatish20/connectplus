# ConnectPlus

A private social app for close circles (chat, view-once media, calls, bill splitting, games, music, AI assistant) built as a system-design learning project. Python microservices behind an API gateway; TypeScript web and mobile clients.

This repo is at **Phase 0: Foundations**: monorepo, local infrastructure, the auth service, the Kong gateway, a distributed rate limiter, CI, and a web app for sign-up, login, email verification, password reset and device management.

## Quick start (Windows, macOS, Linux)

Prerequisites: Docker, Python 3.10+ and Node 22. [uv](https://docs.astral.sh/uv/) and pnpm are optional: without uv, tests run inside Docker; without pnpm, `npx pnpm` is used.

```bash
python scripts/dev.py setup     # creates .env, moves any port that is already taken, checks tools
python scripts/dev.py up        # Postgres, Redis, Mailpit, 2x auth-svc, Kong
python scripts/dev.py smoke     # end-to-end check through the gateway
python scripts/dev.py web       # the web app
```

`python scripts/dev.py -h` lists every command. On macOS/Linux, `make up`, `make smoke` and so on call the same script.

| What | URL (default ports; yours are in `.env`) |
| --- | --- |
| API gateway | http://localhost:8000 |
| API docs (dev only) | http://localhost:8000/auth/docs |
| Emails the app sent (Mailpit) | http://localhost:8025 |
| Web app | http://localhost:3000 |

### Ports

Every host port lives in `.env` (`POSTGRES_PORT`, `REDIS_PORT`, `GATEWAY_PORT`, `KONG_ADMIN_PORT`, `MAIL_UI_PORT`, `WEB_PORT`). If another project already uses 5432, `setup` writes `POSTGRES_PORT=5433` for you. Containers talk to each other on the internal Docker network, so host ports only matter for your browser and tools.

### Running auth-svc outside Docker

```bash
python scripts/dev.py infra     # only Postgres, Redis, Mailpit
cd services/auth
uv run alembic upgrade head
uv run uvicorn auth_svc.main:app --reload --port 8100
```

## What is running

```text
browser ──► Kong :8000 ──► auth-svc (2 replicas) ──► Postgres (auth db)
             │  request id, CORS,          ├──► Redis (rate limits, revoked devices, job lock)
             │  size limit, global IP cap  └──► Mailpit (catches outgoing email)
```

| Piece | Where | What to look at |
| --- | --- | --- |
| API gateway | `infra/kong/kong.yml` | Routing, request ids, CORS with credentials, edge limits in DB-less mode |
| Rate limiter | `libs/py/ratelimit` | Token bucket as an atomic Redis Lua script, shared by every replica |
| Auth service | `services/auth` | Argon2id passwords, 15-min JWTs, rotating refresh tokens with reuse detection, per-device sessions, instant revocation, email verification, password reset |
| Shared lib | `libs/py/common` | Settings, JSON logs with request ids, `current_user` (checks the JWT and the Redis revocation list) |
| Migrations | `services/auth/migrations` | Alembic, run as a one-shot container before the service starts |
| Web | `apps/web` | Next.js + Tailwind. Refresh token in an httpOnly cookie, access token in memory |
| Dev tooling | `scripts/dev.py`, `scripts/smoke.py` | Cross-platform commands; end-to-end smoke test |
| CI | `.github/workflows/ci.yml` | Lint, tests on SQLite and Postgres, migration drift check, Docker build, web build, end-to-end smoke test |

## Auth API

| Method | Path | Notes |
| --- | --- | --- |
| POST | `/auth/register` | 5/min per IP. Returns tokens and sends a verification email |
| POST | `/auth/login` | 10/min per IP. Each login creates a device |
| POST | `/auth/refresh` | Rotates the refresh token. Replaying an old one revokes the whole chain |
| POST | `/auth/logout` | Revokes this device's tokens, access token included |
| GET | `/auth/me` | Bearer token |
| GET | `/auth/devices` | Your signed-in devices |
| DELETE | `/auth/devices/{id}` | Sign out another device, immediately |
| POST | `/auth/email/verify` | `{token}` from the emailed link |
| POST | `/auth/email/verify/resend` | Bearer token. 5/min per IP |
| POST | `/auth/password/forgot` | `{email}`. Same answer whether or not the account exists |
| POST | `/auth/password/reset` | `{token, new_password}`. Link works once; signs out every device |

**Token transport.** Mobile clients send and receive the refresh token in the JSON body. Browsers send `X-Token-Transport: cookie`; the server then sets the refresh token as an `HttpOnly; SameSite=Strict; Path=/auth` cookie and returns `refresh_token: null`, so page scripts never see it.

## Concepts to try yourself

1. **Shared rate limiting.** `dev.py smoke` sends 12 bad logins. Two auth replicas answer, yet the 11th gets `429`: the bucket lives in Redis. Read `libs/py/ratelimit/src/cp_ratelimit/bucket.py`, then `test_is_atomic_under_concurrency`.
2. **Refresh-token theft.** Refresh once, then replay the first token. Both tokens die, and so does the device's access token (`test_refresh_token_reuse_revokes_the_whole_family`).
3. **Instant sign-out.** Log in twice, sign out device B from device A: B's next request gets `401 device_revoked`, even though its JWT has not expired (`test_revoked_device_access_token_dies_immediately`).
4. **Tracing a request.** Send `X-Request-ID: hello` through Kong and find the same id in `dev.py logs auth`.
5. **Readiness vs liveness.** `docker compose -f infra/docker-compose.yml stop redis`, then compare `/healthz` with `/readyz`.
6. **One job, many replicas.** Both auth replicas wake hourly to purge expired refresh tokens; a Redis `SET NX` lock lets only one do it (`purge_once` in `main.py`).

## Tests and CI

```bash
python scripts/dev.py test        # SQLite for the DB, the stack's Redis
python scripts/dev.py test --pg   # also on Postgres (a scratch auth_test database)
python scripts/dev.py ci          # everything GitHub CI runs, locally
```

## Known Phase 0 shortcuts

- One shared HS256 JWT secret. Phase 6 moves to RS256 with a JWKS endpoint, so other services can verify tokens without being able to sign them.
- Email + password only. Phone OTP and passkeys come with the mobile app.
- Emails are sent in-process after the response. Phase 2 moves them behind a queue (notification-svc), so a mail outage can't lose them.
- The revocation check fails open: if Redis is down, a revoked device's access token works until it expires (at most 15 minutes).

## Next: Phase 1, real-time chat

`ws-gateway` (WebSockets + Redis connection registry), `chat-svc` (ScyllaDB), `group-svc`, Kafka fan-out and delivery receipts. Start the extra stores with `python scripts/dev.py up --full`.
