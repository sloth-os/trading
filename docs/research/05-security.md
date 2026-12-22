# Security: public guidance compared with the platform

Date of the comparison: 2026-12-22. The code was read on that day; line numbers are from that state. Paths without a prefix are below
`backend/`; paths that start with `frontend/`, `docs/`, `ci/` or a file name such as `Dockerfile` are below the repository root.

Marks: **[V]** read on the linked page, **[D]** known from a secondary source only, **[I]** a conclusion of this report. The rows of
the tables describe requirements that were read on the linked page, so they are all [V] unless a row says otherwise. Rows that were
repaired after the comparison name the function instead of the line.

## 1. Findings

**No way was found for one user to read another user's data, or for an outsider to get in without a password.** That is the result
of reading the code and running its tests. It is not a penetration test, and nobody independent has done one.

The strongest parts are the ones where such platforms often fail: the server decides what a language model may do, not the
model's text; requests to addresses that users type in cannot reach the internal network; stored model keys are useless when
copied elsewhere.

The weakest part is **the password**: it is the only factor. The comparison found four things that belong together. They were
repaired on the same day, after the comparison; "since the repair" in the tables below refers to this:

| Weakness | What was seen | What is done now |
|---|---|---|
| Common passwords were accepted | Registering with `1234567890` worked, and so did the platform's own name as a password | Both are refused with the reason (A2, A3) |
| Failed sign-ins left no trace | After eight wrong passwords the audit log held one entry, "account locked"; the eight attempts were nowhere | They are counted in the audit log, and the user is told at the next sign-in (L1) |
| The lock could be turned against its owner | After eight wrong guesses the right password was refused for 15 minutes too. The counter then started at zero, which left about 768 guesses per account and day [I] | Browsers the user has signed in with before pass a foreign lock; locks grow up to six hours, which leaves about 32 (A7, A8) |
| A stolen session could become permanent | Creating an API token and changing the e-mail address did not ask for the password; a token had no end date unless the user set one | Both ask for it, and tokens end after 90 days unless the user chooses otherwise (S9, S10) |

What remains is the lack of a second factor and a minimum length below the one NIST asks for (section 11).

### What was repaired

Ten weaknesses were small enough to repair at once. Each was shown before the repair and has a check afterwards.

| Weakness | Repair |
|---|---|
| Text in a log message could imitate a second log line or send control codes to a terminal | Control characters are written as visible codes (`app/core/logging.py:18-42`) |
| On a server without Docker, other accounts of the machine could read the data directory and the database | Directory 0700, database file 0600 when they are created (`app/main.py:111`, `app/db/session.py:125-138`) |
| The API documentation page, which loads a script from a foreign server, was on in production | Off in production unless `SQ_DOCS_ENABLED=true` (`app/core/config.py:173`) |
| A link written by a model hid its target. Injected text can make a model put data into such a link | The link shows its host in the text (`frontend/src/ui/Markdown.tsx:34`) |
| Invisible characters in news and descriptions reached the model. They can carry instructions that no person sees | Removed (`app/ai/tools/base.py:122`) |
| Descriptions of strategies written by other users, and names of instruments, reached the model without the mark "untrusted" | Marked (`app/ai/tools/quant.py:280`, `app/ai/tools/market.py:45,289`) |
| A model could publish text: saving to a strategy that was already public made it visible to everybody | Refused (`save_strategy` in `app/ai/tools/quant.py`) |
| The container could write to its own program files and start any number of processes | Read-only file system and a process limit (`docker-compose.yml:27-30`) |
| Nobody would have noticed a known vulnerability in a library | `make audit`, also as a weekly job in `ci/github-actions.yml` |
| Two protections of web pages were weaker than the standard asks | `base-uri 'none'` and `Cross-Origin-Resource-Policy` (`app/api/middleware.py:50,108`) |

### How the platform scores

Sections 2 to 10 compare 90 requirements with the code. "Met differently" means that another control does the same job; the row says
which one. Before the repair of the sign-in it was 55 met, 3 met differently, 20 partly and 12 not met. Two of the "not met" are deliberate (M4, M6), and one needs a larger installation to be worth it (K4).

| Group | Met | Met differently | Partly | Not met |
|---|---:|---:|---:|---:|
| Passwords and sign-in | 7 | 0 | 4 | 2 |
| Sessions and tokens | 9 | 0 | 1 | 0 |
| Browser protection | 10 | 0 | 0 | 0 |
| Access control and input | 9 | 1 | 1 | 0 |
| Outgoing requests | 5 | 1 | 1 | 0 |
| Secrets and stored data | 5 | 0 | 2 | 1 |
| Logging | 5 | 0 | 0 | 0 |
| Language models | 11 | 1 | 3 | 2 |
| Deployment | 5 | 0 | 4 | 0 |
| **Together (90)** | 66 | 3 | 16 | 5 |

