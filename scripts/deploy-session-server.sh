#!/usr/bin/env bash
# Build and ship session-server to Chromebox. Never commit Chromebox passwords.
set -euo pipefail

HOST="${CHROMEBOX_HOST:-192.168.1.7}"
USER="${CHROMEBOX_USER:-root}"
REMOTE_DIR="${CHROMEBOX_REMOTE_DIR:-/opt/chiaki-session-server}"
REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOCAL_DIR="$REPO_ROOT/session-server"
TARGET="${USER}@${HOST}"

if [[ ! -d "$LOCAL_DIR" ]]; then
  echo "Missing $LOCAL_DIR" >&2
  exit 1
fi

SSH=(ssh -o StrictHostKeyChecking=accept-new)
SCP=(scp -o StrictHostKeyChecking=accept-new)
if [[ -n "${CHROMEBOX_SSH_PASS:-}" ]] && command -v sshpass >/dev/null 2>&1; then
  export SSHPASS="$CHROMEBOX_SSH_PASS"
  SSH=(sshpass -e ssh -o StrictHostKeyChecking=accept-new)
  SCP=(sshpass -e scp -o StrictHostKeyChecking=accept-new)
fi

echo "Deploy target: ${TARGET}:${REMOTE_DIR}"
"${SSH[@]}" "$TARGET" "mkdir -p '$REMOTE_DIR'"
STAGING=/tmp/chiaki-session-server-staging
"${SSH[@]}" "$TARGET" "rm -rf '$STAGING' && mkdir -p '$STAGING'"
"${SCP[@]}" -r "$LOCAL_DIR" "${TARGET}:${STAGING}/"

"${SSH[@]}" "$TARGET" bash -s <<EOF
set -euo pipefail
if [ -f '$REMOTE_DIR/.env' ]; then cp '$REMOTE_DIR/.env' /tmp/chiaki-session.env.bak; fi
mkdir -p '$REMOTE_DIR'
if command -v rsync >/dev/null 2>&1; then
  rsync -a --delete --exclude '.env' --exclude '__pycache__' --exclude '.pytest_cache' '$STAGING/session-server/' '$REMOTE_DIR/'
else
  rm -rf '$REMOTE_DIR/app' '$REMOTE_DIR/tests'
  cp -a '$STAGING/session-server/.' '$REMOTE_DIR/'
fi
if [ -f /tmp/chiaki-session.env.bak ]; then mv /tmp/chiaki-session.env.bak '$REMOTE_DIR/.env'; fi
if [ ! -f '$REMOTE_DIR/.env' ] && [ -f '$REMOTE_DIR/.env.example' ]; then
  cp '$REMOTE_DIR/.env.example' '$REMOTE_DIR/.env'
  echo 'Created .env from example — edit ADMIN_PASSWORD and Tailscale keys'
fi
rm -rf '$STAGING'
cd '$REMOTE_DIR'
docker compose up -d --build
EOF

sleep 3
curl -fsS "http://${HOST}:18080/health" || echo "Health check pending — inspect Portainer / docker compose ps"
echo "Admin UI: http://${HOST}:18080/"
