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