## 2. Passwords and sign-in

The two main sources differ in one number. The OWASP standard (ASVS 5.0.0, May 2025) asks for 8 characters and recommends 15.
NIST SP 800-63B-4 requires 15 when the password is the only factor, as it is here.

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| A1 | At least 8 characters, better 15; at least 15 when there is no second factor | [ASVS 6.2.1][V6], [NIST 3.1.1.2][NA] | At least 10, adjustable by the operator (`password_min_length` in `app/core/config.py`). The settings and the operations guide recommend 15 for servers that are open to everybody | Partly: enough for ASVS, too short for NIST |
| A2 | Refuse the most common passwords (at least the top 3000) | [ASVS 6.2.4][V6], [NIST 3.1.1.2][NA] | Compared in lower case with 41,517 common passwords of 8 or more characters (`app/identity/common_passwords.txt`, sources in `THIRD_PARTY_NOTICES.md`), at registration, at every change, after a reset and for the first administrator (`weakness` in `app/identity/passwords.py`). One of them with a few digits or signs around it is refused too. 3,402 entries have the 10 characters the platform asks for. Checked against a larger list that is not part of the platform: all of its 3,000 most common passwords of 8 or more characters are refused, and 2,486 of the 3,000 with 10 or more | Met since the repair |
| A3 | Refuse words that belong to the service, and passwords known from breaches | [ASVS 6.2.11, 6.2.12][V6] | Refused: the name of the platform, the user name and the e-mail name with little added, one repeated character or short piece, plain runs of digits, letters or keyboard rows and columns (same function). The list was made from published breaches, but there is no look-up in a collection of breached passwords | Partly since the repair |
| A4 | No rules about character types, no cutting, long passwords and pasting allowed | [ASVS 6.2.5 to 6.2.9][V6] | No composition rules; up to 256 bytes, longer ones are never matched instead of being cut (`app/core/security.py:26,39`); normal password fields that password managers fill (`frontend/src/features/auth/SignInPage.tsx:93`) | Met |
| A5 | Store passwords with a slow, memory-hungry hash; Argon2id with at least 19 MiB and 2 rounds | [Password storage][CSP], [ASVS 11.4.2][V11] | Argon2id with 64 MiB, 3 rounds, 4 lanes; hashes are renewed at sign-in when the settings change (`app/core/security.py:20-39`, `app/identity/service.py:217,230`) | Met |
| A6 | Bring Unicode passwords into one standard form before hashing (a recommendation) | [NIST 3.1.1.2][NA] | The text is hashed as it arrives (`app/core/security.py:33-39`). An accented password typed on another system can fail [I] | Not met |
| A7 | Limit wrong attempts; at most 100 in a row, then the password must be renewed | [NIST 3.2.2][NA], [ASVS 6.3.1][V6] | 8 failures lock for 15 minutes, the next 8 for an hour, every further 8 for six hours, until a right password (`count_failure` in `app/identity/attempts.py`): about 32 guesses per account and day in the long run; 30 failed requests in 5 minutes per address (`app/api/state.py`). No number of failures forces a new password | Partly: slowed down, never stopped for good |
| A8 | A lock must not become a way to keep others out | [Authentication][CSA] | A browser in which the user signed in before has a counter and a lock of its own (`KnownBrowser`, what OWASP calls device cookies) and is not affected by the lock that others caused. In a browser the user never used, the right password has to wait too | Met since the repair, with that exception |
| A9 | Do not reveal which user names exist | [ASVS 6.3.8][V6] | Unknown names, wrong passwords and locked accounts get the same answer after the same work (`_refuse_login` in `app/identity/service.py`). The medians of 60 attempts each were 205 ms (wrong password), 203 ms (locked) and 201 ms (unknown name), half of all between 184 and 234 ms; without the hash the difference was 0.6 ms. Registration must say that a name is taken | Partly: registration only |
| A10 | Offer a second factor | [ASVS 6.3.3][V6], [NIST 2.1][NL] | None | **Not met**, known limitation |
| A11 | Temporary passwords are random and expire soon | [ASVS 6.4.1][V6] | 99 random bits, 72 hours, must be replaced before anything else works (`app/core/security.py:63`, `app/identity/service.py:59,247-254`, `app/api/deps.py:281-285`) | Met |
| A12 | An administrator can start a reset but cannot choose the password | [ASVS 6.4.6][V6] | The server chooses it (`app/identity/service.py:754`). The administrator does see it once, because there is no e-mail | Met |
| A13 | Changing the password needs the old one | [ASVS 6.2.3][V6] | Yes (`app/identity/service.py:454-479`) | Met |

A9 is a common compromise. A site with open registration cannot hide names without e-mail. In `invite` mode only people with an
invitation can ask, because the invitation is checked first.

