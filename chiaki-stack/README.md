# chiaki-ps5 Portainer stack

Single Docker Compose / Portainer stack for this job:

| Service | Container | Host port | Role |
|---|---|---|---|
| `session-server` | `chiaki-session-server` | **18080** | Timed leases, PS5 secrets, Tailscale keys, admin UI |
| `client-dist` | `chiaki-client-dist` | **18081** | Download page + shareable Windows client zip |
| `ps5-capture` | `chiaki-ps5-capture` | **18082** | ActRemoteLink auto-capture (PIN / account id) via host network |

Stack / project name: **`chiaki-ps5`**  
Remote dir: **`/opt/chiaki-ps5`**

## Deploy / update

From repo root on Windows:

```bat
scripts\build-chiaki-share.bat
scripts\push-chiaki-stack.bat -PrepareWheels -BuildClient
```

```powershell
# 1) Install tools/deps, build chiaki.exe, package shareable client
.\scripts\build-chiaki-share.ps1

# 2) Push whole stack to Chromebox (same Portainer stack every time)
.\scripts\push-chiaki-stack.ps1 -PrepareWheels -BuildClient

# Password auth (env only — never commit):
$env:CHROMEBOX_SSH_PASS = '***'
.\scripts\push-chiaki-stack.ps1 -PrepareWheels
Remove-Item Env:CHROMEBOX_SSH_PASS
```

`.bat` wrappers bypass PowerShell execution-policy issues (`-ExecutionPolicy Bypass`).

In Portainer: **Stacks → chiaki-ps5** (files under `/opt/chiaki-ps5`).

See also [docs/setup/share-and-deploy.md](../docs/setup/share-and-deploy.md).
