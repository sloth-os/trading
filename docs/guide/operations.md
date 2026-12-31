# Running a server

The reference is [`docs/design/10-operations.md`](../design/10-operations.md): deployment shapes, production checks, every
background task, observability and capacity. This page has what an operator needs most. All settings are documented in
[`.env.example`](../../.env.example).

## Before you invite others

1. Put a reverse proxy with TLS in front. The container listens on `127.0.0.1:8000`. Switch response buffering off for
   `/api/v1/stream`, `/api/v1/chat/` and `/api/v1/ai/strategy`, and list the proxy in `SQ_TRUSTED_PROXIES`; otherwise
   the audit log and the limits per address see the proxy instead of the people behind it. See [the cookies](#cookies-behind-a-reverse-proxy).
2. Set `SQ_ENV=production`, `SQ_SECRET_KEY`, `SQ_PUBLIC_URL` and `SQ_REGISTRATION_MODE`. The server refuses to start in production without them.
   `make secret-key` prints a key; on a machine with Docker only, `openssl rand -base64 32 | tr '+/' '-_'` does the same.
3. Set `SQ_ADMIN_USERNAME` and `SQ_ADMIN_PASSWORD` for the first start. Registering never makes an administrator in production.
4. Read the terms of the market-data sources you use. They are public endpoints without a contract, meant for people and not for
   redistribution. `SQ_MARKET_DATA_MODE=synthetic` runs entirely without them.
5. If the server is open to everybody, set `SQ_PASSWORD_MIN_LENGTH=15`: the password is the only factor. Existing passwords stay valid.
6. Run **one process**. Never use `--workers` or a second replica. One process carries a class: with thirty members of a competition and all their pages
   open, the pages show a new session after little more than a second ([measured](../design/10-operations.md#a-class-with-open-pages) on a machine with 4 cores).

### Cookies behind a reverse proxy

When `SQ_PUBLIC_URL` starts with `https://`, the cookies are called `__Host-sq_session` and `__Host-sq_browser`. Browsers accept such names only
from a TLS address, for the whole host and without a domain. So:

- Give the platform a host name of its own, not a path below another site.
- Let the proxy pass `Set-Cookie` unchanged. Rules that rewrite the path or the domain of cookies (`proxy_cookie_path`,
  `proxy_cookie_domain` in nginx) make every sign-in fail: the server answers 200, and the next request is not signed in.
- After an update from a version with the cookie `sq_session`, or after switching to TLS, everybody signs in once more.

## Administration pages

Administrators see **Admin** in the navigation: users (role, status, token allowance, password reset), invites, *Registration and limits* (settings that can
change while the server runs), shared model providers with their use per user, the state of the market-data sources and the kind of the prices,
the job queue and the audit log. The filters of the last two take a part of a name, such as `login` or `backtest`.

A value that you change under *Registration and limits* counts at once and **wins over the configuration of the server**, also after a restart: with *Open* chosen
there, `SQ_REGISTRATION_MODE=invite` has no effect. The page marks such a setting and names the value of the installation. Set it back to that value, and the setting follows the
configuration again. When the server starts, its log names the settings that win.

Disabling a user signs them out and ends their work in progress at once: jobs, agent runs, copilot answers and
strategy builds. Their data is kept, their bots and agents rest and go on when you enable the user again.

## Shared models and their cost

A shared provider (**Admin → Model providers**) can be used by everybody and is paid for by you. Tokens on it count against a daily allowance per user, which starts again at
midnight UTC. Users' own providers and the demo model are never counted.

| Where | Empty | 0 | Another number |
|---|---|---|---|
| *Registration and limits → Daily token allowance on shared providers*, for everybody (`SQ_LLM_DEFAULT_DAILY_TOKEN_LIMIT`) | not possible | **no limit** | tokens per user and day |
| *Users*, menu of a row, *Set daily token allowance*, for one person | the value for everybody | **no use of shared providers at all** | tokens of this user per day |

## Inviting people

With *By invitation* under *Registration and limits*, or `SQ_REGISTRATION_MODE=invite` as long as nothing else is chosen there, nobody registers without a code. **Admin → Invites → New invitation**
makes one: say for how many accounts it is good (1 to 500) and for how long. The code and a link that fills it in are shown only once. For a class or a team
make one invitation for all of them and hand out the same link. The list shows how many accounts were made with each invitation, and *Who used it* in
the menu of its row names them. Revoking an invitation stops further registrations; accounts that exist stay.

## When somebody forgets their password

There is no reset by e-mail: users ask you. Make sure that the request really comes from that user, then:

1. Open **Admin → Users**, the menu of the user's row, **Reset password**, and confirm with your own password.
2. Copy the temporary password. It is shown only once and is valid for 72 hours. If it is lost or expired, reset again.
3. Pass it on in a way nobody else can read. After signing in with it, the user can do nothing but choose a new password.

The reset also ends a lock after failed sign-ins. All sessions of the user end and their API tokens are revoked, so scripts need new
tokens. Accounts, strategies, bots and agents are not touched and keep running. The audit log records who reset which user, with the names of both.
An answer of a model that is just being written runs to its end.

You change your own password under **Settings → Password and sessions**. If you forgot it, another administrator can reset it. If there is no other
administrator, use the command line on the server; it works for every user and while the server runs:

```bash
make reset-password USERNAME=ada                                   # run it with the same SQ_DATA_DIR as the server
docker compose exec app python scripts/reset_password.py ada       # with Docker
```

It prints the temporary password. Changing `SQ_ADMIN_PASSWORD` does not help: it only counts when the account is created.

## Failed sign-ins

After 8 wrong passwords an account is locked for 15 minutes, after the next 8 for an hour, then for six hours each time, until somebody
signs in with the right one. Browsers in which the user signed in before are not affected by this lock; they have one of their own.
A user who is locked out in a new browser can use an old one, wait, or ask you for a reset, which ends the lock.
The answer never says that an account is locked, because that would tell strangers which names exist.
This also means that a stranger who knows a user name can keep its owner from signing in with a new browser, for up to six hours after the last guess.

New passwords are compared with a list of common ones on the server, not with collections of stolen passwords. There is no second factor.

**Many people behind one address**, as in a school or an office, share these limits: 30 failed sign-ins in five
minutes, 300 sign-ins in five minutes altogether, and 120 registrations per hour. Successful sign-ins do not count
towards the 30, and while registration is by invitation, registrations with one do not count towards the 120. Whoever
is over a limit reads *Too many requests* and can try again a little later.

**Admin → Audit log** shows the attempts: filter by `login_failed`. One entry counts the attempts on one account from one address in a quarter
of an hour. Many entries with *Unknown name* or many accounts from few addresses mean that somebody is trying names and passwords; block the addresses at the
proxy. A name that does not exist is not stored, because people sometimes type their password there. Wrong passwords of signed-in users
are `user.password_refused`. Refused requests are also in the server's log, as lines that begin with `refused`.

## How long entries are kept

Once a day the server deletes audit entries older than 365 days, notifications read more than 180 days ago and headlines that no source has listed for 90 days.
Change this with `SQ_RETENTION_AUDIT_DAYS`, `SQ_RETENTION_NOTIFICATIONS_DAYS` and `SQ_RETENTION_NEWS_DAYS`; `0` keeps them. Audit entries contain
network addresses: keep them only as long as you need them. When somebody deletes their account, the entry of the deletion keeps the user name,
and what administrators did to the account still shows it. What the user did, and failed sign-ins to the account, stay without a name.

The values that an account in the live market gets every five minutes are deleted after 30 days, except in competitions of up to two weeks. The value
at each close stays for good. There is no setting for this.

## Back up

The backup may run while the server does. It copies the database consistently, checks the copy and creates a directory per backup.
The files can be read by the user who made the backup only; keep it that way when you copy them elsewhere:

```bash
make backup BACKUP_DIR=/var/backups/slothquant
```

It reads the same settings as the server, so run it with the same `SQ_DATA_DIR`. If the server generated its key, the backup contains it as
`secret.key`: whoever has such a backup can read the stored model keys. If you set `SQ_SECRET_KEY`, keep the key with your deployment
configuration, **apart from the backups**. Without it the stored model keys cannot be decrypted; everything else remains usable.

To restore, stop the server and restore into a data directory that has no database:

```bash
cd backend
SQ_DATA_DIR=/srv/slothquant/data uv run python scripts/backup.py restore /var/backups/slothquant/slothquant-<stamp>
```

The commands for Docker are in the [operations design](../design/10-operations.md#3-data-migrations-backups).
With a PostgreSQL server ([when and how](../design/10-operations.md#postgresql)) use `pg_dump` instead and keep the key as described here.

## Change the master key

Do this when the key may have become known, or as often as your rules ask. Nobody has to enter a model key again.

1. Put the new key (`make secret-key`) in front of the old one, separated by a comma, `SQ_SECRET_KEY=<new>,<old>`, and restart. The old key is
   the previous value of `SQ_SECRET_KEY`, or the content of `secret.key` in the data directory if you never set one.
2. Encrypt the stored keys again. The server may run, and an interrupted run can be repeated:

   ```bash
   make reencrypt-secrets                                          # with the same SQ_SECRET_KEY and SQ_DATA_DIR as the server
   docker compose exec app python scripts/reencrypt_secrets.py     # with Docker
   ```

3. When it ends without an error, remove the old key, `SQ_SECRET_KEY=<new>`, delete `secret.key` if there was one, and restart.

The script prints how many keys it changed. If it reports secrets that cannot be opened, a key is missing: add it at the end of the list and
run it again. Backups made before the change still need the old key, so keep it apart as long as you keep them.

## Upgrade

1. Make a backup.
2. Get the new version and rebuild: `docker compose up -d --build`; or `make install build` and restart your process.
3. The database is migrated at start-up. There are no downgrades: to go back, restore the backup with the old version.

Run `make audit` now and then: it looks the exact versions of all dependencies up in the public vulnerability databases. When it names a
package, get a newer version of the platform or update that package in the lockfile.

The days and hours of the New York Stock Exchange come with the platform: a table until the end of 2027, and the
standing holiday rules after it. Closures that nobody planned, such as a day of mourning, are unknown to it until
`backend/scripts/gen_calendar.py` has been run again; do that once a year. The script needs the package
`exchange_calendars`, which the platform does not install; its first lines show the two commands that run it in an
environment of its own.

## Health

`GET /api/v1/health` answers `{"status": "ok", ...}` when the database works. After a start its `market_data` is `connecting` for up to
eight seconds: pages open, prices follow, and trading, bots and jobs begin when it is decided whether the prices are real or generated. If quotes are missing, look at **Admin → Market
data**: a source that refuses requests is left alone for a while and is tried again later. Do not work around that. While no source has prices, `sources_answering` is `false` and every page says so; prices keep their last value and
orders wait. A restart does not help and is not needed: the server goes on by itself.

With a PostgreSQL server the answer is 503 while the database is away. Look after the database only: the application goes on by itself when it is
back ([what happens meanwhile](../design/10-operations.md#postgresql)).

## Real and generated prices

An account is only ever valued and traded at the kind of prices it was opened with. `SQ_MARKET_DATA_MODE` chooses the kind:

| Setting | Prices |
|---|---|
| `auto` (default) | real as soon as an account in use trades at real prices, also when the network is not up yet at the start. A new server asks the sources for up to eight seconds and generates prices if none answers |
| `live` | real only |
| `synthetic` | generated only, without any network |
| `hybrid` | real, and generated ones for symbols without a source. **For demonstrations only**: one account mixes invented and real prices, so its results mean nothing. A symbol keeps its kind while an account holds it |

**A new server that started without network.** It asks the sources again in the background and changes to real prices by itself, unless an
account has traded real symbols such as `AAPL` at generated prices by then. In that case administrators get a notification: *Admin → Market data*
says how many accounts are concerned and has the button *Change to real prices*. The change is final for this server, also after restarts.

**What a change means.** Accounts of the other kind stand still: no orders, fills, valuations, bots, agents or rankings. Their owners see the last
values and the reason, and can close the account or reset it, which starts it again at the present prices. Nothing is lost: when you set
`SQ_MARKET_DATA_MODE` back and restart, these accounts go on, and the sessions in between are closed at their own prices. Accounts that only
hold generated instruments (`SYN-…`) never stand still for this reason.

**After the update to this version** the kind of existing accounts is recognized from the price of their first order. Check the numbers under *Admin → Market data* once.