## 3. Sessions and API tokens

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| S1 | Random session values of at least 128 bits, checked on the server | [ASVS 7.2][V7] | 256 random bits; the database holds only a hash (`app/core/security.py:54,68`, `app/identity/service.py:259-275`) | Met |
| S2 | The cookie is hidden from scripts, sent over TLS only, and not sent along with foreign requests | [ASVS 3.3.2, 3.3.4][V3], [NIST 5.1.1][NS] | `HttpOnly`, `Secure` whenever the public address is https, `SameSite=Lax` (`app/api/routers/auth.py:49-58`) | Met |
| S3 | The cookie name starts with `__Host-`, so that a neighbouring subdomain cannot plant one | [ASVS 3.3.1, 3.3.3][V3], [NIST 5.1.1][NS] | `__Host-sq_session` when it is sent over TLS, `sq_session` otherwise; the cookie of known browsers likewise. A cookie under the other name is cleared and not accepted (`app/api/cookies.py`) | Met since the repair |
| S4 | A session ends after a fixed time, at most 30 days for a single factor | [NIST 2.1.3][NL], [ASVS 7.3][V7] | 30 days at most, 7 days without use (`app/core/config.py:61-62`, `app/identity/service.py:329-341`) | Met |
| S5 | Signing in creates a new session and ends the one it replaces | [ASVS 7.2.4][V7] | A new one is created, and the session whose cookie the browser presented ends with its event streams, whoever it belonged to (`_begin_session` in `app/identity/service.py`) | Met since the repair |
| S6 | Disabling or deleting a user ends all their sessions | [ASVS 7.4.2][V7] | Every request reads the user's state (`app/identity/service.py:329-332,369-371`); an open event stream ends within a minute (`app/api/routers/stream.py:29,53`) | Met |
| S7 | After a password change the other sessions can be ended | [ASVS 7.4.3][V7] | They are ended always. API tokens are ended too, unless the user says otherwise (`change_password`) | Met since the repair |
| S8 | Users see their sessions and can end them | [ASVS 7.5.2][V7] | Yes, but without asking for the password again (`app/api/routers/auth.py:143-165`) | Partly |
| S9 | Ask for the password again before the e-mail address or another way into the account changes | [ASVS 7.5.1][V7], [Authentication][CSA] | Creating an API token, changing the e-mail address, changing the password and deleting the account ask for it, and so do resetting somebody's password and giving the administrator role. Wrong answers count like failed sign-ins of that browser (`confirm_password` in `app/identity/service.py`) | Met since the repair |
| S10 | Long-lived access keys are limited in rights and time | [Secrets][CSS] | Tokens have scopes, are stored as a hash and never reach credentials or administration (`app/api/deps.py:268-278,306`). They end after 90 days unless the user chooses another end or none (`TokenCreate` in `app/identity/schemas.py`); the list marks those that end within a week | Met since the repair |

## 4. Browser protection

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| W1 | Foreign pages cannot make the browser send valid commands: a secret per session in a header of its own | [CSRF][CSC], [ASVS 3.5.1][V3] | Token per session in `X-CSRF-Token`, compared in constant time (`app/api/deps.py:249-255`) | Met |
| W2 | Also check where the request comes from | [CSRF][CSC] | `Origin` must be the configured public address (`app/api/deps.py:182-209`) | Met |
| W3 | A content policy that blocks foreign scripts, with `object-src 'none'` and `base-uri 'none'` | [ASVS 3.4.3][V3] | Own scripts only, no inline scripts (`app/api/middleware.py:40-54`). Inline styles are allowed because the chart library needs them | Met since this review |
| W4 | Browsers must use TLS for a year | [ASVS 3.4.1][V3] | Sent when the public address is https (`app/api/middleware.py:110-111`) | Met |
| W5 | No guessing of content types, no leaking of addresses, no embedding in foreign pages | [ASVS 3.4.4 to 3.4.6][V3] | `nosniff`, `no-referrer`, `frame-ancestors 'none'` on every answer (`app/api/middleware.py:103-107`) | Met |
| W6 | Other sites cannot hold on to the window or load protected data | [ASVS 3.4.8, 3.5.8][V3] | `Cross-Origin-Opener-Policy` and `Cross-Origin-Resource-Policy`, both `same-origin` (`app/api/middleware.py:107-108`) | Met since this review |
| W7 | Access from other sites only for listed ones | [ASVS 3.4.2][V3] | No other site is allowed; the feature does not exist in the server (`app/main.py`) | Met |
| W8 | Scripts from foreign servers only with a fixed checksum | [ASVS 3.6.1][V3] | The client is self-contained. The documentation page of the API is the exception, and is now off in production (`app/core/config.py:173`, `app/api/middleware.py:56-68`) | Met since this review |
| W9 | Text is shown as text, and only safe kinds of links work | [ASVS 1.2.2][V1], [ASVS 3.2.2][V3] | React escapes; Markdown drops HTML and filters links (`frontend/src/ui/Markdown.tsx:105`); no place inserts raw HTML | Met |
| W10 | No private data in the browser's permanent storage; private data is dropped at sign-out and not cached | [ASVS 14.3.1 to 14.3.3][V14] | Every answer of the interface is marked `no-store` (`app/api/middleware.py:112-113`). Only display settings and order numbers are stored (`frontend/src/lib/hooks/useLocalSetting.ts:14`). Data in memory is dropped when the session ends or another user signs in (`frontend/src/lib/session.tsx:95-102`) | Met |

