# Security and Privacy

SlothQuant is multi-user software that stores credentials for third-party model APIs, makes outbound requests
to user-chosen URLs and lets language models trigger actions. No real money moves, but accounts, API keys and
the host's network are real assets. This document lists the threats considered and the control for each.

> Scope note: this design was written without a dedicated external security review. `10-operations.md` lists
> the hardening an operator should add around the application (TLS termination, egress firewall, backups).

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
| Passwords | Argon2id with library defaults, transparent re-hash on parameter changes; minimum length 10, maximum 256 bytes; verification runs against a dummy hash for unknown users so timing does not reveal accounts |
| Brute force | per-account lockout after repeated failures (`SQ_LOGIN_MAX_FAILURES`, `SQ_LOGIN_LOCK_MINUTES`) plus per-IP token buckets on every authentication route |
| Sessions | opaque random tokens; only a SHA-256 hash is stored; cookie `sq_session` is `HttpOnly`, `SameSite=Lax`, `Secure` under TLS, host-only; sliding expiry (7 days) and absolute expiry (30 days); password change revokes other sessions; users can list and revoke sessions; disabling a user ends their sessions and jobs and suspends their bots, agents and playing replay worlds |
| CSRF | every cookie-authenticated unsafe request needs the per-session `X-CSRF-Token` header **and** passes an `Origin` check against the configured public origin; bearer-authenticated requests are exempt because browsers never attach them automatically |
| API tokens | `sqt_…` secrets shown once, stored hashed, scoped (`read`, `trade`, `quant`, `ai`), revocable; they can never reach credential, session, token, LLM-key or admin routes |
| Password reset | an administrator (cookie session and CSRF token, rate limited, never for their own account) or the operator's command line replaces a forgotten password by a random temporary one: 99 bits, shown once, only its hash stored, valid for 72 hours, never logged or audited. The reset clears the lock and the failure counter, ends every session and event stream of the user and revokes their API tokens; it is recorded in the audit log and leaves data, bots and agents alone. Until the user has chosen a new password, the central dependency (`current_principal` in `app/api/deps.py`) refuses every operation except reading `/auth/me`, changing the password and signing out. That the temporary password has expired is said only to a caller who presented the right one |
| Registration | `open`, `invite` or `closed`; invite codes are single-use and expire |
| Administrator bootstrap | from environment variables at start-up (`SQ_ADMIN_USERNAME`, `SQ_ADMIN_PASSWORD`); there is no default password. If the name already belongs to an ordinary user, that account is promoted only when the configured password is its own; otherwise the server refuses to start. Outside production the first registered user becomes the administrator, so that a local trial needs no configuration; in production registering never grants the role |

## 3. Authorization and tenant isolation

* Every tenant table carries `user_id`; routers obtain rows only through owned loaders that filter by the
  acting user, and a resource that belongs to someone else answers `404`, not `403`.
* The event stream delivers an event only to the user it is addressed to; broadcast events carry no tenant data.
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
* Logs pass through redaction (bearer values, key-like tokens, sensitive headers); provider error text is
  additionally scrubbed of the exact key in use, truncated and escaped before display.

## 6. Language-model risks

| Risk | Control |
|---|---|
| Prompt injection through news, filings, shared strategies or tool output | untrusted text enters conversations only as tool results or delimited data, labelled as untrusted in the system prompt; it never gains authority. The real boundary is server-side: **tools are the security boundary** |
| Excessive agency | a small, typed tool surface; every tool validates its arguments with a schema and re-checks ownership; write tools pass a trade-permission gate (`none` / `propose` / `execute`) chosen by the user per thread or agent |
| Runaway or harmful trading by agents | hard server-side limits evaluated in code before any order: allowed symbols, maximum order and position size, maximum orders per run and per day, maximum daily loss and drawdown stop, no shorting or margin unless enabled; an agent can never raise its own limits |
| Fabricated numbers | prices, quantities and P&L shown to users come from platform code; model text never becomes a ledger number without passing a schema and the simulator's validation |
| Unbounded consumption | per-user concurrency, step, token and time budgets; daily allowance on shared providers; automations pause after repeated failures or refusals |
| Improper output handling | model output is rendered as sanitized Markdown (no raw HTML), never interpolated into SQL, shell or code; strategies are data in a whitelisted expression language that is parsed, never executed |
| System prompt leakage | prompts contain no secrets; nothing sensitive depends on them staying private |
| Look-ahead in replay worlds | tools answer as of the world's clock; the UI states that a model may know history from its training data, so AI results on past periods are not evidence |

## 7. Web application

* Strict Content-Security-Policy for the bundled single-page app (self-hosted scripts and styles, no inline
  script, `frame-ancestors 'none'`), `X-Content-Type-Options: nosniff`, a restrictive referrer policy, and
  `Cache-Control: no-store` on API responses.
* Request bodies are size-limited; unknown fields are rejected; all input is validated by typed schemas.
* The ORM binds every parameter; there is no string-built SQL.
* Errors use one envelope and never include stack traces or internal identifiers; unexpected errors are logged
  with a request id.
* Dependencies are pinned through lock files.

## 8. Simulation integrity

* Ledgers are exact decimals with reconciliation invariants (cash movements sum to the balance; positions
  reconcile with fills) covered by tests.
* Orders are matched only against prices observed after the order was accepted; replay worlds cannot be
  stepped backwards; a reset account starts a new track record and shows its number of resets, and deposits do
  not count as performance.
* The leaderboard is opt-in and only covers the live world, where every participant sees the
  same market.

## 9. Privacy

* The platform stores a username, an optional e-mail address and the content users create. It sends no
  telemetry anywhere.
* Prompts — which may contain portfolio data and notes — are sent to the endpoint the user configured; the
  settings page says so, and shared system providers are disclosed as operator-provided.
* No user identifiers are sent to model providers or data sources.
* Users can delete their account; deletion cascades to all tenant data.

## 10. Known limitations

* A locked or disabled account answers with its own error code at sign-in, which reveals that the name exists.
* Changing the password does not revoke personal API tokens; revoke them separately.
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
