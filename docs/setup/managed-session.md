# Managed PS5 sessions (session-server)

Use this when multiple PCs share one PS5 and you want the Chromebox web server to control connection secrets, Tailscale access, and session duration.

## Components

1. **session-server** (Docker on Chromebox `192.168.1.7:18080`) — admin UI + API
2. **Tailscale** — Chromebox advertises the PS5 LAN subnet; clients join with ephemeral auth keys
3. **Chiaki-ng** — `--session-server <url>` (works with or without `--opengl`)

## Operator setup

1. Follow [Chromebox setup](../../scripts/setup-chromebox-ssh.md)
2. Deploy with `scripts/push-chiaki-stack.bat` (stack `chiaki-ps5`)
3. Open the admin UI at `http://192.168.1.7:18080/`
4. **PS5 console config**: host / `rp_regist_key` / morning (`rp_key`) / PIN / default lease minutes
5. **Tailscale (for Chiaki clients)**: paste a Tailscale **API access token** (`tskey-api-…`), set tailnet + tag, mode = Real. Optional: set Public base URL (LAN now, HTTPS domain later).  
   You can also seed the same values in `/opt/chiaki-ps5/.env`; the dashboard **overrides** `.env` when saved.
6. On each client PC: launch Chiaki with `--session-server http://192.168.1.7:18080`  
   (Windows clients auto-start Tailscale, then join with a **one-time** auth key minted by the server)

## Behaviour

- First launch registers a device and shows a unique `system_username` (e.g. `chiaki-a1b2c3`)
- Session request returns PS5 config + Tailscale auth key **in memory only** (nothing permanent in Chiaki.conf)
- If PS5 is busy, client shows countdown until the active lease ends
- During an active session, Chiaki shows reminders at **10 / 5 / 2 / 1 minutes** left
- Admin can **+15 / +30 min** or **Revoke** from the dashboard
- On quit / expiry / revoke: Chiaki stops the stream, ends the lease, and **disconnects Tailscale** (`logout` + `down`). Tailscale stays disconnected until the next lease grant joins again with a fresh auth key.

## PS5 auto-capture

`ps5-capture` (`auto_capture/`, host port **18082**) talks to the console ActRemoteLink agent and can fill account id + PIN.

Admin sync (after capture is up):

```http
POST /v1/admin/console/sync-from-capture?include_pin=true
```

You still need `rp_regist_key` + morning (`rp_key`) stored on the server from a completed Chiaki registration. Local test notes: `auto_capture/README.md`.

## Security (client must not keep secrets)

When launched with `--session-server`:

- Chiaki **never writes** PS5 host / regist key / morning / PIN / lease data to disk
- Device id + device token stay **in memory only** (re-register each launch)
- Existing `registered_hosts` / linked manual hosts / auto-connect MAC are wiped on start
- UI registration and console-PIN save are blocked
- After stream teardown (or PC sleep), in-memory PS5 secrets are scrubbed and Tailscale logs out
- Only the session-server **URL** may remain in settings

Server-side: keep Chromebox passwords out of git; revoke devices/leases from the admin UI anytime.
