# CloudPS Portainer stack

Single Docker Compose / Portainer stack for this job:

| Service | Container | Host port | Role |
|---|---|---|---|
| `session-server` | `cloudps-session-server` | **18080** | Timed leases, PS5 secrets, Tailscale keys, admin UI |
| `client-dist` | `cloudps-client-dist` | **18081** | Download page + shareable Windows client zip |
| `ps5-capture` | `cloudps-ps5-capture` | **18082** | ActRemoteLink auto-capture (PIN / account id) via host network |

Stack / project name: **`cloudps`**  
Remote dir: **`/opt/cloudps`** (replaceable code)  
Durable data: **`/var/lib/cloudps`** → `/data` (`session.db`: leases, prepaid booking queue, consoles, settings)  
Secrets: **`/opt/cloudps/.env`** (never overwritten by push; includes `BOOKING_API_KEY`)  
Legacy named volumes `cloudps-session-data` / `chiaki-ps5_session-data` migrate once into `/var/lib/cloudps` and are left unpruned.

## Deploy / update

From repo root on Windows:

```bat
scripts\build-chiaki-share.bat
scripts\push-chiaki-stack.bat -BuildClient
```

```powershell
# 1) Install tools/deps, build CloudPS.exe, package shareable client
.\scripts\build-chiaki-share.ps1

# 2) Push whole stack to Chromebox (same Portainer stack every time)
.\scripts\push-chiaki-stack.ps1 -BuildClient

# Password auth (env only — never commit); prompts once if unset:
$env:CHROMEBOX_SSH_PASS = '***'
.\scripts\push-chiaki-stack.ps1
Remove-Item Env:CHROMEBOX_SSH_PASS
```

`.bat` wrappers bypass PowerShell execution-policy issues (`-ExecutionPolicy Bypass`).

In Portainer: **Stacks → cloudps** (files under `/opt/cloudps`).

See also [docs/setup/share-and-deploy.md](../docs/setup/share-and-deploy.md).
