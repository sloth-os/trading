# Security: public guidance compared with the platform

Date of the comparison: 2026-12-22. The code was read on that day; line numbers are from that state. Paths without a prefix are below
`backend/`; paths that start with `frontend/`, `docs/`, `ci/` or a file name such as `Dockerfile` are below the repository root.

Marks: **[V]** read on the linked page, **[D]** known from a secondary source only, **[I]** a conclusion of this report. The rows of
the tables describe requirements that were read on the linked page, so they are all [V] unless a row says otherwise.

## 1. Findings

**No way was found for one user to read another user's data, or for an outsider to get in without a password.** That is the result
of reading the code and running its tests. It is not a penetration test, and nobody independent has done one.

The strongest parts are the ones where such platforms often fail: the server decides what a language model may do, not the
model's text; requests to addresses that users type in cannot reach the internal network; stored model keys are useless when
copied elsewhere.

The weakest part is **the password**. It is the only factor, and the platform accepts very common ones. Four things belong together:

| Weakness | What was seen | Why it matters |
|---|---|---|
| Common passwords are accepted | Registering with `1234567890` worked, and so did the platform's own name as a password | Both the OWASP standard and NIST demand a check against a list of common passwords |
| Failed sign-ins leave no trace | After eight wrong passwords the audit log held one entry, "account locked"; the eight attempts are nowhere | An operator cannot see somebody trying one password on many accounts |
| The lock can be turned against its owner | After eight wrong guesses the right password was refused for 15 minutes too. The counter then starts at zero, which leaves about 768 guesses per account and day [I] | Anybody who knows a user name can keep that user out, and a patient guesser is never stopped for good |
| A stolen session can become permanent | Creating an API token and changing the e-mail address do not ask for the password; a token has no end date unless the user sets one | Somebody at an unlocked screen can create an access that outlives the session |

These are in files that this piece of work was not allowed to change. Section 11 proposes what to do, in order of value.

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

TALLY

## 2. Passwords and sign-in

The two main sources differ in one number. The OWASP standard (ASVS 5.0.0, May 2025) asks for 8 characters and recommends 15.
NIST SP 800-63B-4 requires 15 when the password is the only factor, as it is here.

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| A1 | At least 8 characters, better 15; at least 15 when there is no second factor | [ASVS 6.2.1][V6], [NIST 3.1.1.2][NA] | At least 10, adjustable by the operator (`app/core/config.py:64`, `app/identity/service.py:138-140`) | Partly: enough for ASVS, too short for NIST |
| A2 | Refuse the most common passwords (at least the top 3000) | [ASVS 6.2.4][V6], [NIST 3.1.1.2][NA] | Only a password equal to the user name is refused (`app/identity/service.py:141`) | **Not met** |
| A3 | Refuse words that belong to the service, and passwords known from breaches | [ASVS 6.2.11, 6.2.12][V6] | No such list | **Not met** |
| A4 | No rules about character types, no cutting, long passwords and pasting allowed | [ASVS 6.2.5 to 6.2.9][V6] | No composition rules; up to 256 bytes, longer ones are never matched instead of being cut (`app/core/security.py:26,39`); normal password fields that password managers fill (`frontend/src/features/auth/SignInPage.tsx:93`) | Met |
| A5 | Store passwords with a slow, memory-hungry hash; Argon2id with at least 19 MiB and 2 rounds | [Password storage][CSP], [ASVS 11.4.2][V11] | Argon2id with 64 MiB, 3 rounds, 4 lanes; hashes are renewed at sign-in when the settings change (`app/core/security.py:20-39`, `app/identity/service.py:217,230`) | Met |
| A6 | Bring Unicode passwords into one standard form before hashing (a recommendation) | [NIST 3.1.1.2][NA] | The text is hashed as it arrives (`app/core/security.py:33-39`). An accented password typed on another system can fail [I] | Not met |
| A7 | Limit wrong attempts; at most 100 in a row, then the password must be renewed | [NIST 3.2.2][NA], [ASVS 6.3.1][V6] | 8 failures lock the account for 15 minutes, then counting starts again (`app/identity/service.py:209-212`); 30 requests in 5 minutes per address (`app/api/state.py:40`) | Partly: slowed down, never stopped |
| A8 | A lock must not become a way to keep others out | [Authentication][CSA] | The lock applies to everybody who uses the name, whatever address or browser they come from (`app/identity/service.py:201,240-244`) | **Not met** |
| A9 | Do not reveal which user names exist | [ASVS 6.3.8][V6] | Unknown names cost the same time and get the same answer (`app/identity/service.py:197-199`). A locked account answers differently before the password is checked (`:201`), and registration must say that a name is taken | Partly |
| A10 | Offer a second factor | [ASVS 6.3.3][V6], [NIST 2.1][NL] | None | **Not met**, known limitation |
| A11 | Temporary passwords are random and expire soon | [ASVS 6.4.1][V6] | 99 random bits, 72 hours, must be replaced before anything else works (`app/core/security.py:63`, `app/identity/service.py:59,247-254`, `app/api/deps.py:281-285`) | Met |
| A12 | An administrator can start a reset but cannot choose the password | [ASVS 6.4.6][V6] | The server chooses it (`app/identity/service.py:754`). The administrator does see it once, because there is no e-mail | Met |
| A13 | Changing the password needs the old one | [ASVS 6.2.3][V6] | Yes (`app/identity/service.py:454-479`) | Met |
| A14 | No built-in accounts | [ASVS 6.3.2][V6] | The first administrator comes from the operator's settings; there is no default password (`app/identity/service.py:635-668`) | Met |

