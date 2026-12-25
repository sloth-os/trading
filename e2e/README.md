# End-to-end journeys

Real-browser checks of the whole product: the built web client, served by the real backend, on generated
market data and the built-in demo model. No network access is needed. Each journey gets its own server on a
free port with an empty temporary data directory, so journeys do not affect each other.

## Requirements

- Node 22.13 or newer (`node:sqlite` is used to seed track records)
- [uv](https://docs.astral.sh/uv/) and the backend's environment: `cd backend && uv sync`
- Playwright and its Chromium, resolvable by `require('playwright')` from this directory; for a global
  installation, set `NODE_PATH="$(npm root -g)"`
- a built web client: `cd frontend && pnpm install && pnpm build`

## Usage

```sh
node e2e/run.mjs                    # every journey, two at a time
node e2e/run.mjs auth trading       # only these
node e2e/run.mjs --jobs 1 trading   # one at a time; output appears as it happens
```

One line is printed per step and a table at the end. The exit status is 0 when everything passed, 1 when a
journey failed and 2 for wrong arguments. After a failure the server log and the data directory are kept, and
their location is printed.

| Variable | Meaning | Default |
|---|---|---|
| `E2E_STATIC_DIR` | directory of the built web client | `frontend/dist` |
| `E2E_SHOTS` | where screenshots go, one directory per journey | a temporary directory (printed) |

Settings of the calling shell (`SQ_*` and keys of model providers) are not passed to the server.

## Journeys

| Journey | Covers |
|---|---|
| `auth` | registration, common passwords, sign-in, lockout and known browsers, failed attempts in the audit log, profile, preferences, sessions, API tokens, password reset by the administrator, invitations, account deletion |
| `trading` | replay world, account, charts, every order type, remarks in the ticket and the switch for them, play and pause, fills and the cash ledger to the cent, habits |
| `competition` | an organizer, two members and an outsider on a generated market: join code, the rules before joining, order refusals before the start, beyond the largest position and after the end, a member with too few trades, the clock moves for the organizer only, standings against the accounts' equity, final standings after a restart |
| `isolation` | two users: pages, every route with an id, event stream; the opt-in leaderboard |
| `markets` | the screener checked against bars, a watchlist from its result, four indicators and names without a place to break on a phone, market data sources in the administration |
| `quant` | a strategy from a template, form and JSON view, versions, gallery, backtest, optimization and walk-forward pages against the API, the count of tries, bots |
| `consistency` | a backtest and a bot in a replay world make the same trades and end with the same equity (API only, several minutes) |
| `ai` | the AI features on the demo model: copilot, trade proposals, stopping an answer, analyst, its scorecard in a replay world, strategy builder, trading agents in a replay world, usage |
| `providers` | model providers on both wire protocols against mock servers: keys, connection test, capabilities, request shapes, retries, degradation, refusals, cut streams, egress guard |
| `layout` | every navigation page and the main detail pages with long names and large figures, in a time zone with a long name, at 360, 390, 640, 768, 820, 1280 and 1536 px, light and dark, and at 1280, 1366 and 1536 px beside the docked copilot: nothing wider than the window, no table wider than its card, no overlapping header controls, no console error, no two pages with the same title; menus longer than the window scroll |
| `restart` | sessions, worlds, accounts, working orders and the replay clock survive a restart; the orders still fill |

## Writing a journey

Add `journeys/<name>.mjs`; the runner finds it by name.

```js
import { checkEqual } from '../harness.mjs'

export const env = { SQ_LIVE_TICK_SECONDS: '1' } // optional: extra settings of the server, or an (async) function that returns them

export async function run(h) {
  const ann = await h.actor('ann') // a browser context with its own cookies
  await h.step('a new user has no accounts', async () => {
    await ann.register({ username: 'ann' })
    checkEqual((await ann.list('/accounts')).length, 0, 'accounts')
    await ann.goto('/simulator/accounts')
    await ann.shot('accounts')
  })
}
```

- A step fails on an exception and also on any console error, page error, failed request or 5xx answer during
  it. Wrap an action that is meant to be refused in `actor.expectingStatus(status, urlPart, action)`.
  Pages also ask on their own: wait for `actor.quiet()` before ending or replacing a session, and leave a page that
  shows a refusal before restarting the server, because an open page asks again once the server is back.
- `actor.api` returns any answer; `actor.call`, `get` and `list` fail unless the request succeeded.
- `until(condition, what)` waits; do not sleep. `SYN-COIN` trades around the clock, so live orders for it fill
  at any hour; shares fill only in replay worlds or during market hours.
- `h.restartServer({ env, whileStopped })` restarts on the same data.
- Money is compared exactly with `units()`, never as a floating-point number.

## Mock model servers

`mock-llm/` holds two scripted model endpoints without dependencies: `OpenAIMock` (chat completions) and
`ClaudeMock` (messages). They check the shape of what they receive the way the real protocols do, answer
deterministically, record every request in `requests`, and misbehave on demand:

```js
const mock = await new OpenAIMock({ keys: ['mock-key'], models: ['mock-large'] }).listen()
mock.misbehave('rate-limit', { retryAfter: 2 }) // or unauthorized, cut-stream, refusal, slow-first-byte
mock.rejected.add('max_tokens') // answer 400 to requests with this parameter
```

To try the web client against one by hand, run `node e2e/mock-llm/serve.mjs openai 8931` (or `claude`), start
the backend with `SQ_LLM_ALLOWED_PRIVATE_HOSTS=127.0.0.1:8931` and add the endpoint under Settings > Model
providers with the key `mock-key`.
