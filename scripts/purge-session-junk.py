#!/usr/bin/env python3
"""Delete junk devices/leases/audit on Chromebox session DB. Keeps console + Tailscale settings.

Uses CHROMEBOX_SSH_PASS (or prompts via push-chiaki-stack.ps1 wrapper).
"""
from __future__ import annotations

import os
import sys

import paramiko

HOST = os.environ.get("CHROMEBOX_HOST", "192.168.1.7")
PASSWORD = os.environ.get("CHROMEBOX_SSH_PASS")
USER = os.environ.get("CHROMEBOX_SSH_USER", "root")

if not PASSWORD:
    print("Set CHROMEBOX_SSH_PASS", file=sys.stderr)
    sys.exit(1)

REMOTE = r"""
set -e
docker exec chiaki-session-server python - <<'PY'
import sqlite3
db = "/data/session.db"
con = sqlite3.connect(db)
cur = con.cursor()
counts = {}
for table in ("leases", "devices", "audit_logs"):
    cur.execute(f"SELECT COUNT(*) FROM {table}")
    before = cur.fetchone()[0]
    cur.execute(f"DELETE FROM {table}")
    counts[table] = (before, cur.rowcount if cur.rowcount >= 0 else before)
con.commit()
cur.execute("SELECT COUNT(*) FROM console_config")
cc = cur.fetchone()[0]
cur.execute("SELECT COUNT(*) FROM server_settings")
ss = cur.fetchone()[0]
con.close()
print("purged", counts, "kept console_config=", cc, "server_settings=", ss)
PY
"""


def main() -> int:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, username=USER, password=PASSWORD, timeout=20)
    try:
        _, stdout, stderr = client.exec_command(REMOTE, get_pty=True)
        out = stdout.read().decode(errors="replace")
        err = stderr.read().decode(errors="replace")
        code = stdout.channel.recv_exit_status()
        if out.strip():
            print(out.strip())
        if err.strip():
            print(err.strip(), file=sys.stderr)
        return code
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