A9 is a common compromise. A site with open registration cannot hide names without e-mail. In `invite` mode only people with an
invitation can ask, because the invitation is checked first.

## 3. Sessions and API tokens

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| S1 | Random session values of at least 128 bits, checked on the server | [ASVS 7.2][V7] | 256 random bits; the database holds only a hash (`app/core/security.py:54,68`, `app/identity/service.py:259-275`) | Met |
| S2 | The cookie is hidden from scripts, sent over TLS only, and not sent along with foreign requests | [ASVS 3.3.2, 3.3.4][V3], [NIST 5.1.1][NS] | `HttpOnly`, `Secure` whenever the public address is https, `SameSite=Lax` (`app/api/routers/auth.py:49-58`) | Met |
| S3 | The cookie name starts with `__Host-`, so that a neighbouring subdomain cannot plant one | [ASVS 3.3.1, 3.3.3][V3], [NIST 5.1.1][NS] | The name is `sq_session` (`app/api/deps.py:90`) | **Not met** |
| S4 | A session ends after a fixed time, at most 30 days for a single factor | [NIST 2.1.3][NL], [ASVS 7.3][V7] | 30 days at most, 7 days without use (`app/core/config.py:61-62`, `app/identity/service.py:329-341`) | Met |
| S5 | Signing in creates a new session and ends the one it replaces | [ASVS 7.2.4][V7] | A new one is created. The previous session of the same browser stays valid until it expires, unless the user signed out (`app/api/routers/auth.py:85-91`) | Partly |
| S6 | Signing out makes the session useless on the server | [ASVS 7.4.1][V7] | Yes (`app/api/routers/auth.py:95-106`) | Met |
| S7 | Disabling or deleting a user ends all their sessions | [ASVS 7.4.2][V7] | Every request reads the user's state (`app/identity/service.py:329-332,369-371`); an open event stream ends within a minute (`app/api/routers/stream.py:29,53`) | Met |
| S8 | After a password change the other sessions can be ended | [ASVS 7.4.3][V7] | They are ended always (`app/identity/service.py:477`). API tokens stay valid | Partly |
| S9 | Users see their sessions and can end them | [ASVS 7.5.2][V7] | Yes, but without asking for the password again (`app/api/routers/auth.py:143-165`) | Partly |
| S10 | Ask for the password again before the e-mail address or another way into the account changes | [ASVS 7.5.1][V7], [Authentication][CSA] | Not for the e-mail address (`app/identity/service.py:434-441`) nor for a new API token (`app/identity/service.py:583-615`). Deleting the account does ask (`:481`) | **Not met** |
| S11 | Long-lived access keys are limited in rights and time | [Secrets][CSS] | Tokens have scopes, are stored as a hash and never reach credentials or administration (`app/api/deps.py:268-278,306`). Without a choice by the user they never expire (`app/identity/service.py:610`) | Partly |

