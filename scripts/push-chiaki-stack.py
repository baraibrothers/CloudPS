#!/usr/bin/env python3
"""Push chiaki-ps5 stack to Chromebox. Password via CHROMEBOX_SSH_PASS only."""
from __future__ import annotations

import os
import pathlib
import sys
import tarfile
import time
from io import BytesIO
from urllib.request import urlopen

import paramiko

HOST = os.environ.get("CHROMEBOX_HOST", "192.168.1.7")
PASSWORD = os.environ.get("CHROMEBOX_SSH_PASS")
REMOTE = os.environ.get("CHROMEBOX_REMOTE_DIR", "/opt/chiaki-ps5")
STACK = os.environ.get("CHIAKI_STACK_NAME", "chiaki-ps5")

if not PASSWORD:
    print("Set CHROMEBOX_SSH_PASS", file=sys.stderr)
    sys.exit(1)

REPO = pathlib.Path(__file__).resolve().parents[1]
STACK_DIR = REPO / "chiaki-stack"
SERVER_DIR = REPO / "session-server"
CAPTURE_DIR = REPO / "auto_capture"
CLIENT_ZIP = STACK_DIR / "client-files" / "chiaki-ng-share.zip"

SKIP_DIRS = {"__pycache__", ".pytest_cache", ".venv", "wheels"}


def add_tree(tar: tarfile.TarFile, root: pathlib.Path, arc_prefix: str) -> int:
    n = 0
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if set(rel.parts) & SKIP_DIRS:
            continue
        if path.name == ".env":
            continue
        # Large share zip uploaded separately (already compressed).
        if path.resolve() == CLIENT_ZIP.resolve():
            continue
        tar.add(path, arcname=f"{arc_prefix}/{str(rel).replace(chr(92), '/')}")
        n += 1
    return n


def run(client: paramiko.SSHClient, cmds: str, label: str) -> int:
    print(f"--- {label} ---", flush=True)
    _, stdout, stderr = client.exec_command(cmds, get_pty=True)
    channel = stdout.channel
    while True:
        while channel.recv_ready():
            sys.stdout.write(channel.recv(4096).decode(errors="replace"))
            sys.stdout.flush()
        while channel.recv_stderr_ready():
            sys.stderr.write(channel.recv_stderr(4096).decode(errors="replace"))
            sys.stderr.flush()
        if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
            break
        time.sleep(0.2)
    # drain leftovers
    while channel.recv_ready():
        sys.stdout.write(channel.recv(4096).decode(errors="replace"))
    while channel.recv_stderr_ready():
        sys.stderr.write(channel.recv_stderr(4096).decode(errors="replace"))
    code = channel.recv_exit_status()
    leftover = stderr.read().decode(errors="replace")
    if leftover.strip():
        print(leftover, file=sys.stderr, flush=True)
    print(f"--- {label} exit={code} ---", flush=True)
    return code