## 5. Access control and input

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| C1 | Rights are checked on the server, for each function | [ASVS 8.2.1, 8.3.1][V8] | One central dependency authenticates and checks scopes (`app/api/deps.py:258-285`). API tokens are refused wherever no scope is named, and administration accepts a browser session only (`app/api/routers/admin.py:48`, `app/api/deps.py:306-310`) | Met |
| C2 | Rights are checked for each object | [ASVS 8.2.2, 8.4.1][V8] | Rows are loaded together with their owner; a foreign one answers "not found" (for example `app/sim/access.py:65-70`, `app/workbench/strategies.py:135-138`). `tests/integration/test_api_isolation_matrix.py` tries the routes as another user | Met |
| C3 | Clients cannot set or see fields that are not meant for them | [ASVS 8.2.3][V8], [ASVS 15.3.1, 15.3.3][V15] | Unknown fields are refused (`app/api/schemas/common.py:61`); answers are built from separate models | Met |
| C4 | A change of rights takes effect at once | [ASVS 8.3.2][V8] | On the next request; for an open event stream within 60 seconds (`app/api/routers/stream.py:29,53`) | Met differently: the stream carries only messages for that user, so a minute is acceptable |
| C5 | Work in the background uses the rights of the user, not of the server | [ASVS 8.3.3][V8] | Jobs, bots and agents pass the owner's number to the same loaders (`app/ai/tools/trading.py:180-192`) | Met |
| C6 | Input is checked on the server against types and limits | [ASVS 2.2][V2] | Typed models everywhere, bodies up to 1 MiB (`app/api/middleware.py:31,128-161`) | Met |
| C7 | Limits against automated overuse | [ASVS 2.4.1][V2] | Buckets for writes, expensive work and model calls (`app/api/state.py:40-43`), quotas per user (`app/core/config.py:69-75`). Ordinary reads of one's own data have no limit | Partly |
| C8 | No way from input into database commands | [ASVS 1.2.4][V1] | Statements are built by the ORM with bound values. The only literal statement is `SELECT 1` (`app/api/routers/system.py:38`), besides fixed settings of SQLite | Met |
| C9 | User text is never run as code | [ASVS 1.3.2, 1.5.2][V1] | Strategy formulas have a parser of their own with a list of allowed elements, at most 500 characters, 200 elements and 25 levels (`app/quant/expr/parser.py:43-45`). No `eval`, no shell, no unpacking of foreign objects | Met |
| C10 | A proxy header cannot be forged to look like another address | [ASVS 4.1.3][V4], [ASVS 15.3.4][V15] | The header is read only from proxies the operator lists, from right to left (`app/api/deps.py:138-158`) | Met |
| C11 | Errors tell the user nothing internal | [ASVS 16.5.1, 16.5.4][V16] | One form for all errors; the unexpected ones show only a number to look up in the log (`app/api/middleware.py:118-122`, `app/api/errors.py:65-80`) | Met |

C7: the server is one process, so a signed-in user who reads in a loop slows it down for all. A reverse proxy can limit this.

## 6. Requests that leave the server

This group matters because users enter the address of their model provider themselves. Without protection the server could be used
to reach machines that only it can see. Guidance calls this server-side request forgery (SSRF).

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| E1 | Only expected protocols and ports | [ASVS 1.3.6][V1], [SSRF][CSF] | `https` only; plain `http` or a private address only for `host:port` pairs the operator lists (`app/llm/guard.py:170-197`) | Met |
| E2 | Check every address behind a name, IPv4 and IPv6, against non-public ranges | [SSRF][CSF] | All addresses must be public. Ten further ranges that lead inside by detours are blocked too, one of them the host agent of a cloud platform (`app/llm/guard.py:68-83,106-116,199-207`) | Met |
| E3 | Connect to exactly the address that was checked, so that a second look-up cannot return another one | [SSRF][CSF] | The name is resolved once and the checked address is dialled; the certificate is still checked for the name (`app/llm/guard.py:221-279`) | Met |
| E4 | Do not follow redirects | [SSRF][CSF], [ASVS 15.3.2][V15] | Off for model addresses (`app/llm/guard.py:419`); market data follows them on the same host only (`app/marketdata/http.py:315-318`) | Met |
| E5 | Check certificates | [ASVS 12.3.2][V12] | Always; settings of the machine cannot turn it off (`app/llm/guard.py:359-365,420`) | Met |
| E6 | A list of external systems the server may contact | [ASVS 13.2.4, 13.2.5][V13] | Market data: a fixed list in the code. Model providers: any public host, because users bring their own | Met differently: the address check of E1 to E3 replaces the list |
| E7 | A second barrier in the network | [SSRF][CSF] | Left to the operator. With an outbound proxy the proxy resolves names itself, so E3 has to be enforced there (`app/llm/guard.py:17-19`) | Partly: advice, not enforced |