## 4. Browser protection

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| W1 | Foreign pages cannot make the browser send valid commands: a secret per session in a header of its own | [CSRF][CSC], [ASVS 3.5.1][V3] | Token per session in `X-CSRF-Token`, compared in constant time (`app/api/deps.py:249-255`) | Met |
| W2 | Also check where the request comes from | [CSRF][CSC] | `Origin` must be the configured public address (`app/api/deps.py:182-209`) | Met |
| W3 | A content policy that blocks foreign scripts, with `object-src 'none'` and `base-uri 'none'` | [ASVS 3.4.3][V3] | Own scripts only, no inline scripts (`app/api/middleware.py:40-54`). Inline styles are allowed because the chart library needs them | Met since this review |
| W4 | The policy names an address for reports of violations (highest level only) | [ASVS 3.4.7][V3] | None | Not met, not needed here |
| W5 | Browsers must use TLS for a year | [ASVS 3.4.1][V3] | Sent when the public address is https (`app/api/middleware.py:110-111`) | Met |
| W6 | No guessing of content types, no leaking of addresses, no embedding in foreign pages | [ASVS 3.4.4 to 3.4.6][V3] | `nosniff`, `no-referrer`, `frame-ancestors 'none'` on every answer (`app/api/middleware.py:103-107`) | Met |
| W7 | Other sites cannot hold on to the window or load protected data | [ASVS 3.4.8, 3.5.8][V3] | `Cross-Origin-Opener-Policy` and `Cross-Origin-Resource-Policy`, both `same-origin` (`app/api/middleware.py:107-108`) | Met since this review |
| W8 | Access from other sites only for listed ones | [ASVS 3.4.2][V3] | No other site is allowed; the feature does not exist in the server (`app/main.py`) | Met |
| W9 | Scripts from foreign servers only with a fixed checksum | [ASVS 3.6.1][V3] | The client is self-contained. The documentation page of the API is the exception, and is now off in production (`app/core/config.py:173`, `app/api/middleware.py:56-68`) | Met since this review |
| W10 | Text is shown as text, and only safe kinds of links work | [ASVS 1.2.2][V1], [ASVS 3.2.2][V3] | React escapes; Markdown drops HTML and filters links (`frontend/src/ui/Markdown.tsx:105`); no place inserts raw HTML | Met |
| W11 | No private data in the browser's permanent storage; private data is dropped at sign-out | [ASVS 14.3.1, 14.3.3][V14] | Only display settings and order numbers are stored (`frontend/src/lib/hooks/useLocalSetting.ts:14`). Data in memory is dropped when the session ends or another user signs in (`frontend/src/lib/session.tsx:95-102`) | Met |
| W12 | Private answers are not kept in caches | [ASVS 14.3.2][V14] | `no-store` on every API answer (`app/api/middleware.py:112-113`) | Met |