def main() -> int:
    if not STACK_DIR.is_dir() or not SERVER_DIR.is_dir():
        print("Missing chiaki-stack/ or session-server/", file=sys.stderr)
        return 1

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, username="root", password=PASSWORD, timeout=20, banner_timeout=30, auth_timeout=30)
    print(f"ssh connected → {HOST}", flush=True)

    # Online builds: Docker DNS so pip can reach PyPI
    dns_code = run(
        client,
        r"""
set -e
mkdir -p /etc/docker
NEED_RESTART=0
if [ ! -f /etc/docker/daemon.json ]; then
  printf '%s\n' '{"dns":["8.8.8.8","1.1.1.1"]}' > /etc/docker/daemon.json
  NEED_RESTART=1
elif ! grep -q '"dns"' /etc/docker/daemon.json 2>/dev/null; then
  python3 - <<'PY'
import json
from pathlib import Path
p = Path("/etc/docker/daemon.json")
data = json.loads(p.read_text() or "{}")
data["dns"] = ["8.8.8.8", "1.1.1.1"]
p.write_text(json.dumps(data, indent=2) + "\n")
print("updated docker dns")
PY
  NEED_RESTART=1
fi
if [ "$NEED_RESTART" = "1" ]; then
  systemctl restart docker || service docker restart || true
  sleep 3
fi
getent hosts pypi.org || true
docker info >/dev/null && echo docker_ok
""",
        "docker-dns",
    )
    if dns_code != 0:
        print("warning: docker dns step failed; continuing", flush=True)

    print("packing sources (excluding share zip + wheels)...", flush=True)
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=3) as tar:
        n1 = add_tree(tar, STACK_DIR, "chiaki-stack")
        n2 = add_tree(tar, SERVER_DIR, "session-server")
        n3 = add_tree(tar, CAPTURE_DIR, "auto_capture") if CAPTURE_DIR.is_dir() else 0
    size = buf.tell()
    buf.seek(0)
    print(f"archive: {n1 + n2 + n3} files, {size / 1e6:.1f} MB", flush=True)

    sftp = client.open_sftp()
    run(client, f"mkdir -p {REMOTE} {REMOTE}/client-files /tmp", "mkdir")
    _, stdout, _ = client.exec_command(f"test -f {REMOTE}/.env && echo yes || echo no")
    if stdout.read().decode().strip() == "yes":
        run(client, f"cp {REMOTE}/.env /tmp/chiaki-ps5.env.bak", "backup-env")
    run(
        client,
        f"if [ ! -f {REMOTE}/.env ] && [ -f /opt/chiaki-session-server/.env ]; "
        f"then mkdir -p {REMOTE}; cp /opt/chiaki-session-server/.env {REMOTE}/.env; fi",
        "migrate-env",
    )

    remote_tar = "/tmp/chiaki-ps5.tgz"

    def _progress(transferred: int, total: int) -> None:
        if total <= 0:
            return
        if transferred == total or transferred % (8 * 1024 * 1024) < 32768:
            print(f"  upload {transferred / 1e6:.1f}/{total / 1e6:.1f} MB", flush=True)

    print(f"uploading {remote_tar} ...", flush=True)
    sftp.putfo(buf, remote_tar, callback=_progress)
    print("uploaded archive", flush=True)

    if CLIENT_ZIP.is_file():
        remote_zip = f"{REMOTE}/client-files/chiaki-ng-share.zip"
        print(f"uploading client zip ({CLIENT_ZIP.stat().st_size / 1e6:.1f} MB) ...", flush=True)
        sftp.put(str(CLIENT_ZIP), remote_zip, callback=_progress)
        print("uploaded client zip", flush=True)

    sftp.close()

    code = run(
        client,
        f"""
set -e
STACK='{REMOTE}'
NAME='{STACK}'
tar -xzf {remote_tar} -C /tmp
rsync -a --delete --exclude '.env' --exclude 'client-files/chiaki-ng-share.zip' /tmp/chiaki-stack/ "$STACK/"
mkdir -p "$STACK/session-server" "$STACK/client-files"
rsync -a --delete --exclude '.env' --exclude '__pycache__' --exclude '.pytest_cache' --exclude '.venv' --exclude 'wheels' \
  /tmp/session-server/ "$STACK/session-server/"
mkdir -p "$STACK/auto_capture"
if [ -d /tmp/auto_capture ]; then
  rsync -a --delete --exclude '__pycache__' --exclude '.venv' --exclude 'wheels' /tmp/auto_capture/ "$STACK/auto_capture/"
fi
if [ -f /tmp/chiaki-ps5.env.bak ]; then mv /tmp/chiaki-ps5.env.bak "$STACK/.env"; fi
if [ ! -f "$STACK/.env" ] && [ -f "$STACK/.env.example" ]; then cp "$STACK/.env.example" "$STACK/.env"; fi

echo "cleaning old chiaki residue (containers/images; keep .env + session-data volume)..."
# Legacy standalone stack (old path) — stop and remove the directory so it cannot shadow ports.
if [ -d /opt/chiaki-session-server ]; then
  (cd /opt/chiaki-session-server && docker compose down --remove-orphans 2>/dev/null || true)
  rm -rf /opt/chiaki-session-server
  echo "removed /opt/chiaki-session-server"
fi
# Tear down project containers + orphans (do NOT use -v — preserves Tailscale/console SQLite).
docker compose -p "$NAME" down --remove-orphans 2>/dev/null || true
for c in chiaki-session-server chiaki-client-dist chiaki-ps5-capture; do
  docker rm -f "$c" 2>/dev/null || true
done
# Drop previous image tags so the next build cannot reuse a stale :latest by accident.
docker image rm -f chiaki-session-server:latest chiaki-ps5-capture:latest 2>/dev/null || true
# Dangling layers from prior rebuilds
docker image prune -f >/dev/null 2>&1 || true

cd "$STACK"
echo "building chiaki-ps5 (fresh images, no cache)..."
docker compose -p "$NAME" build --no-cache --pull session-server ps5-capture
# Recreate containers from the images we just built (no second --build that can confuse cache).
docker compose -p "$NAME" up -d --force-recreate --remove-orphans
docker compose -p "$NAME" ps
rm -f {remote_tar}
rm -rf /tmp/chiaki-stack /tmp/session-server /tmp/auto_capture
""",
        "compose-up",
    )
    client.close()

    if code != 0:
        return code

    time.sleep(4)
    try:
        with urlopen(f"http://{HOST}:18080/health", timeout=15) as resp:
            print("health:", resp.read().decode(), flush=True)
    except Exception as exc:  # noqa: BLE001
        print("health check pending:", exc, flush=True)
    try:
        with urlopen(f"http://{HOST}:18081/", timeout=15) as resp:
            print("client-dist status:", resp.status, flush=True)
    except Exception as exc:  # noqa: BLE001
        print("client-dist pending:", exc, flush=True)
    try:
        with urlopen(f"http://{HOST}:18082/health", timeout=15) as resp:
            print("ps5-capture:", resp.read().decode(), flush=True)
    except Exception as exc:  # noqa: BLE001
        print("ps5-capture pending:", exc, flush=True)

    print(f"Portainer stack: {STACK}", flush=True)
    print(f"Admin UI:        http://{HOST}:18080/", flush=True)
    print(f"Client download: http://{HOST}:18081/", flush=True)
    print(f"PS5 capture:     http://{HOST}:18082/health", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
