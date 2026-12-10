# 09 — CloudPS data isolation and safe deploy

Purpose: keep session leases, prepaid GameVault booking orders, console configs, admin settings, and secrets intact across CloudPS stack updates. Use before changing DB paths, compose mounts, or `push-chiaki-stack.*`.

**Status:** Chromebox booking API is live; durable state must survive every push the same way GameXVault’s `/var/lib/gamexvault` does. Treat that as a fixed product requirement — do not regress it.

Cursor always-on rule: `.cursor/rules/data-isolation.mdc`

## Why this exists

Image/code updates replace `/opt/cloudps`. If SQLite or `.env` lived only inside a replaceable tree (or a fresh empty volume), production would lose prepaid orders, leases, and `BOOKING_API_KEY`.

## Canonical production layout

| Concern | Host path | Container path |
| --- | --- | --- |
| App code (replaceable) | `/opt/cloudps` | image + synced tree |
| SQLite (leases, prepaid_orders, consoles, settings) | `/var/lib/cloudps/session.db` | `/data/session.db` |
| Secrets / runtime env | `/opt/cloudps/.env` | compose `environment` from `.env` |
| Client zip (CDN download) | `/opt/cloudps/client-files/` | nginx html (code tree; zip excluded from wipe on sync) |

`chiaki-stack/docker-compose.yml` bind-mounts `/var/lib/cloudps` → `/data`.

## What the pusher guarantees

Entry: `scripts/push-chiaki-stack.bat` → `.ps1` → `push-chiaki-stack.py`

- Rebuilds/replaces images and recreates containers only
- Syncs code to `/opt/cloudps` (rsync `--delete` on that tree only; **excludes** `.env`)
- Backs up and restores existing `.env` around sync
- Does **not** delete Docker volumes (`compose down` without `-v`)
- Does **not** wipe `/var/lib/cloudps`
- Does **not** overwrite `/opt/cloudps/.env` if it already exists
- One-time migrates legacy named volumes `cloudps-session-data` / `chiaki-ps5_session-data` into `/var/lib/cloudps` when `session.db` is missing
- After up: reports whether `session.db` exists and whether `BOOKING_API_KEY` is set (never prints the key)
- Explicitly never runs volume prune / system prune with `--volumes`

## Booking / prepaid data

- Table: `prepaid_orders` inside `session.db`
- Created by GameVault via `/v1/booking/*` after UPI APPROVE (`external_order_id` = GameVault `orders.id`)
- Admin **purge-session-data** deletes devices/leases/audit only — **never** prepaid orders
- Auth secret: `BOOKING_API_KEY` in `/opt/cloudps/.env` (mirror as GameVault `CLOUDPS_BOOKING_API_KEY`)

## Checklist before shipping path/deploy changes

1. Does a fresh empty `/var/lib/cloudps` still bootstrap safely for first install?
2. Does an existing `session.db` keep prepaid orders / consoles / settings after recreate?
3. Would renaming the mount open a **new empty** DB? If yes, add migration.
4. Does the pusher still refuse to touch `/var/lib/cloudps` and existing `.env`?
5. Are secrets still only in `/opt/cloudps/.env`, not baked into images or notes?

## Related files

- `scripts/push-chiaki-stack.py`, `chiaki-stack/docker-compose.yml`, `chiaki-stack/.env.example`
- `session-server/app/booking.py`, `session-server/app/models.py` (`PrepaidOrder`)
- GameVault: `/etc/gamexvault/gamexvault.env` (`CLOUDPS_*`), `notes/09-data-isolation-and-deploy.md` there