## 5. Access control and input

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| C1 | Rights are checked on the server, for each function | [ASVS 8.2.1, 8.3.1][V8] | One central dependency authenticates and checks scopes (`app/api/deps.py:258-285`). API tokens are refused wherever no scope is named | Met |
| C2 | Rights are checked for each object | [ASVS 8.2.2, 8.4.1][V8] | Rows are loaded together with their owner; a foreign one answers "not found" (for example `app/sim/access.py:65-70`, `app/workbench/strategies.py:135-138`). `tests/integration/test_api_isolation_matrix.py` tries the routes as another user | Met |
| C3 | Administration has its own barrier | [ASVS 8.2.1][V8] | All routes behind one check, with a browser session only, never a token (`app/api/routers/admin.py:48`, `app/api/deps.py:306-310`) | Met |
| C4 | Clients cannot set or see fields that are not meant for them | [ASVS 8.2.3][V8], [ASVS 15.3.1, 15.3.3][V15] | Unknown fields are refused (`app/api/schemas/common.py:61`); answers are built from separate models | Met |
| C5 | A change of rights takes effect at once | [ASVS 8.3.2][V8] | On the next request; for an open event stream within 60 seconds (`app/api/routers/stream.py:29,53`) | Met differently: the stream carries only messages for that user, so a minute is acceptable |
| C6 | Work in the background uses the rights of the user, not of the server | [ASVS 8.3.3][V8] | Jobs, bots and agents pass the owner's number to the same loaders (`app/ai/tools/trading.py:180-192`) | Met |
| C7 | Input is checked on the server against types and limits | [ASVS 2.2][V2] | Typed models everywhere, bodies up to 1 MiB (`app/api/middleware.py:31,128-161`) | Met |
| C8 | Limits against automated overuse | [ASVS 2.4.1][V2] | Buckets for writes, expensive work and model calls (`app/api/state.py:40-43`), quotas per user (`app/core/config.py:69-75`). Ordinary reads of one's own data have no limit | Partly |
| C9 | No way from input into database commands | [ASVS 1.2.4][V1] | Statements are built by the ORM with bound values. The only literal statement is `SELECT 1` (`app/api/routers/system.py:38`), besides fixed settings of SQLite | Met |
| C10 | User text is never run as code | [ASVS 1.3.2, 1.5.2][V1] | Strategy formulas have a parser of their own with a list of allowed elements, at most 500 characters, 200 elements and 25 levels (`app/quant/expr/parser.py:43-45`). No `eval`, no shell, no unpacking of foreign objects | Met |
| C11 | A proxy header cannot be forged to look like another address | [ASVS 4.1.3][V4], [ASVS 15.3.4][V15] | The header is read only from proxies the operator lists, from right to left (`app/api/deps.py:138-158`) | Met |
| C12 | Errors tell the user nothing internal | [ASVS 16.5.1, 16.5.4][V16] | One form for all errors; the unexpected ones show only a number to look up in the log (`app/api/middleware.py:118-122`, `app/api/errors.py:65-80`) | Met |
| C13 | An operation happens entirely or not at all, and only once | [ASVS 2.3.3, 2.3.4][V2] | Transactions; a proposal is claimed by one conditional update before it is carried out (`app/ai/proposals.py:216-233`) | Met |

C8: the server is one process, so a signed-in user who reads in a loop slows it down for all. A reverse proxy can limit this.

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
| K3 | Secrets can be exchanged | [Secrets][CSS], [ASVS 13.3.4][V13] | Several keys can be given; the first encrypts, all decrypt. Nothing encrypts the old entries again: `SecretBox.rotate` exists but is never called (`app/core/security.py:97`) | Partly: the old key has to stay configured |
| K4 | A vault for the secrets of the server | [ASVS 13.3.1][V13] | An environment variable from the operator | Not met; acceptable for one server, see below |
| K5 | A stored key works only where it belongs | [Secrets][CSS] | Owner, provider and host are sealed in with the key and compared when it is opened (`app/ai/providers.py:89-116`); a new host deletes the key | Met; more than the source asks |
| K6 | Never show a secret again | [ASVS 14.2.6][V14] | The interface returns "has a key" and the last characters (`app/ai/providers.py:216`, `app/core/security.py:126`) | Met |
| K7 | No secrets in addresses | [ASVS 14.2.1][V14] | Keys and tokens travel in headers. The invitation link carries its code in the address, where a proxy may log it (`frontend/src/features/admin/InvitesPanel.tsx:19`) | Partly: the code has a limited number of uses and can be withdrawn |
| K8 | Encrypt stored personal data | [LLM02:2026][L2] | Only model keys are encrypted. Chats, journals and e-mail addresses are plain in the database, whose file only the server's user can read since this review (`app/db/session.py:125-138`) | Partly: disk encryption is up to the operator |
| K9 | Delete what is no longer needed, on a schedule | [ASVS 14.2.7][V14] | Ended sessions after two days (`app/identity/service.py:64,556`). The audit log, with network addresses, and notifications stay without limit | Partly |

