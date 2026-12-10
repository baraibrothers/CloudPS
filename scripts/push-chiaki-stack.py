#!/usr/bin/env python3
"""Push CloudPS stack to Chromebox. Password via CHROMEBOX_SSH_PASS only.

Safe-update contract (immutable):
- Replace /opt/cloudps code + rebuild/retag images + recreate containers only
- NEVER wipe /var/lib/cloudps (session.db: leases, prepaid booking queue, consoles, settings)
- NEVER overwrite /opt/cloudps/.env once it exists (BOOKING_API_KEY, admin secrets, Tailscale seeds)
- NEVER docker compose down -v / volume prune / system prune --volumes
- NEVER upload a local .env or SQLite into the remote tree as a replacement
"""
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
REMOTE = os.environ.get("CHROMEBOX_REMOTE_DIR", "/opt/cloudps")
REMOTE_DATA_DIR = os.environ.get("CLOUDPS_REMOTE_DATA_DIR", "/var/lib/cloudps")
STACK = os.environ.get("CHIAKI_STACK_NAME", os.environ.get("CLOUDPS_STACK_NAME", "cloudps"))
PUBLIC_BASE = os.environ.get("CLOUDPS_PUBLIC_BASE", "https://cloudps5.knightflix.in").rstrip("/")
LEGACY_VOLUMES = ("cloudps-session-data", "chiaki-ps5_session-data")
HOST_CANDIDATES = []
for h in (
    HOST,
    os.environ.get("CHROMEBOX_HOST"),
    "192.168.1.7",
    "100.103.71.87",
):
    if h and h.strip() and h.strip() not in HOST_CANDIDATES:
        HOST_CANDIDATES.append(h.strip())

if not PASSWORD:
    print("Set CHROMEBOX_SSH_PASS", file=sys.stderr)
    sys.exit(1)

if REMOTE.rstrip("/") in (REMOTE_DATA_DIR.rstrip("/"), "/var/lib/cloudps"):
    print("CHROMEBOX_REMOTE_DIR must not equal the durable data dir", file=sys.stderr)
    sys.exit(1)

REPO = pathlib.Path(__file__).resolve().parents[1]
STACK_DIR = REPO / "chiaki-stack"
SERVER_DIR = REPO / "session-server"
CAPTURE_DIR = REPO / "auto_capture"
CLIENT_ZIP = STACK_DIR / "client-files" / "cloudps-share.zip"
SKIP_UPLOAD_NAMES = {"cloudps-share.zip", "chiaki-ng-share.zip"}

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
        # Large share zips uploaded separately (already compressed).
        if path.name in SKIP_UPLOAD_NAMES or path.suffix.lower() == ".zip":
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


def tcp_open(host: str, port: int = 22, timeout: float = 3.0) -> bool:
    import socket

    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def connect_ssh() -> tuple[paramiko.SSHClient, str]:
    last_err: Exception | None = None
    for host in HOST_CANDIDATES:
        if not tcp_open(host, 22, 3.0):
            print(f"skip {host}:22 (tcp closed)", flush=True)
            continue
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                host,
                username="root",
                password=PASSWORD,
                timeout=30,
                banner_timeout=45,
                auth_timeout=45,
                allow_agent=False,
                look_for_keys=False,
            )
            transport = client.get_transport()
            if transport is not None:
                transport.set_keepalive(20)
            print(f"ssh connected → {host}", flush=True)
            return client, host
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            print(f"ssh failed {host}: {exc}", flush=True)
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass
    raise RuntimeError(
        f"SSH unreachable for {', '.join(HOST_CANDIDATES)}. "
        "Join Tailscale with haos 192.168.1.0/24 routes, or set CHROMEBOX_HOST."
    ) from last_err


def _progress(transferred: int, total: int) -> None:
    if total <= 0:
        return
    if transferred == total or transferred % (8 * 1024 * 1024) < 32768:
        print(f"  upload {transferred / 1e6:.1f}/{total / 1e6:.1f} MB", flush=True)


