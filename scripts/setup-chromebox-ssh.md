# Chromebox session-server setup

Target host: `192.168.1.7` (i7 Chromebox) with Portainer + Docker.

## 1. SSH access (do not put passwords in git)

Preferred: SSH key.

```bash
ssh-keygen -t ed25519 -f ~/.ssh/chiaki_chromebox -N ""
ssh-copy-id -i ~/.ssh/chiaki_chromebox.pub root@192.168.1.7
ssh -i ~/.ssh/chiaki_chromebox root@192.168.1.7 'echo ok'
```

Password fallback for deploy scripts only via local env (never commit):

```powershell
$env:CHROMEBOX_SSH_PASS = '***'   # local shell only
# optional: install sshpass / use interactive OpenSSH prompt
```

## 2. Tailscale on Chromebox (subnet router to PS5)

1. Install Tailscale on the Chromebox.
2. Advertise the LAN route that contains the PS5, e.g.:

```bash
sudo tailscale up --advertise-routes=192.168.1.0/24 --accept-routes
```

3. In the Tailscale admin console, **approve** the subnet route.
4. Create ACL tag `tag:chiaki-session` for ephemeral client nodes.
5. Create a Tailscale **API access token** for the session-server (`TAILSCALE_API_KEY`) with permission to create auth keys and delete devices.

## 3. Portainer stack

1. Deploy once with the script (creates `/opt/chiaki-session-server`).
2. In Portainer → **Stacks** → add/import from `/opt/chiaki-session-server/docker-compose.yml` (or point compose path there).
3. Stack name suggestion: `chiaki-session`.
4. Edit `.env` on the host:

```bash
ssh root@192.168.1.7
nano /opt/chiaki-session-server/.env
```

Set at least:

- `ADMIN_PASSWORD`
- `ADMIN_SESSION_SECRET`
- `TAILSCALE_API_KEY`
- `TAILSCALE_TAILNET`
- `PUBLIC_BASE_URL=https://cloudps5.knightflix.in`

## 4. Deploy fresh builds

From the repo root on your workstation:

```powershell
# Offline-friendly: download Linux wheels first (needed when Docker build DNS fails)
.\scripts\prepare-session-server-wheels.ps1

# Preferred if SSH key is installed:
.\scripts\deploy-session-server.ps1

# Windows password auth (password via env only — never commit):
$env:CHROMEBOX_SSH_PASS = '***'
python .\scripts\_deploy_chromebox_once.py
Remove-Item Env:CHROMEBOX_SSH_PASS
```

```bash
./scripts/deploy-session-server.sh
```

Smoke check: `https://cloudps5.knightflix.in/health` (or LAN `http://192.168.1.7:18080/health`). Container port 8080 is published as host **18080**.

## 5. Configure PS5 secrets (admin UI)

1. Open `https://cloudps5.knightflix.in/`
2. Login with `ADMIN_PASSWORD`
3. Enter PS5 host (LAN IP reachable via subnet route), `rp_regist_key`, `rp_key`/morning, default lease minutes
4. Save — clients never store these values

## 6. Client PCs

1. Install Tailscale.
2. Build/run Chiaki-ng with managed session URL, e.g. `--session-server https://cloudps5.knightflix.in`
3. First launch registers a device (`system_username` like `chiaki-a1b2c3`) — revoke anytime from the admin UI.
