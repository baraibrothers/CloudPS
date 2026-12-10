# Chiaki Session Server

Dockerized FastAPI service that owns PS5 credentials, issues Tailscale auth keys, and enforces timed leases for Chiaki-ng clients.

## Quick start (local)

```bash
cd session-server
python -m venv .venv
# Windows: .venv\Scripts\activate
pip install -r requirements.txt
export TAILSCALE_MOCK=true ADMIN_PASSWORD=changeme DATABASE_URL=sqlite:///./session.db
uvicorn app.main:app --reload --port 8080
pytest
```

## Docker / Portainer

```bash
cp .env.example .env   # set ADMIN_PASSWORD (Tailscale API key can also be set in the admin UI)
docker compose up -d --build
curl http://127.0.0.1:8080/health
```

Admin UI: `https://cloudps5.knightflix.in/` (LAN: `http://<host>:18080/`)

## Deploy to Chromebox

From repo root (password never committed — use SSH key or `CHROMEBOX_SSH_PASS` locally):

```powershell
.\scripts\deploy-session-server.ps1
```

See [`scripts/setup-chromebox-ssh.md`](../scripts/setup-chromebox-ssh.md).

## Client

```text
chiaki-ng.exe --session-server https://cloudps5.knightflix.in
chiaki-ng.exe --opengl --session-server https://cloudps5.knightflix.in
```

PS5 secrets stay on the server. Clients only persist the session-server URL (no PS5 keys on disk in managed mode).

## GameVault booking API

Server-to-server prepaid booking used by GameVault after UPI approve. Cloud Admin UI / UPI stay in GameVault; CloudPS owns leases + this queue.

- Base URL: `https://cloudps5.knightflix.in` (LAN `:18080`)
- Auth: `Authorization: Bearer <BOOKING_API_KEY>` **or** `X-Booking-Key: <BOOKING_API_KEY>`
- Env: `BOOKING_API_KEY` (required). Missing/wrong key → **401** `{ "detail": "...", "code": "BOOKING_UNAUTHORIZED" }`. Optional `BOOKING_ORDER_TTL_DAYS=7`.
- Set the same key in Chromebox `chiaki-stack` `.env` (`BOOKING_API_KEY=...`) — compose passes it into `session-server`.

| GameVault field | CloudPS field |
| --- | --- |
| `orders.id` | `external_order_id` (idempotent create key; not payment id) |
| rental SKU → console | `console_kind`: `ps5` \| `ps4_pro` only (not catalog `ps4` / `ps4_ps5`) |
| paid minutes | `duration_minutes` (1–1440) |

Endpoints:

- `GET /v1/booking/availability` — per-kind `free_now`, `available_in_seconds`, `available_in` `{hours,minutes,seconds}` (paused leases do not block; open prepaid orders add to FIFO ETA)
- `POST /v1/booking/orders` — create (idempotent on `external_order_id`); echoes `external_order_id`, `duration_minutes`, `console_kind`, `status`, `queue_position`, `queue_eta_seconds`, `redeem_code`, `order_id`. Optional `require_free_now`, `amount`/`currency` (display-only).
- `GET /v1/booking/orders` — list (`?status=open`, and/or `?ids=a,b,c` external order ids for batch sync, max 200)
- `GET /v1/booking/orders/{id}` — by internal `order_id` or `external_order_id`
- `POST /v1/booking/orders/{id}/cancel` — only while `open` (else **409** `BOOKING_NOT_CANCELLABLE`)

### Customer session status (additive fields on every order response)

Every order object (create / get / list) also carries a read-only, customer-facing lifecycle so GameVault can show progress and a live countdown without touching leases:

| Field | Meaning |
| --- | --- |
| `phase` | `queued` (paid, waiting for staff Accept) · `live` (session running) · `paused` (customer disconnected, time banked; console held for `rejoin_seconds`) · `reconnecting` (customer re-requested, waiting for staff Accept) · `completed` (all time used) · `ended` (revoked early by staff) · `cancelled` · `expired` (open order passed `expires_at`) |
| `seconds_remaining` | live: countdown to `session.ends_at`; paused / reconnecting: banked seconds; terminal phases: `0` |
| `server_time` | server UTC clock (`…Z`) — clients should compute `skew = server_time - local_now` and run the countdown against `session.ends_at` |
| `session` | `null` until the order is accepted. Otherwise `{lease_id, lease_status, started_at, ends_at, finished_at, seconds_remaining, last_heartbeat_at}` |

- `session.started_at` is the **first** Accept time (stays the same across pause/resume); `ends_at` is only set while `live`; `finished_at` is only set for terminal phases.
- Terminal phases (`completed`, `ended`, `cancelled`, `expired`) never change again — callers may stop polling.
- All timestamps are UTC with a trailing `Z`. Read-only: calling these endpoints never changes leases or orders.
- If admin "purge session data" removed the lease row, a `consumed` order reports `ended` with `session: null` (nothing is running; it is not "time used up").
- **Pause / rejoin hold:** when a session pauses (customer disconnects or heartbeat lapses), the console stays reserved for that customer for `PAUSE_REJOIN_GRACE_SEC` (default `120`). `session.rejoin_seconds` counts that window down while `phase=paused`. After it hits `0` the console shows as free for anyone (`/v1/booking/availability` `free_now`, `blocking_seconds` drop the hold); the original customer keeps their banked time and resumes once a console is free. Set `0` to disable the hold.

Dashboard: **Open prepaid orders** list + Accept dropdown links an open order (minutes from order → mark `consumed`). Banked resume Accept does **not** consume a website order.