def sftp_put_with_retry(
    local_path: pathlib.Path | None,
    remote_path: str,
    *,
    fileobj: BytesIO | None = None,
    attempts: int = 6,
) -> paramiko.SSHClient:
    """Upload a large file with reconnect retries (Tailscale hops drop long SFTP)."""
    global HOST
    last_err: Exception | None = None
    client: paramiko.SSHClient | None = None
    for attempt in range(1, attempts + 1):
        try:
            if client is None:
                client, host = connect_ssh()
                HOST = host
            sftp = client.open_sftp()
            try:
                if fileobj is not None:
                    fileobj.seek(0)
                    print(f"uploading {remote_path} (attempt {attempt}/{attempts}) ...", flush=True)
                    sftp.putfo(fileobj, remote_path, callback=_progress)
                else:
                    assert local_path is not None
                    print(
                        f"uploading {remote_path} ({local_path.stat().st_size / 1e6:.1f} MB) "
                        f"(attempt {attempt}/{attempts}) ...",
                        flush=True,
                    )
                    sftp.put(str(local_path), remote_path, callback=_progress)
            finally:
                try:
                    sftp.close()
                except Exception:  # noqa: BLE001
                    pass
            print(f"uploaded {remote_path}", flush=True)
            return client
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            print(f"upload failed ({remote_path}) attempt {attempt}: {exc}", flush=True)
            if client is not None:
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass
                client = None
            time.sleep(min(2 * attempt, 12))
    raise RuntimeError(f"upload failed after {attempts} attempts: {remote_path}") from last_err


