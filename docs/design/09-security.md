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
| Passwords | Argon2id (64 MiB, 3 passes, 4 lanes), transparent re-hash on parameter changes; minimum length 10, maximum 256 bytes; verification runs against a dummy hash for unknown users so timing does not reveal accounts. The only refused passwords are too short ones and the user name (see section 10) |
| Brute force | per-account lockout after 8 failures for 15 minutes (`SQ_LOGIN_MAX_FAILURES`, `SQ_LOGIN_LOCK_MINUTES`), after which counting starts again, plus per-IP token buckets on every authentication route |
| Sessions | opaque random tokens; only a SHA-256 hash is stored; cookie `sq_session` is `HttpOnly`, `SameSite=Lax`, `Secure` under TLS, host-only; sliding expiry (7 days) and absolute expiry (30 days); password change revokes other sessions; users can list and revoke sessions; disabling a user ends their sessions, event streams, jobs, agent runs and model requests in progress at once and suspends their bots, agents and playing replay worlds |
| CSRF | every cookie-authenticated unsafe request needs the per-session `X-CSRF-Token` header **and** passes an `Origin` check against the configured public origin; bearer-authenticated requests are exempt because browsers never attach them automatically |
| API tokens | `sqt_…` secrets shown once, stored hashed, scoped (`read`, `trade`, `quant`, `ai`; whatever makes the platform place orders needs `trade`, bots and executing agents included), revocable, with an optional end date; they can never reach credential, session, token, LLM-key or admin routes |
| Password reset | an administrator (cookie session and CSRF token, rate limited, never for their own account) or the operator's command line replaces a forgotten password by a random temporary one: 99 bits, shown once, only its hash stored, valid for 72 hours, never logged or audited. The reset clears the lock and the failure counter, ends every session and event stream of the user and revokes their API tokens; it is recorded in the audit log and leaves data, bots and agents alone. Until the user has chosen a new password, the central dependency (`current_principal` in `app/api/deps.py`) refuses every operation except reading `/auth/me`, changing the password and signing out. That the temporary password has expired is said only to a caller who presented the right one |
| Registration | `open`, `invite` or `closed`; invite codes are single-use and expire |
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

* LLM keys are encrypted at rest with authenticated symmetric encryption (Fernet with key rotation); the
  master key comes from `SQ_SECRET_KEY` (or a generated key file with mode 0600 in the data directory for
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
  stepped backwards; a reset account starts a new track record and shows its number of resets, and deposits do
  not count as performance.
* The leaderboard is opt-in and only covers the live world, where every participant sees the
  same market.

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
* Users can delete their account; deletion cascades to all tenant data. In the final standings of competitions the result remains for
  the other members, without the name.

## 10. Known limitations

* Common passwords (for example `1234567890`) are accepted: there is no list of known passwords.
* The lock after failed sign-ins applies to everybody, so somebody who knows a user name can keep that user out. It never becomes
  permanent: about 768 guesses per account and day remain possible.
* A single failed sign-in and a refused request are not recorded; only the lock is in the audit log.
* A locked account answers with its own error code at sign-in, which reveals that the name exists; a disabled account does so to a
  caller who knows its password. Open registration says that a name is taken.
* Creating an API token and changing the e-mail address do not ask for the password again. Tokens have no end date unless the user
  sets one, and changing the password does not revoke them; revoke them separately.
* The session cookie has no `__Host-` prefix, so a neighbouring subdomain under foreign control could plant one.
* An agent with the permission `execute` reads untrusted text, sees its owner's account and acts without approval. This is accepted
  because the money is simulated, the agent has no way to send anything out, and the limits of section 6 hold in code. It would
  not be acceptable with real money.
* Stored keys are not encrypted again when the master key changes: an old key has to stay in `SQ_SECRET_KEY`, after the new one,
  until the users have entered their model keys again.
* Audit entries, which contain network addresses, and notifications are kept without a time limit.
* No second factor and no e-mail in v1: no verification of addresses and no password reset by the users themselves.
  A user who forgets the password asks an administrator, who learns the temporary password and has to pass it on
  over a channel of their own; an administrator could therefore sign in as any user, which ends that user's
  sessions and leaves an audit entry.
* A reset from the command line runs beside the server: sessions and tokens end at the next request, an event
  stream that is already open within a minute.
* Rate limits and concurrency limits are per process; a multi-process deployment needs a shared store.
* The keyless public data sources are undocumented endpoints; their availability and terms are outside the
  platform's control.
* An operator with database and master-key access can decrypt stored keys by design.
