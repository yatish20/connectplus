# ConnectPlus

A private social app for close circles (chat, view-once media, calls, bill splitting, games, music, AI assistant) built as a system-design learning project. Python microservices behind an API gateway; TypeScript web and mobile clients.

**Phase 0 (foundations)** is done: monorepo, local infrastructure, the auth service, the Kong gateway, a distributed rate limiter, CI, and a web app for sign-up, login, email verification, password reset and device management.

**Phase 1 (real-time chat)** is in progress. Working now: one-to-one chat that updates live, with sent / delivered / read ticks, unread counts and catch-up after a reconnect. Still to come in Phase 1: groups (group-svc), typing indicators and presence.

## Quick start (Windows, macOS, Linux)

Prerequisites: Docker, Python 3.10+ and Node 22. [uv](https://docs.astral.sh/uv/) and pnpm are optional: without uv, tests run inside Docker; without pnpm, `npx pnpm` is used.

```bash
python scripts/dev.py setup     # creates .env, moves any port that is already taken, checks tools
python scripts/dev.py up        # everything: data stores, auth, chat, sockets, Kong (first boot ~2 min)
python scripts/dev.py smoke     # end-to-end check through the gateway
python scripts/dev.py web       # the web app
```

`python scripts/dev.py -h` lists every command. On macOS/Linux, `make up`, `make smoke` and so on call the same script.

| What | URL (default ports; yours are in `.env`) |
| --- | --- |
| API gateway | http://localhost:8000 |
| API docs (dev only) | http://localhost:8000/auth/docs, http://localhost:8000/chat/docs |
| WebSocket | ws://localhost:8000/ws |
| Emails the app sent (Mailpit) | http://localhost:8025 |
| Web app | http://localhost:3000 (chats at `/chat`) |

Docker needs about 3 GB of memory for the whole stack (ScyllaDB alone takes 750 MB).

### Ports

Every host port lives in `.env` (`POSTGRES_PORT`, `REDIS_PORT`, `GATEWAY_PORT`, `KONG_ADMIN_PORT`, `MAIL_UI_PORT`, `WEB_PORT`, `SCYLLA_PORT`, `KAFKA_PORT`). If another project already uses 5432, `setup` writes `POSTGRES_PORT=5433` for you. Containers talk to each other on the internal Docker network, so host ports only matter for your browser and tools.

### Running auth-svc outside Docker

```bash
python scripts/dev.py infra     # only Postgres, Redis, Mailpit
cd services/auth
uv run alembic upgrade head
uv run uvicorn auth_svc.main:app --reload --port 8100
```

## What is running

```text
browser ──► Kong :8000 ─┬─► /auth  auth-svc x2 ──► Postgres, Redis, Mailpit
                        ├─► /chat  chat-svc x2 ──► ScyllaDB (messages)
                        │                    └───► Kafka topic chat.events
                        └─► /ws    ws-gateway x2 ◄── Redis channel ws:gw:<id> ◄── chat-fanout ◄── Kafka
```

How one message travels: Asha's app `POST /chat/conversations/{id}/messages` → chat-svc stores it in Scylla with the next sequence number (say 42) and publishes `message.created` to Kafka → chat-fanout reads it, looks up in Redis which gateway holds Ben's socket, and publishes to that gateway's channel → that ws-gateway writes it down Ben's WebSocket. Ben's app then posts a `delivered` (and later `read`) receipt the same way, which travels back to Asha and turns her ticks.

| Piece | Where | What to look at |
| --- | --- | --- |
| API gateway | `infra/kong/kong.yml` | Routing, request ids, CORS with credentials, edge limits in DB-less mode |
| Rate limiter | `libs/py/ratelimit` | Token bucket as an atomic Redis Lua script, shared by every replica |
| Auth service | `services/auth` | Argon2id passwords, 15-min JWTs, rotating refresh tokens with reuse detection, per-device sessions, instant revocation, email verification, password reset |
| Shared lib | `libs/py/common` | Settings, JSON logs with request ids, `current_user` (checks the JWT and the Redis revocation list) |
| Chat service | `services/chat` | Conversations, messages and receipts in ScyllaDB; gapless per-conversation sequence numbers via lightweight transactions; idempotent sends; events to Kafka. Same image runs `chat-fanout` and the `chat-migrate` setup job |
| WebSocket gateway | `services/ws-gateway` | Auth in the first frame, pings, re-auth without reconnecting, per-socket send queues, close codes |
| Connection registry | `libs/py/realtime` | Which gateway holds which user's sockets (Redis), and `push()` to reach them |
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

## Chat API

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/auth/users/lookup?email=` | Find someone to chat with. Returns id + display name only. 30/min per IP |
| GET | `/auth/users?ids=` | Display names for up to 100 user ids |
| POST | `/chat/conversations` | `{peer_id}`. Same two people always get the same conversation. 201 new, 200 existing |
| GET | `/chat/conversations` | Yours, newest activity first, with last message, unread count and receipts |
| GET | `/chat/conversations/{id}/messages` | Latest page; `?before=seq` scrolls up; `?after=seq` catches up |
| POST | `/chat/conversations/{id}/messages` | `{client_msg_id, body}`. Retrying with the same `client_msg_id` never duplicates |
| POST | `/chat/conversations/{id}/receipts` | `{status: delivered\|read, up_to: seq}`. Watermarks only move forward |
| WS | `/ws` | Send `{type:"auth", token}` first; then `ping` every 25s. Pushes `message.created`, `receipt.updated`, `conversation.created` |

**Token transport.** Mobile clients send and receive the refresh token in the JSON body. Browsers send `X-Token-Transport: cookie`; the server then sets the refresh token as an `HttpOnly; SameSite=Strict; Path=/auth` cookie and returns `refresh_token: null`, so page scripts never see it.

## Concepts to try yourself

1. **Shared rate limiting.** `dev.py smoke` sends 12 bad logins. Two auth replicas answer, yet the 11th gets `429`: the bucket lives in Redis. Read `libs/py/ratelimit/src/cp_ratelimit/bucket.py`, then `test_is_atomic_under_concurrency`.
2. **Refresh-token theft.** Refresh once, then replay the first token. Both tokens die, and so does the device's access token (`test_refresh_token_reuse_revokes_the_whole_family`).
3. **Instant sign-out.** Log in twice, sign out device B from device A: B's next request gets `401 device_revoked`, even though its JWT has not expired (`test_revoked_device_access_token_dies_immediately`).
4. **Tracing a request.** Send `X-Request-ID: hello` through Kong and find the same id in `dev.py logs auth`.
5. **Readiness vs liveness.** `docker compose -f infra/docker-compose.yml stop redis`, then compare `/healthz` with `/readyz`.
6. **One job, many replicas.** Both auth replicas wake hourly to purge expired refresh tokens; a Redis `SET NX` lock lets only one do it (`purge_once` in `main.py`).
7. **Two gateways, one conversation.** Open `/chat` in two browsers (one in a private window) as two users. Each socket can land on a different ws-gateway replica; `docker compose -f infra/docker-compose.yml logs chat-fanout` shows each event and how many gateways it went to.
8. **No lost messages on reconnect.** Stop both gateways (`docker compose -f infra/docker-compose.yml stop ws-gateway`), send a message, start them again: the other window shows "Reconnecting…", then fetches what it missed with `?after=<last seq>`.
9. **Seq numbers under a race.** `test_concurrent_sends_get_unique_gapless_seqs` sends 20 messages at once to the same conversation; against real Scylla each wins a distinct number 1-20 through compare-and-set.

## Tests and CI

```bash
python scripts/dev.py test        # SQLite for the DB, the stack's Redis
python scripts/dev.py test --pg   # also on Postgres (a scratch auth_test database)
python scripts/dev.py ci          # everything GitHub CI runs, locally
```

## Known shortcuts

- One shared HS256 JWT secret. Phase 6 moves to RS256 with a JWKS endpoint, so other services can verify tokens without being able to sign them.
- Email + password only. Phone OTP and passkeys come with the mobile app.
- Emails are sent in-process after the response. Phase 2 moves them behind a queue (notification-svc), so a mail outage can't lose them.
- The revocation check fails open: if Redis is down, a revoked device's access token works until it expires (at most 15 minutes).
- Chat events are published to Kafka after the message is stored. If Kafka is down the message is still saved but not pushed live; clients get it on their next sync. Phase 2 adds a transactional outbox.
- Live delivery uses Redis Pub/Sub, which is fire-and-forget. A gateway that briefly loses Redis misses events; its clients catch up on reconnect.
- The conversation list makes a few queries per conversation. Fine for hundreds of chats; a denormalised inbox table comes when it isn't.

## Next in Phase 1

- **group-svc**: group conversations with roles (owner, admin, member), invites and member changes. Chat-svc already keys everything by conversation, so groups mostly add membership management.
- **Typing indicators and presence** ("online", "last seen"): ephemeral events straight through the gateways, never stored.
- Offline users get nothing until they open the app; push notifications arrive in Phase 2 (notification-svc).