def main() -> int:
    if not STACK_DIR.is_dir() or not SERVER_DIR.is_dir():
        print("Missing chiaki-stack/ or session-server/", file=sys.stderr)
        return 1

    client, host = connect_ssh()
    global HOST
    HOST = host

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

    run(client, f"mkdir -p {REMOTE} {REMOTE}/client-files /tmp", "mkdir")
    _, stdout, _ = client.exec_command(f"test -f {REMOTE}/.env && echo yes || echo no")
    if stdout.read().decode().strip() == "yes":
        run(client, f"cp {REMOTE}/.env /tmp/cloudps.env.bak", "backup-env")
    run(
        client,
        f"mkdir -p {REMOTE}; "
        f"if [ ! -f {REMOTE}/.env ] && [ -f /opt/chiaki-ps5/.env ]; then cp /opt/chiaki-ps5/.env {REMOTE}/.env; fi; "
        f"if [ ! -f {REMOTE}/.env ] && [ -f /opt/chiaki-session-server/.env ]; then cp /opt/chiaki-session-server/.env {REMOTE}/.env; fi",
        "migrate-env",
    )

    remote_tar = "/tmp/cloudps.tgz"
    # Close before large uploads so retries get a clean transport.
    try:
        client.close()
    except Exception:  # noqa: BLE001
        pass

    client = sftp_put_with_retry(None, remote_tar, fileobj=buf)
    if CLIENT_ZIP.is_file():
        remote_zip = f"{REMOTE}/client-files/cloudps-share.zip"
        client = sftp_put_with_retry(CLIENT_ZIP, remote_zip)

    code = run(
        client,
        f"""
set -e
STACK='{REMOTE}'
DATA='{REMOTE_DATA_DIR}'
NAME='{STACK}'
if [ "$STACK" = "$DATA" ] || [ "$STACK" = "/var/lib/cloudps" ]; then
  echo "Refusing to sync code into durable data dir $DATA" >&2
  exit 1
fi
tar -xzf {remote_tar} -C /tmp
# Preserve share zips on Chromebox (release script owns versioned archives; this push
# does not upload .zip trees). Never wipe cloudps-share.zip or cloudps-share-X.Y.Z.zip.
rsync -a --delete --exclude '.env' \
  --exclude 'client-files/cloudps-share.zip' \
  --exclude 'client-files/chiaki-ng-share.zip' \
  --exclude 'client-files/cloudps-share-*.zip' \
  /tmp/chiaki-stack/ "$STACK/"
mkdir -p "$STACK/session-server" "$STACK/client-files"
rsync -a --delete --exclude '.env' --exclude '__pycache__' --exclude '.pytest_cache' --exclude '.venv' --exclude 'wheels' \
  /tmp/session-server/ "$STACK/session-server/"
mkdir -p "$STACK/auto_capture"
if [ -d /tmp/auto_capture ]; then
  rsync -a --delete --exclude '__pycache__' --exclude '.venv' --exclude 'wheels' /tmp/auto_capture/ "$STACK/auto_capture/"
fi
# Preserve existing .env forever (BOOKING_API_KEY, admin secrets). Seed from example only if missing.
if [ -f /tmp/cloudps.env.bak ]; then mv /tmp/cloudps.env.bak "$STACK/.env"; fi
if [ ! -f "$STACK/.env" ] && [ -f "$STACK/.env.example" ]; then cp "$STACK/.env.example" "$STACK/.env"; fi

echo "ensuring durable data dir $DATA (never wiped by deploy)..."
mkdir -p "$DATA"
# One-time migrate from legacy Docker named volumes into the bind-mount path.
if [ ! -f "$DATA/session.db" ]; then
  for VOL in {' '.join(LEGACY_VOLUMES)}; do
    if docker volume inspect "$VOL" >/dev/null 2>&1; then
      echo "Migrating durable SQLite from volume $VOL -> $DATA"
      docker run --rm -v "$VOL":/from -v "$DATA":/to alpine:3.20 sh -c 'cp -a /from/. /to/'
      break
    fi
  done
fi

echo "cleaning old CloudPS/chiaki residue (containers/images; keep .env + $DATA)..."
for legacy in /opt/chiaki-session-server /opt/chiaki-ps5; do
  if [ -d "$legacy" ] && [ "$legacy" != "$STACK" ]; then
    (cd "$legacy" && docker compose down --remove-orphans 2>/dev/null || true)
  fi
done
# Tear down old + new project names (do NOT use -v — never delete volumes).
docker compose -p cloudps down --remove-orphans 2>/dev/null || true
docker compose -p chiaki-ps5 down --remove-orphans 2>/dev/null || true
docker compose -p "$NAME" down --remove-orphans 2>/dev/null || true
for c in cloudps-session-server cloudps-client-dist cloudps-ps5-capture chiaki-session-server chiaki-client-dist chiaki-ps5-capture; do
  docker rm -f "$c" 2>/dev/null || true
done
docker image rm -f cloudps-session-server:latest cloudps-ps5-capture:latest chiaki-session-server:latest chiaki-ps5-capture:latest 2>/dev/null || true
docker image prune -f >/dev/null 2>&1 || true
# Hard safety: never volume prune / system prune --volumes

cd "$STACK"
echo "building CloudPS stack (fresh images, no cache)..."
docker compose -p "$NAME" build --no-cache --pull session-server ps5-capture
docker compose -p "$NAME" up -d --force-recreate --remove-orphans
docker compose -p "$NAME" ps

# Post-deploy: durable DB and booking key must still be present.
if [ ! -f "$DATA/session.db" ]; then
  echo "WARN: $DATA/session.db missing after recreate (fresh DB will be created on first boot)" >&2
else
  echo "durable DB ok: $DATA/session.db ($(wc -c < "$DATA/session.db") bytes)"
fi
if [ -f "$STACK/.env" ] && grep -q '^BOOKING_API_KEY=.' "$STACK/.env"; then
  echo "BOOKING_API_KEY present in $STACK/.env (value not printed)"
else
  echo "WARN: BOOKING_API_KEY missing/empty in $STACK/.env — GameVault booking will 401" >&2
fi

rm -f {remote_tar}
rm -rf /tmp/chiaki-stack /tmp/session-server /tmp/auto_capture
""",
        "compose-up",
    )
    client.close()

    if code != 0:
        return code

    time.sleep(4)
    for url in (f"http://{HOST}:18080/health", f"{PUBLIC_BASE}/health"):
        try:
            with urlopen(url, timeout=15) as resp:
                print(f"health ({url}):", resp.read().decode(), flush=True)
            break
        except Exception as exc:  # noqa: BLE001
            print("health check pending:", exc, flush=True)
    for url in (f"http://{HOST}:18081/", f"{PUBLIC_BASE}/download/"):
        try:
            with urlopen(url, timeout=15) as resp:
                print(f"client-dist ({url}):", resp.status, flush=True)
            break
        except Exception as exc:  # noqa: BLE001
            print("client-dist pending:", exc, flush=True)
    for url in (f"http://{HOST}:18082/health", f"{PUBLIC_BASE}/capture/health"):
        try:
            with urlopen(url, timeout=15) as resp:
                print(f"ps5-capture ({url}):", resp.read().decode(), flush=True)
            break
        except Exception as exc:  # noqa: BLE001
            print("ps5-capture pending:", exc, flush=True)

    print(f"Portainer stack: {STACK}", flush=True)
    print(f"Admin UI:        http://{HOST}:18080/  (public {PUBLIC_BASE}/)", flush=True)
    print(f"Client download: http://{HOST}:18081/  (public {PUBLIC_BASE}/download/)", flush=True)
    print(f"PS5 capture:     http://{HOST}:18082/health  (public {PUBLIC_BASE}/capture/health)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
