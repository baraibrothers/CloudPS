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


def add_tree(tar: tarfile.TarFile, root: pathlib.Path, arc_prefix: str) -> None:
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        parts = set(rel.parts)
        if parts & {"__pycache__", ".pytest_cache", ".venv"}:
            continue
        if path.name == ".env":
            continue
        tar.add(path, arcname=f"{arc_prefix}/{str(rel).replace(chr(92), '/')}")


def main() -> int:
    if not STACK_DIR.is_dir() or not SERVER_DIR.is_dir():
        print("Missing chiaki-stack/ or session-server/", file=sys.stderr)
        return 1

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, username="root", password=PASSWORD, timeout=20)
    print(f"ssh connected → {HOST}")

    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        add_tree(tar, STACK_DIR, "chiaki-stack")
        add_tree(tar, SERVER_DIR, "session-server")
        if CAPTURE_DIR.is_dir():
            add_tree(tar, CAPTURE_DIR, "auto_capture")
    buf.seek(0)

    sftp = client.open_sftp()
    client.exec_command(f"mkdir -p {REMOTE}")
    _, stdout, _ = client.exec_command(f"test -f {REMOTE}/.env && echo yes || echo no")
    if stdout.read().decode().strip() == "yes":
        client.exec_command(f"cp {REMOTE}/.env /tmp/chiaki-ps5.env.bak")
    # migrate previous single-container env
    client.exec_command(
        f"if [ ! -f {REMOTE}/.env ] && [ -f /opt/chiaki-session-server/.env ]; "
        f"then mkdir -p {REMOTE}; cp /opt/chiaki-session-server/.env {REMOTE}/.env; fi"
    )

    remote_tar = "/tmp/chiaki-ps5.tgz"
    with sftp.file(remote_tar, "wb") as rf:
        rf.write(buf.read())
    print("uploaded archive")

    cmds = f"""
set -e
STACK='{REMOTE}'
NAME='{STACK}'
mkdir -p "$STACK"
tar -xzf {remote_tar} -C /tmp
# compose root
rsync -a --delete --exclude '.env' /tmp/chiaki-stack/ "$STACK/"
# build context for session-server service
mkdir -p "$STACK/session-server"
rsync -a --delete --exclude '.env' --exclude '__pycache__' --exclude '.pytest_cache' --exclude '.venv' \
  /tmp/session-server/ "$STACK/session-server/"
mkdir -p "$STACK/auto_capture"
if [ -d /tmp/auto_capture ]; then
  rsync -a --delete --exclude '__pycache__' --exclude '.venv' /tmp/auto_capture/ "$STACK/auto_capture/"
fi
if [ -f /tmp/chiaki-ps5.env.bak ]; then mv /tmp/chiaki-ps5.env.bak "$STACK/.env"; fi
if [ ! -f "$STACK/.env" ] && [ -f "$STACK/.env.example" ]; then cp "$STACK/.env.example" "$STACK/.env"; fi
mkdir -p "$STACK/client-files"
# stop old standalone compose if still running under previous project path
if [ -d /opt/chiaki-session-server ]; then
  (cd /opt/chiaki-session-server && docker compose down 2>/dev/null || true)
fi
cd "$STACK"
docker compose -p "$NAME" up -d --build
docker compose -p "$NAME" ps
rm -f {remote_tar}
rm -rf /tmp/chiaki-stack /tmp/session-server /tmp/auto_capture
"""
    _, stdout, stderr = client.exec_command(cmds, get_pty=True)
    out = stdout.read().decode(errors="replace")
    err = stderr.read().decode(errors="replace")
    code = stdout.channel.recv_exit_status()
    print(out)
    if err.strip():
        print("STDERR:", err[-3000:])
    sftp.close()
    client.close()

    if code != 0:
        return code

    time.sleep(4)
    try:
        with urlopen(f"http://{HOST}:18080/health", timeout=15) as resp:
            print("health:", resp.read().decode())
    except Exception as exc:  # noqa: BLE001
        print("health check pending:", exc)
    try:
        with urlopen(f"http://{HOST}:18081/", timeout=15) as resp:
            print("client-dist status:", resp.status)
    except Exception as exc:  # noqa: BLE001
        print("client-dist pending:", exc)

    print(f"Portainer stack: {STACK}")
    print(f"Admin UI:        http://{HOST}:18080/")
    print(f"Client download: http://{HOST}:18081/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