K4: a vault protects against people who can read the configuration of the server. On a single machine they can read its
memory as well. It becomes worthwhile when several servers or administrators share the platform [I].

## 8. Logging

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| L1 | Record successful and failed sign-ins | [ASVS 16.3.1][V16], [Logging][CSL] | Success and "account locked" are recorded (`app/identity/service.py:213,233`). A single failure is not, nor is an attempt with an unknown name | **Not met** |
| L2 | Record refused access | [ASVS 16.3.2][V16] | Nowhere: a refusal is only an answer to the caller (`app/api/errors.py:60-62`) | Not met |
| L3 | Record changes that matter for security | [ASVS 16.3.3][V16] | Tokens, passwords, model providers, invitations, settings and changes to users, with the acting user (`app/identity/service.py:478-822`, `app/api/routers/llm.py:135-273`, `app/api/routers/admin.py:196`) | Met |
| L4 | Text in a log cannot forge entries | [ASVS 16.4.1][V16], [Logging][CSL] | Control characters are escaped in both log formats (`app/core/logging.py:18-58`) | Met since this review |
| L5 | No secrets in logs | [ASVS 16.2.5][V16] | Known patterns of keys are masked (`app/core/logging.py:11-31`), and the exact key in use is removed from messages of providers (`app/llm/errors.py:140-159`) | Met |
| L6 | Send logs to a separate system | [ASVS 16.4.3][V16] | Written to standard output, optionally as JSON | Not applicable: the choice of a log system is the operator's |

## 9. Language models and agents

Every source agrees on the starting point: a language model cannot reliably tell an instruction from a piece of text it reads. OWASP
says in its 2026 edition that "no reliable prevention mechanism exists today" ([LLM01:2026][L1]) [V]. So the question is not whether
a planted headline can fool the model. The question is what a fooled model can do.

The answer for this platform: it can write a wrong text, save a private strategy, and propose or place orders with simulated
money inside limits the user has set. It cannot read other users' data, open an address, publish, see a key, or change its own limits.

