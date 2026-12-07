# Managed session manual checklist

## Server

- [x] `pytest` in `session-server/` (12 tests)
- [x] Deploy to Chromebox (`/opt/chiaki-session-server`)
- [x] Health: `http://192.168.1.7:18080/health` → `{"status":"ok"}`
- [x] Device register returns `system_username`
- [ ] Admin login at `http://192.168.1.7:18080/` (change `ADMIN_PASSWORD` in `.env`)
- [ ] Save PS5 host + regist/morning keys in admin UI
- [ ] Set `TAILSCALE_API_KEY` / `TAILSCALE_TAILNET` and set `TAILSCALE_MOCK=false`

## Client (after Chiaki rebuild)

- [ ] `chiaki-ng.exe --session-server http://192.168.1.7:18080`
- [ ] `chiaki-ng.exe --opengl --session-server http://192.168.1.7:18080`
- [ ] First launch shows assigned username
- [ ] Second PC while busy shows countdown
- [ ] Admin +15/+30 extends; heartbeat picks up new `ends_at`
- [ ] Admin revoke disconnects client
- [ ] Confirm `%APPDATA%\Chiaki\Chiaki.conf` has no server regist/morning/Tailscale auth keys