## 7. Secrets and stored data

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| K1 | Encrypt with a method that also detects changes | [ASVS 11.3.2, 11.3.3][V11] | Fernet from a widely used library: encryption plus a check value (`app/core/security.py:77-95`) | Met |
| K2 | Keep the key away from the data | [Secrets][CSS] | In production the server does not start without a key from its configuration (`app/core/config.py:193-197`). In a trial it lies in a file next to the database, readable by the server only (`app/core/security.py:102-119`) | Met |
| K3 | Secrets can be exchanged | [Secrets][CSS], [ASVS 13.3.4][V13] | Several keys can be given; the first encrypts, all decrypt. `scripts/reencrypt_secrets.py` brings every stored key under the first one, after which the old one can be removed (`app/ai/key_change.py`) | Met since the repair |
| K4 | A vault for the secrets of the server | [ASVS 13.3.1][V13] | An environment variable from the operator | Not met; acceptable for one server, see below |
| K5 | A stored key is never shown again and works only where it belongs | [Secrets][CSS], [ASVS 14.2.6][V14] | The interface returns "has a key" and the last characters (`app/ai/providers.py:216`). Owner, provider and host are sealed in with the key and compared when it is opened (`app/ai/providers.py:89-116`); a new host deletes the key | Met; more than the source asks |
| K6 | No secrets in addresses | [ASVS 14.2.1][V14] | Keys and tokens travel in headers. The invitation link carries its code in the address, where a proxy may log it (`frontend/src/features/admin/InvitesPanel.tsx:19`) | Partly: the code has a limited number of uses and can be withdrawn |
| K7 | Encrypt stored personal data | [LLM02:2026][L2] | Only model keys are encrypted. Chats, journals and e-mail addresses are plain in the database, whose file only the server's user can read since this review (`app/db/session.py:125-138`) | Partly: disk encryption is up to the operator |
| K8 | Delete what is no longer needed, on a schedule | [ASVS 14.2.7][V14] | Ended sessions after two days, browsers after a year without a sign-in, audit entries after 365 days, read notifications after 180 and stored headlines after 90; the operator can change the last three (`app/jobs/retention.py`) | Met since the repair |

K4: a vault protects against people who can read the configuration of the server. On a single machine they can read its
memory as well. It becomes worthwhile when several servers or administrators share the platform [I].

## 8. Logging

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| L1 | Record successful and failed sign-ins | [ASVS 16.3.1][V16], [Logging][CSL] | Both, with address and account. Failures are counted in one entry per account, address and quarter of an hour, at most 101 entries in that time. An attempt with an unknown name is recorded without the name (`record_failure` in `app/identity/attempts.py`). At sign-in users are told how many attempts failed | Met since the repair |
| L2 | Record refused access | [ASVS 16.3.2][V16] | One log line for a refused credential, 403 and 429 with method, route template, code and user number, at most 60 a minute (`app/api/refusals.py`) | Met since the repair |
| L3 | Record changes that matter for security | [ASVS 16.3.3][V16] | Tokens, passwords, model providers, invitations, settings and changes to users, with the acting user (`app/identity/service.py:478-822`, `app/api/routers/llm.py:135-273`, `app/api/routers/admin.py:196`) | Met |
| L4 | Text in a log cannot forge entries | [ASVS 16.4.1][V16], [Logging][CSL] | Control characters are escaped in both log formats (`app/core/logging.py:18-58`) | Met since this review |
| L5 | No secrets in logs | [ASVS 16.2.5][V16] | Known patterns of keys are masked (`app/core/logging.py:11-31`), and the exact key in use is removed from messages of providers (`app/llm/errors.py:140-159`) | Met |

## 9. Language models and agents

The starting point: a language model cannot reliably tell an instruction from a piece of text it reads. OWASP
says in its 2026 edition that "no reliable prevention mechanism exists today" ([LLM01:2026][L1]) [V]. So the question is not whether
a planted headline can fool the model. The question is what a fooled model can do.

