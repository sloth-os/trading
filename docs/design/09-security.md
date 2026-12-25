# Security and Privacy

SlothQuant is multi-user software that stores credentials for third-party model APIs, makes outbound requests
to user-chosen URLs and lets language models trigger actions. No real money moves, but accounts, API keys and
the host's network are real assets. This document lists the threats considered and the control for each.

> Scope note: nobody independent has reviewed or attacked the platform. [Report 05](../research/05-security.md) compares it with
> OWASP, NIST and vendor guidance, requirement by requirement. `10-operations.md` lists the hardening an operator should add
> around the application (TLS termination, egress firewall, backups).

## 1. Assets and actors

| Asset | Why it matters |
|---|---|
| LLM API keys of users and of the operator | direct monetary value; the most sensitive data in the system |
| Sessions, passwords, personal API tokens | account takeover |
| The server's network position | user-supplied URLs could reach metadata services or internal hosts |
| Tenant data: accounts, orders, strategies, chats, agent journals | confidentiality between users |
| Simulation integrity: ledgers, leaderboard | fairness and trust in results |
| Operator resources: CPU, upstream data quotas, shared model budgets | availability, cost |

Actors: anonymous visitors, authenticated users (possibly malicious), administrators, the configured model
endpoints (untrusted: a user may point the platform at a server they control), public data sources and the text
they return (untrusted), and models themselves (their output is untrusted input).

## 2. Authentication and sessions

| Control | Detail |
|---|---|
| Passwords | Argon2id (64 MiB, 3 passes, 4 lanes), transparent re-hash on parameter changes; minimum length 10, maximum 256 bytes; refused with the reason at registration, at every change and for the bootstrap administrator: 41,517 common passwords (also with a few digits or signs around them), the name of the platform, of the user and of the e-mail address with little added, one repeated character or short piece, plain runs of digits, letters or keyboard rows and columns (`app/identity/passwords.py`; compared in lower case; source of the list in `THIRD_PARTY_NOTICES.md`) |
| Brute force | 8 failures (`SQ_LOGIN_MAX_FAILURES`) lock for 15 minutes (`SQ_LOGIN_LOCK_MINUTES`), the next round for 4 times and every further one for 24 times as long, until a right password. Per address (IPv6: per /64) 30 failed requests in five minutes; one that succeeds gives its token back, because a school or an office has one address for everybody. In addition 300 requests in five minutes that check a password at all, and 120 attempts to register per hour, of which those with a valid invitation do not count (`app/api/state.py`) |
| Known browsers | signing in leaves a random cookie `sq_browser` (hash stored, bound to the user, new value at each sign-in, at most 20 browsers per user, forgotten after a year without a sign-in and at a password reset). Such a browser has a counter and a lock of its own with the same rule, and the lock that others caused does not apply to it. The cookie alone opens nothing |
| Same answer | an unknown name, a wrong password and a locked account answer `401 invalid_credentials` with one text that mentions the lock, after the same password check (a dummy hash for unknown names) and the same statements. Only a known browser is told `403 account_locked` and how long to wait: whoever holds its cookie has signed in to the account before |
| Failed sign-ins | in the audit log with address and account, counted in one entry per account, address (IPv6: /64) and quarter of an hour; at most 100 entries in that time and one more for the rest. A name that no account has is never stored, because people type passwords there. The next sign-in says once how many attempts failed |
| Password again | field `current_password` for a new API token, a new e-mail address, a password change, and for administrators resetting a password and giving the administrator role; deleting the account asks too. Wrong answers count like failed sign-ins of the browser the session was started in |
| Sessions | opaque random tokens; only a SHA-256 hash is stored; the cookie is `HttpOnly`, `SameSite=Lax` and host-only; under TLS it is `Secure` and called `__Host-sq_session` (otherwise `sq_session`), which a neighbouring subdomain cannot plant; a cookie under the other name is cleared, not accepted. The same holds for the browser cookie. Sliding expiry (7 days) and absolute expiry (30 days); signing in ends the session whose cookie the browser presented, whoever it belonged to; password change revokes other sessions; users can list and revoke sessions; when somebody ends a session, its event streams end with it at once, so that the other tabs of the browser go to the sign-in page (those of a session that expires end within about a minute); disabling a user ends their sessions, event streams, jobs, agent runs and model requests in progress at once and suspends their bots, agents and playing replay worlds |
| CSRF | every cookie-authenticated unsafe request needs the per-session `X-CSRF-Token` header **and** passes an `Origin` check against the configured public origin; bearer-authenticated requests are exempt because browsers never attach them automatically |
| API tokens | `sqt_…` secrets shown once, stored hashed, scoped (`read`, `trade`, `quant`, `ai`; whatever makes the platform place orders needs `trade`, bots and executing agents included), revocable. They end after 90 days unless the user chooses 30 or 365 days or no end; the list marks those that end within a week. A password change ends all of them unless the user says otherwise. They can never reach credential, session, token, LLM-key or admin routes |
| Password reset | an administrator (cookie session and CSRF token, rate limited, never for their own account) or the operator's command line replaces a forgotten password by a random temporary one: 99 bits, shown once, only its hash stored, valid for 72 hours, never logged or audited. The reset clears the lock and the failure counter, ends every session and event stream of the user, revokes their API tokens and forgets their browsers; it is recorded in the audit log and leaves data, bots and agents alone. Until the user has chosen a new password, the central dependency (`current_principal` in `app/api/deps.py`) refuses every operation except reading `/auth/me`, changing the password and signing out. That the temporary password has expired is said only to a caller who presented the right one |
| Registration | `open`, `invite` or `closed`; an invite code is good for a number of accounts (1 unless the administrator says otherwise, at most 500), also when many register at the same moment, and expires; the administrator sees which accounts were made with it |
| Administrator bootstrap | from environment variables at start-up (`SQ_ADMIN_USERNAME`, `SQ_ADMIN_PASSWORD`); there is no default password. If the name already belongs to an ordinary user, that account is promoted only when the configured password is its own; otherwise the server refuses to start. Outside production the first registered user becomes the administrator, so that a local trial needs no configuration; in production registering never grants the role |