| # | The guidance asks for | Source | What the code does | Verdict |
|---|---|---|---|---|
| M1 | Foreign text comes in through tool results, never in the instructions | [Anthropic][AN], [LLM01][L1] | So in the chat and for agents. The analyst puts its data, with headlines, into the user's message (`app/ai/analyst.py:415,470`) | Met differently: the analyst has no tools, and its answer is checked by code |
| M2 | Say what is foreign, and state the rule in the system prompt | [Anthropic][AN], [LLM01][L1] | News, descriptions and names are marked "untrusted" (`app/ai/tools/base.py:122`); the rule is in every system prompt (`app/ai/prompts/common.py`) | Met since this review; the names in a screener's result table are not marked one by one |
| M3 | Pass foreign text as JSON, so that it cannot close its own quotation marks | [Anthropic][AN] | Results and data are written as JSON (`app/ai/tools/base.py:142-172`) | Met |
| M4 | Remove invisible characters | [LLM01][L1] | Removed wherever text is marked as untrusted (`app/ai/tools/base.py:47-50,124`) | Met since this review |
| M5 | Let a second, small model screen foreign text | [Anthropic][AN] | No | Not met on purpose: it costs a call for each text, needs a second model from the user, and can be fooled as well |
| M6 | After reading foreign text an agent must not be able to trigger consequential actions | [Design patterns][DP], [Agents][CSG] | In the chat an order is only a proposal that a person approves (`app/ai/copilot.py:359-360`, `app/ai/tools/trading.py:192-243`). The strategy builder and the analyst have no tools at all (`app/ai/tools/registry.py:30-35`) | Met for chat, builder and analyst |
| M7 | Never combine foreign text, private data and the power to act without approval ("Rule of Two") | [Meta][ME], [LLM01][L1] | An agent set to `execute` combines all three. The user has to confirm this level (`frontend/src/features/agents/AgentForm.tsx:195,264`) | Not met on purpose, see below |
| M8 | Few, narrow tools; no "open this address" or "run this command" | [LLM03:2026][L3], [ASI02][A2] | Typed tools for each purpose; trade tools are missing without permission (`app/ai/tools/registry.py:28-55`). There is no tool that opens an address | Met |
| M9 | Tools act with the rights of the user | [LLM03][L3], [ASI03][A3] | The user comes from the server, never from the model (`app/ai/tools/trading.py:182`); a conversation can be tied to one account (`app/ai/tools/base.py:128-137`) | Met |
| M10 | Code, not the model, decides whether an action is allowed | [LLM03][L3], [LLM08:2026][L8] | Allowed symbols, order size, orders per run and day, daily loss, drawdown and short sales are checked before each order (`app/ai/risk.py:182-298`). No tool changes the limits | Met |
| M11 | Approval is tied to the exact action, expires, and is checked again when carried out | [Agents][CSG], [OpenAI][OA] | The order itself is stored and shown, not a summary; it expires; price and limits are checked again after the approval (`app/ai/proposals.py:204-273,308-358`) | Met |
| M12 | Memory of an agent is separate, limited, and protected against planted instructions | [ASI06][A6], [LLM01][L1] | Each agent has its own journal: 3 notes per run, 200 kept, 1,000 characters each, deletable by the user (`app/ai/agents.py:80-84,253-273,767`). The prompt calls it "memory, not instructions" (`:98`). Notes are not screened | Partly |
| M13 | The answer of a model is untrusted input | [LLM10:2026][L10] | Shown without HTML; structured answers must fit a schema (`app/llm/structured.py`), implausible trade plans are dropped (`app/ai/analyst.py`) | Met |
| M14 | Data must not leave through pictures or links | [LLM10][L10], [OpenAI][OB] | Pictures are never loaded (`frontend/src/ui/Markdown.tsx:69`); the content policy forbids foreign ones; links show their host and need a click | Met since this review |
| M15 | Limits for steps, tokens, time and cost | [LLM06:2026][L6] | Limits for each run (`app/ai/agents.py:138-145`, `app/llm/toolloop.py:111-128`), two calls at a time, a daily allowance on shared providers (`app/ai/usage.py:150-208`), a pause after three failures in a row (`app/ai/agents.py:1164`) | Met; with their own key users have no daily limit, so they should set one at the provider |
| M16 | No secrets in prompts; nothing depends on a prompt staying secret | [LLM08][L8] | The prompts contain rules only (`app/ai/prompts/`) | Met |
| M17 | Numbers come from checked sources | [LLM07:2026][L7] | Figures are computed by code and carry their time; the prompt forbids figures from memory (`app/ai/prompts/common.py`) | Partly: a wrong number in running text is not detected |
| M18 | Keep a record of what an agent did and why | [Agents][CSG], [ASI09][A9] | Each run stores its transcript, decision and orders (`app/db/models/ai.py:104-119`) | Met |
| M19 | Attack the system on purpose before release, also with attackers who know the defences | [LLM01][L1], [Agents][CSG] | Automatic tests with planted instructions check that the limits hold (`tests/unit/ai/test_ai_tools.py`), with a scripted model. No attack on a real model was tried, because this environment may not call one | Partly |

Entries of the OWASP lists that do not apply: foreign tool servers and plug-ins, training or fine-tuning, search in stored embeddings, agents
that talk to each other, and agents that run code. The platform has none of them.

**M7, agents that trade on their own.** This is the one deliberate departure. Meta's rule asks for human approval when an agent reads
foreign text, sees private data and changes something [V]. An agent on `execute` does all three. The reasons to accept it: the money is
simulated; the agent can only place orders in one account; it cannot send anything to the outside; the limits of M10 hold whatever the
model believes. What remains is that a planted headline can spoil a simulated track record. **With real money this mode would have to go, or
every order would need an approval.**