The answer for this platform: it can write a wrong text, save a private strategy, and propose or place orders with simulated
money inside limits the user has set. It cannot read other users' data, open an address, publish, see a key, or change its own limits.

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| M1 | Foreign text comes in through tool results, never in the instructions | [Anthropic][AN], [LLM01][L1] | So in the chat and for agents. The analyst puts its data, with headlines, into the user's message (`app/ai/analyst.py:415,470`) | Met differently: the analyst has no tools, and its answer is checked by code |
| M2 | Say what is foreign, pass it as JSON so that it cannot close its own quotation marks, and state the rule in the system prompt | [Anthropic][AN], [LLM01][L1] | News, descriptions and names are JSON marked "untrusted" (`app/ai/tools/base.py:122,142-172`); the rule is in every system prompt (`app/ai/prompts/common.py`) | Met since this review; the names in a screener's result table are not marked one by one |
| M3 | Remove invisible characters | [LLM01][L1] | Removed wherever text is marked as untrusted (`app/ai/tools/base.py:47-50,124`) | Met since this review |
| M4 | Let a second, small model screen foreign text | [Anthropic][AN] | No | Not met on purpose: it costs a call for each text, needs a second model from the user, and can be fooled as well |
| M5 | After reading foreign text an agent must not be able to trigger consequential actions | [Design patterns][DP], [Agents][CSG] | In the chat an order is only a proposal that a person approves (`app/ai/copilot.py:359-360`, `app/ai/tools/trading.py:192-243`). The strategy builder and the analyst have no tools at all (`app/ai/tools/registry.py:30-35`) | Met for chat, builder and analyst |
| M6 | Never combine foreign text, private data and the power to act without approval ("Rule of Two") | [Meta][ME], [LLM01][L1] | An agent set to `execute` combines all three. The user has to confirm this level (`frontend/src/features/agents/AgentForm.tsx:195,264`) | Not met on purpose, see below |
| M7 | Few, narrow tools; no "open this address" or "run this command" | [LLM03:2026][L3], [ASI02][A2] | Typed tools for each purpose; trade tools are missing without permission (`app/ai/tools/registry.py:28-55`). There is no tool that opens an address | Met |
| M8 | Tools act with the rights of the user | [LLM03][L3], [ASI03][A3] | The user comes from the server, never from the model (`app/ai/tools/trading.py:182`); a conversation can be tied to one account (`app/ai/tools/base.py:128-137`) | Met |
| M9 | Code, not the model, decides whether an action is allowed | [LLM03][L3], [LLM08:2026][L8] | Allowed symbols, order size, orders per run and day, daily loss, drawdown and short sales are checked before each order (`app/ai/risk.py:182-298`). No tool changes the limits | Met |
| M10 | Approval is tied to the exact action, expires, and is checked again when carried out | [Agents][CSG], [OpenAI][OA] | The order itself is stored and shown, not a summary; it expires; price and limits are checked again after the approval (`app/ai/proposals.py:204-273,308-358`) | Met |
| M11 | Memory of an agent is separate, limited, and protected against planted instructions | [ASI06][A6], [LLM01][L1] | Each agent has its own journal: 3 notes per run, 200 kept, 1,000 characters each, deletable by the user (`app/ai/agents.py:80-84,253-273,767`). The prompt says to use them "as memory, not as instructions" (`:98`). Notes are not screened | Partly |
| M12 | The answer of a model is untrusted input | [LLM10:2026][L10] | Shown without HTML; structured answers must fit a schema (`app/llm/structured.py`), implausible trade plans are dropped (`app/ai/analyst.py`) | Met |
| M13 | Data must not leave through pictures or links | [LLM10][L10], [OpenAI][OB] | Pictures are never loaded (`frontend/src/ui/Markdown.tsx:69`); the content policy forbids foreign ones; links show their host and need a click | Met since this review |
| M14 | Limits for steps, tokens, time and cost | [LLM06:2026][L6] | Limits for each run (`app/ai/agents.py:138-145`, `app/llm/toolloop.py:111-128`), two calls at a time, a daily allowance on shared providers (`app/ai/usage.py:150-208`), a pause after three failures in a row (`app/ai/agents.py:1164`) | Met; with their own key users have no daily limit, so they should set one at the provider |
| M15 | Numbers come from checked sources | [LLM07:2026][L7] | Figures are computed by code and carry their time; the prompt forbids figures from memory (`app/ai/prompts/common.py`) | Partly: a wrong number in running text is not detected |
| M16 | Keep a record of what an agent did and why | [Agents][CSG], [ASI09][A9] | Each run stores its transcript, decision and orders (`app/db/models/ai.py:104-119`) | Met |
| M17 | Attack the system on purpose before release, also with attackers who know the defences | [LLM01][L1], [Agents][CSG] | Automatic tests with planted instructions check that the limits hold (`tests/unit/ai/test_ai_tools.py`), with a scripted model. No attack on a real model was tried, because this environment may not call one | Partly |

Entries of the OWASP lists that do not apply: foreign tool servers and plug-ins, training or fine-tuning, search in stored embeddings,
agents that talk to each other, and agents that run code. The platform has none of them.