## 3. Authorization and tenant isolation

* Every tenant table carries `user_id`; routers obtain rows only through owned loaders that filter by the
  acting user, and a resource that belongs to someone else answers `404`, not `403`.
* The event stream delivers an event only to the user it is addressed to; broadcast events carry no tenant data.
* One exception: the members of a competition read its world, which is nobody's property. `app.sim.worlds.authorize_world` is
  the single place that decides on access to a world: owners read and control theirs; members, also withdrawn ones, read the
  world of their competition; its organizer and administrators read and move it; for everybody else it does not exist. Accounts, orders and
  positions stay private among members. The access tests cover every route that takes a world for an outsider, a member, a
  withdrawn member and the organizer.
* Public objects (gallery strategies, leaderboard entries) are explicit opt-ins and expose a
  reduced projection.
* Background work (jobs, bots, agents) runs with the owner's identity and the same owned loaders.
* Per-user quotas bound resource use: accounts, worlds, agents, bots, strategies, open orders, concurrent jobs,
  concurrent and daily model usage.

## 4. Outbound requests

**Model endpoints (user-controlled URLs).** All requests go through the egress guard: `https` only; plain
`http` and non-public addresses only for `host:port` pairs the operator allowlisted
(`SQ_LLM_ALLOWED_PRIVATE_HOSTS`); the host is resolved once, every resolved address must be public (loopback,
private, link-local, carrier-grade NAT, multicast, documentation, NAT64, 6to4 and Teredo ranges are refused,
IPv4-mapped forms are unmapped first), and the validated address is the one dialled, which closes the
DNS-rebinding window; redirects are not followed; environment proxies and trust overrides are ignored; raw
response size is capped. The same client serves connection tests, model listing and capability probes. When
the operator configures an explicit outbound proxy, name resolution happens at the proxy; the same address
policy then has to be enforced there (documented residual risk).

**Market data (operator-controlled hosts).** Fixed host list, paced, with circuit breakers. Requests carry a
generic User-Agent and never any user data; sources that require a declared contact are not part of
version 1.

## 5. Secrets

* LLM keys are encrypted at rest with authenticated symmetric encryption (Fernet). `scripts/reencrypt_secrets.py` brings all of
  them under a new master key, after which the old one can be removed; the master key comes from `SQ_SECRET_KEY` (or a generated key file with mode 0600 in the data directory for
  single-node installs) and never lives in the database.
* A stored key is **bound** to its user, provider row and host: the binding is sealed inside the ciphertext and
  checked at decryption, so a ciphertext copied to another row or re-pointed at another host is useless.
  Changing a provider's host clears the key.
* Keys are write-only over the API (reads return `has_key` and a four-character hint), decrypted only for the
  duration of a call and never cached, logged, streamed or exported. `repr()` of endpoint objects omits them.
* The data directory (0700) and a new SQLite database file (0600) are readable by the server's user only. Apart from the model keys,
  passwords and tokens, their content is not encrypted: disk encryption is the operator's choice.
* Logs pass through redaction (bearer values, key-like tokens, sensitive headers); provider error text is
  additionally scrubbed of the exact key in use, truncated and escaped before display.
  Control characters are escaped too, so that text in a message cannot forge a log line.
* A refused request (a credential that is not valid, 403, 429) writes one line with method, route template, code and user id, and
  nothing the caller sent; at most 60 a minute, then the number of the ones left out.

## 6. Language-model risks

