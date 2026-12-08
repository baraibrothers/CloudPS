# PS5 auto-capture (ActRemoteLink)

Captures Chiaki-needed identity fields from the PS5 (account id + Remote Play PIN) via ActRemoteLink payloads already in this folder.

## Safe commands (used by API)

1. `start` — load agent if needed  
2. `current` / `users` — read-only  
3. `prepare-pin` — read-only prep + account id  
4. `pin` — generate PIN (shows on PS5 notification; we also get it over the network)

**Not exposed:** `set-id`, `fake-signin` (account modification).

## Local test (this PC → PS5 `192.168.1.21`)

PS5 must already be running a bin loader on **TCP 9021** (otherwise `start` fails with connection refused).

```powershell
Set-Location "C:\Scripts\chiaki-ng-main\chiaki-ng-main\auto_capture"
py --version
Test-NetConnection 192.168.1.21 -Port 9021
py .\actremotelink_sender.py --host 192.168.1.21 start
py .\actremotelink_sender.py --host 192.168.1.21 --no-send current
py .\actremotelink_sender.py --host 192.168.1.21 pin
```

HTTP wrapper (same ELFs via Docker/API):

```powershell
py -m pip install -r requirements.txt
$env:PS5_HOST = "192.168.1.21"
py -m uvicorn server:app --host 127.0.0.1 --port 18082
Invoke-RestMethod http://127.0.0.1:18082/health
Invoke-RestMethod -Method Post http://127.0.0.1:18082/v1/agent/start
Invoke-RestMethod http://127.0.0.1:18082/v1/ps5/current
Invoke-RestMethod -Method Post http://127.0.0.1:18082/v1/ps5/prepare-pin
Invoke-RestMethod -Method Post "http://127.0.0.1:18082/v1/ps5/pin/wait?timeout_sec=60"
```

## Docker (same stack `chiaki-ps5`)

Needs **host network** so the container can reach the PS5 LAN ports `9021` / `31337` (Chromebox). See `chiaki-stack/docker-compose.yml` service `ps5-capture` on host port **18082**.
