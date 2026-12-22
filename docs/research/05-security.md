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

These are in files that this piece of work was not allowed to change. Section 9 proposes what to do, in order of value.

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