| Risk | Control |
|---|---|
| Prompt injection through news, filings, shared strategies or tool output | untrusted text enters conversations only as tool results or delimited data, labelled as untrusted in the system prompt; it never gains authority. Invisible characters, which can hide instructions from people, are removed. The real boundary is server-side: **tools are the security boundary** |
| Excessive agency | a small, typed tool surface; every tool validates its arguments with a schema and re-checks ownership; write tools pass a trade-permission gate (`none` / `propose` / `execute`) chosen by the user per thread or agent. A model cannot publish: saving to a strategy that is already public is refused |
| Runaway or harmful trading by agents | hard server-side limits evaluated in code before any order: allowed symbols, maximum order and position size, maximum orders per run and per day, maximum daily loss and drawdown stop, no shorting or margin unless enabled; an agent can never raise its own limits |
| Fabricated numbers | prices, quantities and P&L shown to users come from platform code; model text never becomes a ledger number without passing a schema and the simulator's validation |
| Unbounded consumption | per-user concurrency, step, token and time budgets; daily allowance on shared providers; automations pause after repeated failures or refusals |
| Improper output handling | model output is rendered as sanitized Markdown (no raw HTML, no images; a link shows the host it leads to), never interpolated into SQL, shell or code; strategies are data in a whitelisted expression language that is parsed, never executed |
| System prompt leakage | prompts contain no secrets; nothing sensitive depends on them staying private |
| Look-ahead in replay worlds | tools answer as of the world's clock; the UI states that a model may know history from its training data, so AI results on past periods are not evidence |

## 7. Web application

* Strict Content-Security-Policy for the bundled single-page app (self-hosted scripts and styles, no inline
  script, `base-uri 'none'`, `frame-ancestors 'none'`), `X-Content-Type-Options: nosniff`, a restrictive referrer policy, opener and
  resource policies `same-origin`, and `Cache-Control: no-store` on API responses. The interactive API documentation needs scripts from a
  CDN and has a looser policy of its own; in production it is off unless `SQ_DOCS_ENABLED=true`.
* Request bodies are size-limited; unknown fields are rejected; all input is validated by typed schemas.
* The ORM binds every parameter; no SQL is built from input.
* Errors use one envelope and never include stack traces or internal identifiers; unexpected errors are logged
  with a request id.
* Dependencies are pinned through lock files; `make audit` looks them up in the public vulnerability databases.

## 8. Simulation integrity

* Ledgers are exact decimals with reconciliation invariants (cash movements sum to the balance; positions
  reconcile with fills) covered by tests.
* Orders are matched only against prices observed after the order was accepted; replay worlds cannot be
  stepped backwards; a reset account starts a new track record, and deposits do not count as performance.
* The leaderboard is opt-in and only covers the live world, where every participant sees the same market. It takes no payments, no
  generated instruments beside real prices and no positions out of proportion to the real volume, and shows how many records a trader has begun.

* Competitions: the rules are applied by one function for every source of orders. The seed of a generated market is
  random (128 bits), never leaves the server and is absent from logs and representations of its row. Join codes have 79 random bits, are stored as SHA-256 hashes,
  looked up by hash and rate limited; a wrong code reveals nothing. Somebody with access to the database can read the seed.

## 9. Privacy

* The platform stores a username, an optional e-mail address and the content users create. It sends no
  telemetry anywhere.
* Prompts — which may contain portfolio data and notes — are sent to the endpoint the user configured; the
  settings page says so, and shared system providers are disclosed as operator-provided.
* Administrators see how many requests and tokens each user spent on the shared providers, because the operator pays for
  them (`GET /admin/llm/usage`): no text, no model or feature, and nothing about users' own providers.
* No user identifiers are sent to model providers or data sources.
* Audit entries, which contain network addresses, are deleted after 365 days, read notifications after 180 and stored headlines
  that no source lists any more after 90 (`SQ_RETENTION_*_DAYS`; 0 keeps them).
* Users can delete their account; deletion cascades to all tenant data. In the final standings of competitions the result remains for
  the other members, without the name. The audit log keeps the user name in the entry of the deletion, so that what administrators
  did to the account, such as a password reset, still says whose it was; the page tells the user so before. What the user did, and
  failed sign-ins to the account, stay without name and number.

## 10. Known limitations

* No collection of breached passwords is asked, only the list on the server. It has 3,402 entries of ten or more characters and
  covers the usual choices, not every one: of the 3,000 most common passwords of that length in another, larger list, 2,486 are
  refused. The minimum length is 10; 15 is recommended for servers that are open to everybody.
* Somebody who knows a user name can still keep that user from signing in with a **new** browser, for up to six hours after the last
  round of guesses. The user cannot tell this from a wrong password, except by the text that mentions the lock; a password reset
  ends it. About 32 guesses per account and day remain possible.
* Open registration says that a name is taken. That an account is disabled or a temporary password has expired is said only to a
  caller who knows the password.
* Passwords are hashed as they arrive. One with accents that another system encodes differently can fail.
* An agent with the permission `execute` reads untrusted text, sees its owner's account and acts without approval. This is accepted
  because the money is simulated, the agent has no way to send anything out, and the limits of section 6 hold in code. It would
  not be acceptable with real money.
* No second factor and no e-mail in v1: no verification of addresses and no password reset by the users themselves.
  A user who forgets the password asks an administrator, who learns the temporary password and has to pass it on
  over a channel of their own; an administrator could therefore sign in as any user, which ends that user's
  sessions and leaves an audit entry.
* A reset from the command line runs beside the server: sessions and tokens end at the next request, an event
  stream that is already open within about a minute.
* Rate limits and concurrency limits are per process; a multi-process deployment needs a shared store.
* The keyless public data sources are undocumented endpoints; their availability and terms are outside the
  platform's control.
* An operator with database and master-key access can decrypt stored keys by design.