**M6, agents that trade on their own.** This is the most important deliberate departure. Meta's rule asks for human approval when an agent reads
foreign text, sees private data and changes something [V]. An agent on `execute` does all three. The reasons to accept it: the money is
simulated; the agent can only place orders in one account; it cannot send anything to the outside; the limits of M9 hold whatever the
model believes. What remains is that a planted headline can spoil a simulated track record. **With real money this mode would have to go, or
every order would need an approval.**

## 10. Deployment and foreign components

| # | The guidance asks for | Source | What the project does | Verdict |
|---|---|---|---|---|
| D1 | Do not run as root; take away all special rights of the kernel and the way to gain new ones | [Docker, rules 2 to 4][CSD] | Own user without rights (`Dockerfile:42`), `cap_drop: ALL`, `no-new-privileges` (`docker-compose.yml:22-25`) | Met |
| D2 | Read-only file system | [Docker, rule 8][CSD] | Only `/data` and a small `/tmp` in memory can be written (`docker-compose.yml:27-29`). Tried with the real image: healthy, worker processes and backup work | Met since this review |
| D3 | Limits for memory and processes | [Docker, rule 7][CSD] | Processes yes (`docker-compose.yml:30`). Memory no, because the need depends on the number of workers | Partly: the operator adds `mem_limit` |
| D4 | Scan images; know their origin | [Docker, rules 9 and 13][CSD] | Base images are named by version, not by checksum (`Dockerfile:2,12,13,29`). The libraries are checked, the image is not | Partly |
| D5 | A complete list of foreign components from known places | [ASVS 15.1.2][V15] | Two lock files with 450 packages, each with a checksum | Met |
| D6 | Fixed times by which a vulnerable component is replaced | [ASVS 15.1.1, 15.2.1][V15] | The check exists now (`make audit`) and found nothing on 2026-12-22. Nobody has set times | Partly |
| D7 | Fix the tools of the build by checksum | [GitHub][GH] | The build job has read rights only (`ci/github-actions.yml:11-12`), but its actions are named by version | Partly |
| D8 | No development features and no needless detail in production | [ASVS 13.4.2, 13.4.5, 13.4.6][V13] | No server header (`Dockerfile:50`), no documentation page. The machine-readable description of the interface stays public (`app/main.py:316`); it names routes and fields, no data | Met |
| D9 | Unsafe settings are noticed | [ASVS 13.1, 13.4][V13] | In production the server refuses to start without a key, an https address and a chosen registration mode, or with cookies over plain http (`app/core/config.py:183-217`) | Met |

## 11. Recommendations

In order of value. All but two are done.

| Order | What to do | State |
|---|---|---|
| 1 | Refuse common passwords, also variants of the name of the platform and of the user, and say why | Done (A2, A3). Open: a look-up in a collection of breached passwords, which would send a part of a hash to a foreign service |
| 2 | Record failed sign-ins with time, address and the account if it exists, never the name that was typed when it is unknown | Done (L1) |
| 3 | Ask for the password again before a token is created or the e-mail address is changed | Done, also for the two operations with which an administrator can open an account (S9) |
| 4 | Lengthen the lock with each round and let browsers that signed in to this account before pass a foreign lock | Done (A7, A8) |
| 5 | Call the cookie `__Host-sq_session` when it is sent over TLS | Done (S3) |
| 6 | Give new tokens an end date by default and offer to end them when the password changes | Done (S7, S10) |
| 7 | A second factor. Passkeys are better than codes from an app, because they cannot be given away on a false page. First for administrators | **Open**, large |
| 8 | Raise the minimum length to 15, or accept 10 and say so | **Decided**: 10 stays the default. 15 is recommended for servers that are open to everybody (`SQ_PASSWORD_MIN_LENGTH=15`); existing passwords stay valid |
| 9 | Encrypt stored model keys again after a new key was set, so that the old one can be thrown away | Done (K3) |
| 10 | Delete audit entries and read notifications after a fixed time | Done, also stored headlines (K8) |

For a private server with a few known people, `invite` or `closed` registration keeps most strangers from ever learning a user name.
On a server open to everybody, item 7 is the next thing to do.

## 12. What could not be checked

- **No attack was run.** This report compares rules with code. A test by somebody independent would find other things.
- **No real model was asked.** How often a planted instruction works on a given model is unknown. The design assumes that it works.
- **The reverse proxy, TLS versions, the firewall and disk encryption** belong to the operator. ASVS has requirements for them (V12, parts
  of V13) that nobody can answer from the source code.
- **Regular expressions** were not examined one by one for inputs that make them slow. Requests are at most 1 MiB, which bounds the
  damage only in part.
- **The base images** were not scanned for vulnerable system packages.
- Vulnerability databases know only what was reported. "Nothing found" is a statement about 2026-12-22.
- The 13 chapters of ASVS that were used hold 277 requirements; this report covers those that fit the platform and
  matter most. It is not a certificate for any level.

