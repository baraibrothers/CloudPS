# Managed PS5 sessions (session-server)

Use this when multiple PCs share one PS5 and you want the Chromebox web server to control connection secrets, Tailscale access, and session duration.

## Components

1. **session-server** (Docker on Chromebox `192.168.1.7:18080`) — admin UI + API
2. **Tailscale** — Chromebox advertises the PS5 LAN subnet; clients join with ephemeral auth keys
3. **Chiaki-ng** — `--session-server <url>` (works with or without `--opengl`)

## Operator setup

1. Follow [Chromebox setup](../../scripts/setup-chromebox-ssh.md)
2. Deploy with `scripts/deploy-session-server.ps1`
3. Open the admin UI, set PS5 host / `rp_regist_key` / morning (`rp_key`) / default lease minutes
4. On each client PC: launch Chiaki with `--session-server http://192.168.1.7:18080`  
   (Windows clients auto-start Tailscale, or download/install it on first use, then join with the server auth key; UAC may appear once)

## Behaviour

- First launch registers a device and shows a unique `system_username` (e.g. `chiaki-a1b2c3`)
- Session request returns PS5 config + Tailscale auth key **in memory only** (nothing permanent in Chiaki.conf)
- If PS5 is busy, client shows countdown until the active lease ends
- During an active session, Chiaki shows reminders at **10 / 5 / 2 / 1 minutes** left
- Admin can **+15 / +30 min** or **Revoke** from the dashboard
- On quit / expiry / revoke: Chiaki stops the stream, ends the lease, and logs out of Tailscale

## PS5 auto-capture

`ps5-capture` (`auto_capture/`, host port **18082**) talks to the console ActRemoteLink agent and can fill account id + PIN.

Admin sync (after capture is up):

```http
POST /v1/admin/console/sync-from-capture?include_pin=true
```

You still need `rp_regist_key` + morning (`rp_key`) stored on the server from a completed Chiaki registration. Local test notes: `auto_capture/README.md`.

## Security

- Do not store Chromebox root passwords in git
- Do not put PS5 regist/morning keys in Chiaki.conf when managed mode is used
- Revoke devices or leases anytime from the admin UI
