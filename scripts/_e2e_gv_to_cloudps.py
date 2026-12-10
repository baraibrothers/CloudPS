#!/usr/bin/env python3
"""Run GameVault-api → CloudPS booking E2E on Chromebox (needs CHROMEBOX_SSH_PASS)."""
from __future__ import annotations

import json
import os
import sys
import time
import uuid

import paramiko

HOST = os.environ.get("CHROMEBOX_HOST", "192.168.1.7")
PASSWORD = os.environ.get("CHROMEBOX_SSH_PASS") or os.environ.get("GAMEXVAULT_SSH_PASSWORD")
if not PASSWORD:
    print("Set CHROMEBOX_SSH_PASS", file=sys.stderr)
    sys.exit(1)

REMOTE_JS = r'''
const http = require('http');
const https = require('https');
const { URL } = require('url');
const crypto = require('crypto');

const base = (process.env.CLOUDPS_SESSION_URL || '').replace(/\/$/, '');
const key = process.env.CLOUDPS_BOOKING_API_KEY || '';
console.log('url=', base);
console.log('key_loaded=', key ? 'yes' : 'no');
if (!base || !key) process.exit(2);

function call(method, path, body) {
  return new Promise((resolve, reject) => {
    const u = new URL(base + path);
    const lib = u.protocol === 'https:' ? https : http;
    const payload = body === undefined ? null : JSON.stringify(body);
    const req = lib.request(
      {
        hostname: u.hostname,
        port: u.port || (u.protocol === 'https:' ? 443 : 80),
        path: u.pathname + u.search,
        method,
        headers: {
          'X-Booking-Key': key,
          'Content-Type': 'application/json',
          ...(payload ? { 'Content-Length': Buffer.byteLength(payload) } : {}),
        },
        timeout: 15000,
      },
      (res) => {
        let raw = '';
        res.on('data', (c) => (raw += c));
        res.on('end', () => {
          let data = {};
          try { data = raw ? JSON.parse(raw) : {}; } catch { data = { raw }; }
          resolve({ code: res.statusCode, data });
        });
      }
    );
    req.on('error', reject);
    if (payload) req.write(payload);
    req.end();
  });
}

(async () => {
  const av = await call('GET', '/v1/booking/availability');
  const rows = av.data.consoles || av.data.kinds || [];
  console.log('availability', av.code, rows.map((x) => [x.kind, x.free_now]));
  if (av.code !== 200) process.exit(3);

  const ext = 'gv-e2e-from-api-' + crypto.randomBytes(5).toString('hex');
  const created = await call('POST', '/v1/booking/orders', {
    external_order_id: ext,
    console_kind: 'ps5',
    duration_minutes: 45,
    customer_label: 'gamexvault-api-e2e',
    amount: '99',
    currency: 'INR',
  });
  console.log('create', created.code, created.data.status, created.data.order_id, created.data.redeem_code, created.data.queue_eta_seconds);
  if (created.code !== 200 || created.data.status !== 'open') process.exit(4);

  const got = await call('GET', '/v1/booking/orders/' + encodeURIComponent(ext));
  console.log('get', got.code, got.data.external_order_id, got.data.status);

  const cancelled = await call('POST', '/v1/booking/orders/' + created.data.order_id + '/cancel', {});
  console.log('cancel', cancelled.code, cancelled.data.status);
  if (cancelled.code !== 200 || cancelled.data.status !== 'cancelled') process.exit(5);

  const bad = await new Promise((resolve, reject) => {
    const u = new URL(base + '/v1/booking/availability');
    const lib = u.protocol === 'https:' ? https : http;
    const req = lib.request(
      {
        hostname: u.hostname,
        port: u.port || (u.protocol === 'https:' ? 443 : 80),
        path: u.pathname,
        method: 'GET',
        headers: { 'X-Booking-Key': 'wrong' },
        timeout: 10000,
      },
      (res) => {
        let raw = '';
        res.on('data', (c) => (raw += c));
        res.on('end', () => resolve({ code: res.statusCode, raw }));
      }
    );
    req.on('error', reject);
    req.end();
  });
  console.log('unauth', bad.code, bad.raw);
  if (bad.code !== 401 || !String(bad.raw).includes('BOOKING_UNAUTHORIZED')) process.exit(6);
  console.log('E2E_PASS');
})().catch((e) => { console.error(e); process.exit(1); });
'''


def main() -> int:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        HOST,
        username="root",
        password=PASSWORD,
        timeout=20,
        allow_agent=False,
        look_for_keys=False,
    )
    sftp = client.open_sftp()
    with sftp.file("/tmp/gv_cloudps_e2e.js", "w") as f:
        f.write(REMOTE_JS)
    sftp.close()

    cmd = (
        "docker cp /tmp/gv_cloudps_e2e.js gamexvault-api:/tmp/gv_cloudps_e2e.js && "
        "docker exec gamexvault-api node /tmp/gv_cloudps_e2e.js"
    )
    _, stdout, stderr = client.exec_command(cmd, timeout=90)
    out = stdout.read().decode()
    err = stderr.read().decode()
    code = stdout.channel.recv_exit_status()
    client.close()
    sys.stdout.write(out)
    if err.strip():
        sys.stderr.write(err)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