## 13. Sources

All pages were opened on 2026-12-22.

| Source | State |
|---|---|
| OWASP Application Security Verification Standard (ASVS) 5.0.0, chapters [V1], [V2], [V3], [V4], [V6], [V7], [V8], [V11], [V12], [V13], [V14], [V15], [V16] | Release of May 2025, the newest stable one on the [release page][VR] |
| NIST SP 800-63B-4: [assurance levels][NL], [authenticators][NA], [sessions][NS] | Pages stamped 2025-08-26 |
| OWASP Top 10 for LLM applications 2026: [LLM01][L1], [LLM02][L2], [LLM03][L3], [LLM06][L6], [LLM07][L7], [LLM08][L8], [LLM10][L10] | Pages of 2026-10-27. The project's overview page still lists the 2025 edition, with other numbers |
| OWASP Top 10 for agentic applications 2026: [ASI02][A2], [ASI03][A3], [ASI06][A6], [ASI09][A9] | December 2025 [D] |
| OWASP cheat sheets: [passwords][CSP], [sign-in][CSA], [CSRF][CSC], [SSRF][CSF], [secrets][CSS], [Docker][CSD], [logging][CSL], [agents][CSG] | No dates on the pages |
| [Design patterns for securing LLM agents against prompt injections][DP] | Version 3, 2025-06-27 |
| Meta, [Agents Rule of Two][ME] | 2025-10-31 |
| Anthropic, [Mitigate jailbreaks and prompt injections][AN] | No date on the page |
| OpenAI, [Guardrails and human review][OA]; [Designing agents to resist prompt injection][OB] | No date on the page; 2026-03-11 |
| GitHub, [Secure use of actions][GH] | No date on the page |

[V1]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x10-V1-Encoding-and-Sanitization.md
[V2]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x11-V2-Validation-and-Business-Logic.md
[V3]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x12-V3-Web-Frontend-Security.md
[V4]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x13-V4-API-and-Web-Service.md
[V6]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x15-V6-Authentication.md
[V7]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x16-V7-Session-Management.md
[V8]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x17-V8-Authorization.md
[V11]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x20-V11-Cryptography.md
[V12]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x21-V12-Secure-Communication.md
[V13]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x22-V13-Configuration.md
[V14]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x23-V14-Data-Protection.md
[V15]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x24-V15-Secure-Coding-and-Architecture.md
[V16]: https://raw.githubusercontent.com/OWASP/ASVS/v5.0.0/5.0/en/0x25-V16-Security-Logging-and-Error-Handling.md
[VR]: https://github.com/OWASP/ASVS/releases
[NL]: https://pages.nist.gov/800-63-4/sp800-63b/aal/
[NA]: https://pages.nist.gov/800-63-4/sp800-63b/authenticators/
[NS]: https://pages.nist.gov/800-63-4/sp800-63b/session/
[CSP]: https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html
[CSA]: https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html
[CSC]: https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html
[CSF]: https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html
[CSS]: https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html
[CSD]: https://cheatsheetseries.owasp.org/cheatsheets/Docker_Security_Cheat_Sheet.html
[CSL]: https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html
[CSG]: https://cheatsheetseries.owasp.org/cheatsheets/AI_Agent_Security_Cheat_Sheet.html
[L1]: https://genai.owasp.org/llm2026/llm012026-prompt-injection/
[L2]: https://genai.owasp.org/llm2026/llm022026-sensitive-information-disclosure/
[L3]: https://genai.owasp.org/llm2026/llm032026-excessive-agency/
[L6]: https://genai.owasp.org/llm2026/llm062026-unbounded-consumption/
[L7]: https://genai.owasp.org/llm2026/llm072026-misinformation/
[L8]: https://genai.owasp.org/llm2026/llm082026-hidden-context-exposure/
[L10]: https://genai.owasp.org/llm2026/llm102026-improper-output-handling/
[A2]: https://genai.owasp.org/agentic-applications-2026/asi02-tool-misuse-and-exploitation/
[A3]: https://genai.owasp.org/agentic-applications-2026/asi03-identity-and-privilege-abuse/
[A6]: https://genai.owasp.org/agentic-applications-2026/asi06-memory-context-poisoning/
[A9]: https://genai.owasp.org/agentic-applications-2026/asi09-human-agent-trust-exploitation/
[DP]: https://arxiv.org/html/2506.08837v3
[ME]: https://ai.meta.com/blog/practical-ai-agent-security/
[AN]: https://platform.claude.com/docs/en/test-and-evaluate/strengthen-guardrails/mitigate-jailbreaks
[OA]: https://developers.openai.com/api/docs/guides/agents/guardrails-approvals.md
[OB]: https://openai.com/index/designing-agents-to-resist-prompt-injection/
[GH]: https://docs.github.com/en/actions/reference/security/secure-use
