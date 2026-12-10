# Project notes

Working memory for this **CloudPS** managed-session fork. Agents must read these before development and append feature details after changes.

| File | Purpose |
|---|---|
| [FEATURES.md](FEATURES.md) | Append-only log of features and major workflow changes |
| [SESSION-LOG.md](SESSION-LOG.md) | Decisions, paths, ops gotchas |
| [09-data-isolation-and-deploy.md](09-data-isolation-and-deploy.md) | Durable `/var/lib/cloudps` + `.env` contract; booking-safe pushes |

Related first-party docs (also read before development):

- `docs/setup/` — install, config, managed session, share/deploy
- `chiaki-stack/README.md` — Portainer stack `cloudps`
- `session-server/README.md` — lease/admin API
