# Managed PS5 sessions (session-server)

Use this when multiple PCs share one PS5 and you want the Chromebox web server to control connection secrets, Tailscale access, and session duration.

## Components

1. **session-server** (public `https://cloudps5.knightflix.in`, LAN `192.168.1.7:18080`) — admin UI + API
2. **Tailscale** — Chromebox advertises the PS5 LAN subnet; clients join with a stored auth key
3. **Chiaki-ng** — `--session-server <url>` (works with or without `--opengl`)

## Operator setup

1. Follow [Chromebox setup](../../scripts/setup-chromebox-ssh.md)
2. Deploy with `scripts/push-chiaki-stack.bat` (stack `chiaki-ps5`)
3. Open the admin UI at `https://cloudps5.knightflix.in/` (LAN fallback `http://192.168.1.7:18080/`)
4. **PS5 console config**: host / `rp_regist_key` / morning (`rp_key`) / PIN / default lease minutes
5. **Tailscale (for Chiaki clients)**: paste a Tailscale **auth key** (`tskey-auth-…`) — prefer **reusable + ephemeral + preauthorized** (tag optional). Set Mode = Real. Set **Public base URL** to `https://cloudps5.knightflix.in`.  
   No API access token (`tskey-api-…`) is required for clients to join. You can also seed `TAILSCALE_AUTH_KEY` in `/opt/chiaki-ps5/.env`; the dashboard **overrides** `.env` when saved.
6. On each client PC: run `Chiaki-PS5.bat` (not bare `chiaki.exe`). The launcher fetches  
   `chiaki.sessionServerUrl` from the shared Knightflix config  
   [`Button.json`](https://raw.githubusercontent.com/baraibrothers/Button-config/refs/heads/main/Button.json)  
   (fallback `https://cloudps5.knightflix.in`), installs/starts Tailscale, then joins with the  
   **auth key** the server hands out on grant. Change the session URL in that JSON without rebuilding the client.

## Behaviour

- First launch registers a device and shows a unique `system_username` (e.g. `chiaki-a1b2c3`)
- Session request only succeeds if a console is **online** (host IP reachable) and free; it reserves that console and creates a **pending** lease (`HTTP 202`). If the PS5 is offline → `503` (no time allocation).
- Dashboard **Consoles** table shows live AVAILABLE / IN USE / OFFLINE (refreshed by ping).
- Admin **Accept** (set minutes) → re-checks console online, captures PIN (PS5), hands the stored Tailscale auth key, activates the lease
- Chiaki polls until grant (`HTTP 200`), then joins Tailscale and streams (secrets **in memory only**)
- Admin can **Deny** a pending request (no PIN / no Tailscale key)
- Multiple consoles: kinds `ps5` / `ps4_pro` (`POST /v1/admin/consoles`); today typically one PS5
- If another device holds pending/active, client shows busy
- During an active session, Chiaki shows reminders at **10 / 5 / 2 / 1 minutes** left
- Admin can **+15 / +30 min** or **Revoke** an active lease
- On quit / expiry / revoke: Chiaki stops the stream, ends the lease, and **disconnects Tailscale** (`logout` + `down`)

## PS5 auto-capture

`ps5-capture` (`auto_capture/`, host port **18082**) talks to the console ActRemoteLink agent and fills account id + PIN.

Capture runs on **admin Accept** (not when the client first opens the app). Flow: `start` → `current` → `prepare-pin` → `pin`.

Admin can still force a sync:

```http
POST /v1/admin/console/sync-from-capture?include_pin=true
```

Capture supplies **Host**, **PSN Account-ID**, and **Remote Play PIN** (same labels as Chiaki’s register screen). Chiaki can then **ephemeral-register** in memory (does not save to Chiaki.conf) and stream. After the first success it uploads regist/morning to the server so later leases skip re-register. You may still paste regist/morning manually if you already have them. Tailnet must be real (not `example.com`), Mode=Real, ACL tag allowed. PS5 bin loader on **:9021**. Local checklist: `auto_capture/README.md`.

## Security (client must not keep secrets)

When launched with `--session-server`:

- Chiaki **never writes** PS5 host / regist key / morning / PIN / lease data to disk
- Device id + device token stay **in memory only** (re-register each launch)
- Existing `registered_hosts` / linked manual hosts / auto-connect MAC are wiped on start
- UI registration and console-PIN save are blocked
- After stream teardown (or PC sleep), in-memory PS5 secrets are scrubbed and Tailscale logs out
- Only the session-server **URL** may remain in settings

Server-side: keep Chromebox passwords out of git; revoke devices/leases from the admin UI anytime.
