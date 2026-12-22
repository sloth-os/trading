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
| `auth` | registration, sign-in and lockout, profile, preferences, sessions, API tokens, invitations, account deletion |
| `trading` | replay world, account, charts, every order type, play and pause, fills and the cash ledger to the cent |
| `isolation` | two users: pages, every route with an id, event stream; the opt-in leaderboard |
| `markets` | the screener checked against bars, a watchlist from its result, market data sources in the administration |
| `quant` | a strategy from a template, form and JSON view, versions, gallery, backtest and optimization pages against the API, bots |
| `consistency` | a backtest and a bot in a replay world make the same trades and end with the same equity (API only, several minutes) |
| `restart` | sessions, worlds, accounts, working orders and the replay clock survive a restart; the orders still fill |

## Writing a journey

Add `journeys/<name>.mjs`; the runner finds it by name.

```js
import { checkEqual } from '../harness.mjs'

export const env = { SQ_LIVE_TICK_SECONDS: '1' } // optional: extra settings of the server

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
- `actor.api` returns any answer; `actor.call`, `get` and `list` fail unless the request succeeded.
- `until(condition, what)` waits; do not sleep. `SYN-COIN` trades around the clock, so live orders for it fill
  at any hour; shares fill only in replay worlds or during market hours.
- `h.restartServer({ env, whileStopped })` restarts on the same data.
- Money is compared exactly with `units()`, never as a floating-point number.
