# Running a server

The reference is [`docs/design/10-operations.md`](../design/10-operations.md): deployment shapes, production checks, every
background task, observability and capacity. This page has what an operator needs most. All settings are documented in
[`.env.example`](../../.env.example).

## Before you invite others

1. Put a reverse proxy with TLS in front. The container listens on `127.0.0.1:8000`. Switch response buffering off for
   `/api/v1/stream`, `/api/v1/chat/` and `/api/v1/ai/strategy`, and list the proxy in `SQ_TRUSTED_PROXIES`.
2. Set `SQ_ENV=production`, `SQ_SECRET_KEY` (`make secret-key` prints one), `SQ_PUBLIC_URL` and `SQ_REGISTRATION_MODE`. The server refuses to start in production without them.
3. Set `SQ_ADMIN_USERNAME` and `SQ_ADMIN_PASSWORD` for the first start. Registering never makes an administrator in production.
4. Read the terms of the market-data sources you use. They are public endpoints without a contract, meant for people and not for
   redistribution. `SQ_MARKET_DATA_MODE=synthetic` runs entirely without them.
5. Run **one process**. Never use `--workers` or a second replica.

## Administration pages

Administrators see **Admin** in the navigation: users (role, status, token allowance, password reset), invites, *Registration and limits* (settings that can
change while the server runs), shared model providers with their use per user, the state of the market-data sources,
the job queue and the audit log.

Disabling a user signs them out and ends their work in progress at once: jobs, agent runs, copilot answers and
strategy builds. Their data is kept, their bots and agents rest and go on when you enable the user again.

## When somebody forgets their password

There is no reset by e-mail: users ask you. Make sure that the request really comes from that user, then:

1. Open **Admin → Users**, the menu of the user's row, **Reset password**, and confirm.
2. Copy the temporary password. It is shown only once and is valid for 72 hours. If it is lost or expired, reset again.
3. Pass it on in a way nobody else can read. After signing in with it, the user can do nothing but choose a new password.

The reset also ends a lock after failed sign-ins. All sessions of the user end and their API tokens are revoked, so scripts need new
tokens. Accounts, strategies, bots and agents are not touched and keep running. The audit log records who reset which user.

You change your own password under **Settings → Password and sessions**. If you forgot it, another administrator can reset it. If there is no other
administrator, use the command line on the server; it works for every user and while the server runs:

```bash
make reset-password USERNAME=ada                                   # run it with the same SQ_DATA_DIR as the server
docker compose exec app python scripts/reset_password.py ada       # with Docker
```

It prints the temporary password. Changing `SQ_ADMIN_PASSWORD` does not help: it only counts when the account is created.

## Back up

The backup may run while the server does. It copies the database consistently, checks the copy and creates a directory per backup.
The files can be read by the user who made the backup only; keep it that way when you copy them elsewhere:

```bash
make backup BACKUP_DIR=/var/backups/slothquant
```

It reads the same settings as the server, so run it with the same `SQ_DATA_DIR`. If you set `SQ_SECRET_KEY`, keep the key with your deployment
configuration, **apart from the backups**. Without it the stored model keys cannot be decrypted; everything else remains usable.

To change that key, put the new one in front of the old one, separated by a comma, and restart. The new key encrypts from then on.
Keys stored earlier still need the old one, so leave it there until the users have entered their model keys again.

To restore, stop the server and restore into a data directory that has no database:

```bash
cd backend
SQ_DATA_DIR=/srv/slothquant/data uv run python scripts/backup.py restore /var/backups/slothquant/slothquant-<stamp>
```

The commands for Docker are in the [operations design](../design/10-operations.md#3-data-migrations-backups).

## Upgrade

1. Make a backup.
2. Get the new version and rebuild: `docker compose up -d --build`; or `make install build` and restart your process.
3. The database is migrated at start-up. There are no downgrades: to go back, restore the backup with the old version.

Run `make audit` now and then: it looks the exact versions of all dependencies up in the public vulnerability databases. When it names a
package, get a newer version of the platform or update that package in the lockfile.

## Health

`GET /api/v1/health` answers `{"status": "ok", ...}` when the database works. After a start its `market_data` is `connecting` for up to
eight seconds: pages open, prices follow, and trading, bots and jobs begin when it is decided whether the prices are real or generated. If quotes are missing, look at **Admin → Market
data**: a source that refuses requests is left alone for a while and is tried again later. Do not work around that.
