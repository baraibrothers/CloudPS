#!/usr/bin/env python3
"""One-shot Chromebox deploy. Password from CHROMEBOX_SSH_PASS env only."""
from __future__ import annotations

import os
import pathlib
import sys
import tarfile
from io import BytesIO

import paramiko

host = os.environ.get("CHROMEBOX_HOST", "192.168.1.7")
password = os.environ.get("CHROMEBOX_SSH_PASS")
if not password:
    print("Set CHROMEBOX_SSH_PASS", file=sys.stderr)
    sys.exit(1)

repo = pathlib.Path(__file__).resolve().parents[1]
local = repo / "session-server"
remote_dir = "/opt/chiaki-session-server"

client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
client.connect(host, username="root", password=password, timeout=20)
print("ssh connected")

buf = BytesIO()
with tarfile.open(fileobj=buf, mode="w:gz") as tar:
    for path in local.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(local)
        parts = set(rel.parts)
        if parts & {"__pycache__", ".pytest_cache", ".venv"}:
            continue
        if path.name == ".env":
            continue
        # Include wheels/ for offline pip inside Docker builds
        tar.add(path, arcname=str(rel).replace("\\", "/"))
buf.seek(0)

client.exec_command(f"mkdir -p {remote_dir}")
stdin, stdout, stderr = client.exec_command(f"test -f {remote_dir}/.env && echo yes || echo no")
has_env = stdout.read().decode().strip() == "yes"
if has_env:
    client.exec_command(f"cp {remote_dir}/.env /tmp/chiaki-session.env.bak")

sftp = client.open_sftp()
remote_tar = "/tmp/chiaki-session-server.tgz"
with sftp.file(remote_tar, "wb") as rf:
    rf.write(buf.read())
print("uploaded archive")

cmds = f"""
set -e
mkdir -p {remote_dir}
tar -xzf {remote_tar} -C {remote_dir}
if [ -f /tmp/chiaki-session.env.bak ]; then mv /tmp/chiaki-session.env.bak {remote_dir}/.env; fi
if [ ! -f {remote_dir}/.env ] && [ -f {remote_dir}/.env.example ]; then cp {remote_dir}/.env.example {remote_dir}/.env; fi
grep -q '^TAILSCALE_MOCK=' {remote_dir}/.env 2>/dev/null || echo 'TAILSCALE_MOCK=true' >> {remote_dir}/.env
cd {remote_dir}
if command -v docker >/dev/null 2>&1; then
  docker compose up -d --build
  docker compose ps
else
  echo DOCKER_MISSING
  exit 2
fi
rm -f {remote_tar}
"""
stdin, stdout, stderr = client.exec_command(cmds, get_pty=True)
out = stdout.read().decode(errors="replace")
err = stderr.read().decode(errors="replace")
code = stdout.channel.recv_exit_status()
print(out)
if err.strip():
    print("STDERR:", err[-4000:])
print("exit", code)
sftp.close()
client.close()
sys.exit(code)
