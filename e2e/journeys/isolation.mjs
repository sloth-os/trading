// Two users on one server: nothing of one is visible to the other, on any page, through any route with an
// id, or on the event stream. The leaderboard is the one shared place, and only for accounts that opted in.

import { DatabaseSync } from 'node:sqlite'

import { check, checkEqual, PASSWORD, until } from '../harness.mjs'

export const env = { SQ_LIVE_TICK_SECONDS: '1' }

const SYMBOL = 'SYN-ALFA'
const LIVE_SYMBOL = 'SYN-COIN'
/** An id that no object has: the answer to a foreign id must look the same. */
const MISSING_ID = 987_654_321

const STRATEGY = {
  schema_version: 1,
  name: 'Alice secret sauce',
  mode: 'signals',
  universe: [SYMBOL],
  signals: { long_entry: 'close > 0', long_exit: 'close < 0' },
  sizing: { method: 'percent_equity', value: 0.5, max_positions: 1 },
}
const BACKTEST = { start: '2021-01-04', end: '2021-12-30', benchmark: 'SYN-MKTX', data_mode: 'synthetic' }

/** Every route below these paths that names an object must be in the list of attempts. */
const COVERED = /^\/(worlds|accounts|competitions|watchlists|jobs|auth|strategies|backtests|market)\//

/** Requests of an intruder on the owner's objects, one per route: `[method, route, ids, body, query]`. */
function attempts(ids) {
  const order = { account_id: ids.account, order_id: ids.order }
  const account = { account_id: ids.account }
  const world = { world_id: ids.world }
  const newOrder = { symbol: SYMBOL, side: 'buy', type: 'market', qty: '1' }
  return [
    ['GET', '/worlds/{world_id}', world],
    ['PATCH', '/worlds/{world_id}', world, { name: 'mine now' }],
    ['DELETE', '/worlds/{world_id}', world],
    ['POST', '/worlds/{world_id}/step', world, { steps: 1 }],
    ['POST', '/worlds/{world_id}/play', world, {}],
    ['POST', '/worlds/{world_id}/pause', world],
    ['POST', '/worlds/{world_id}/run-to', world, { date: '2024-03-01' }],
    ['GET', '/accounts/{account_id}', account],
    ['PATCH', '/accounts/{account_id}', account, { name: 'mine now' }],
    ['DELETE', '/accounts/{account_id}', account],
    ['POST', '/accounts/{account_id}/reset', account, {}],
    ['POST', '/accounts/{account_id}/cash', account, { action: 'withdraw', amount: '100' }],
    ['GET', '/accounts/{account_id}/positions', account],
    ['GET', '/accounts/{account_id}/equity', account],
    ['GET', '/accounts/{account_id}/performance', account],
    ['GET', '/accounts/{account_id}/habits', account],
    ['GET', '/accounts/{account_id}/fills', account],
    ['GET', '/accounts/{account_id}/ledger', account],
    ['GET', '/accounts/{account_id}/trades', account],
    ['GET', '/accounts/{account_id}/orders', account],
    ['POST', '/accounts/{account_id}/orders', account, newOrder],
    ['DELETE', '/accounts/{account_id}/orders', account],
    ['POST', '/accounts/{account_id}/orders/preview', account, newOrder],
    ['GET', '/accounts/{account_id}/orders/{order_id}', order],
    ['PATCH', '/accounts/{account_id}/orders/{order_id}', order, { qty: '1' }],
    ['DELETE', '/accounts/{account_id}/orders/{order_id}', order],
    ['POST', '/accounts/{account_id}/positions/{symbol}/close', { ...account, symbol: SYMBOL }, {}],
    ['GET', '/competitions/{competition_id}', { competition_id: ids.competition }],
    ['GET', '/competitions/{competition_id}/standings', { competition_id: ids.competition }],
    ['PATCH', '/competitions/{competition_id}', { competition_id: ids.competition }, { name: 'mine now' }],
    ['DELETE', '/competitions/{competition_id}', { competition_id: ids.competition }],
    ['POST', '/competitions/{competition_id}/join', { competition_id: ids.competition }],
    ['POST', '/competitions/{competition_id}/leave', { competition_id: ids.competition }],
    ['POST', '/competitions/{competition_id}/join-code', { competition_id: ids.competition }],
    ['PATCH', '/watchlists/{watchlist_id}', { watchlist_id: ids.watchlist }, { name: 'mine now' }],
    ['DELETE', '/watchlists/{watchlist_id}', { watchlist_id: ids.watchlist }],
    ['POST', '/watchlists/{watchlist_id}/items', { watchlist_id: ids.watchlist }, { symbols: ['SYN-BYTE'] }],
    ['PUT', '/watchlists/{watchlist_id}/items/{symbol}', { watchlist_id: ids.watchlist, symbol: 'SYN-BYTE' }],
    ['DELETE', '/watchlists/{watchlist_id}/items/{symbol}', { watchlist_id: ids.watchlist, symbol: SYMBOL }],
    ['GET', '/jobs/{job_id}', { job_id: ids.job }],
    ['POST', '/jobs/{job_id}/cancel', { job_id: ids.job }],
    ['DELETE', '/auth/sessions/{session_id}', { session_id: ids.session }],
    ['DELETE', '/auth/tokens/{token_id}', { token_id: ids.token }],
    ['GET', '/strategies/{strategy_id}', { strategy_id: ids.strategy }],
    ['PATCH', '/strategies/{strategy_id}', { strategy_id: ids.strategy }, { name: 'mine now' }],
    ['DELETE', '/strategies/{strategy_id}', { strategy_id: ids.strategy }],
    ['POST', '/strategies/{strategy_id}/fork', { strategy_id: ids.strategy }],
    ['GET', '/strategies/{strategy_id}/versions', { strategy_id: ids.strategy }],
    ['GET', '/backtests/{backtest_id}', { backtest_id: ids.backtest }],
    ['DELETE', '/backtests/{backtest_id}', { backtest_id: ids.backtest }],
    ['GET', '/backtests/{backtest_id}/artifacts', { backtest_id: ids.backtest }],
    ['POST', '/backtests/{backtest_id}/cancel', { backtest_id: ids.backtest }],
    // The owner's replay world as the source of market data, and as a place for an account.
    ['GET', '/market/instruments/{symbol}', { symbol: SYMBOL }, undefined, world],
    ['GET', '/market/fundamentals/{symbol}', { symbol: SYMBOL }, undefined, world],
    ['GET', '/market/quotes', {}, undefined, { symbols: SYMBOL, ...world }],
    ['GET', '/market/bars', {}, undefined, { symbol: SYMBOL, ...world }],
    ['GET', '/market/news', {}, undefined, { symbol: SYMBOL, ...world }],
    ['GET', '/market/search', {}, undefined, { q: 'SYN', ...world }],
    ['GET', '/market/overview', {}, undefined, world],
    ['GET', '/market/clock', {}, undefined, world],
    ['POST', '/market/indicators', {}, { symbol: SYMBOL, ...world, expressions: [{ name: 'a', expr: 'sma(close, 5)' }] }],
    ['POST', '/accounts', {}, { name: 'Squatter', ...world }],
    ['POST', '/backtests', {}, { strategy_id: ids.strategy, config: BACKTEST }],
  ]
}

const fill = (route, values) => route.replace(/\{(\w+)\}/g, (_, name) => encodeURIComponent(String(values[name])))

/** The same request with every numeric id replaced by one that does not exist. */
const withMissingIds = (value) =>
  value && Object.fromEntries(Object.entries(value).map(([name, item]) => [name, /_id$/.test(name) ? MISSING_ID : item]))

/** End-of-day snapshots that let an account be ranked: the live world cannot pass five sessions in a test. */
function seedTrackRecord(database, accountId, equities) {
  const insert = database.prepare('INSERT OR REPLACE INTO equity_snapshots (account_id, ts, kind, equity, cash, long_value, short_value, net_flow) VALUES (?, ?, ?, ?, ?, 0, 0, 0)')
  database.prepare('DELETE FROM equity_snapshots WHERE account_id = ?').run(accountId)
  equities.forEach((equity, index) => {
    const day = new Date(Date.now() - (equities.length - index) * 86_400_000).toISOString().slice(0, 10)
    insert.run(accountId, `${day} 21:00:00.000000`, 'eod', equity, equity)
  })
}

export async function run(h) {
  const alice = await h.actor('alice')
  const bob = await h.actor('bob')
  const ids = {}
  let publicAccount = null
  let bobAccount = null

  await h.step('the owner builds a world, an account, orders, a watchlist, a strategy and a backtest', async () => {
    await alice.register({ username: 'alice', displayName: 'Alice Owner' })
    await bob.register({ username: 'bob', displayName: 'Bob Neighbour' })
    const world = await alice.call('POST', '/worlds', { name: 'Alice time machine', start: '2024-01-02', data_mode: 'synthetic' })
    const account = await alice.call('POST', '/accounts', {
      name: 'Alice margin account',
      world_id: world.id,
      kind: 'margin',
      starting_cash: '10000',
      // Any loss on a fully leveraged position is a margin call: the source of a notification.
      settings: { maintenance_long: '0.5' },
    })
    await alice.call('POST', `/accounts/${account.id}/orders`, { symbol: SYMBOL, side: 'buy', type: 'market', qty: '165' })
    await alice.stepWorld(world.id)
    const working = await alice.call('POST', `/accounts/${account.id}/orders`, { symbol: SYMBOL, side: 'sell', type: 'limit', qty: '10', limit_price: '900', tif: 'gtc' })
    const watchlist = await alice.call('POST', '/watchlists', { name: 'Alice picks', symbols: [SYMBOL] })
    const competition = await alice.call('POST', '/competitions', { name: 'Alice cup', market: 'generated', visibility: 'private', start: '2024-01-02', end: '2024-01-31' })
    const strategy = await alice.call('POST', '/strategies', { spec: STRATEGY })
    const backtest = await alice.call('POST', '/backtests', { strategy_id: strategy.id, config: BACKTEST })
    const token = await alice.call('POST', '/auth/tokens', { current_password: PASSWORD, name: 'alice script', scopes: ['read'] })
    const [session] = await alice.get('/auth/sessions')
    const listed = (await alice.get('/auth/tokens')).find((item) => item.name === 'alice script')
    check(token.token.startsWith('sqt_'), 'the API token was not created')
    Object.assign(ids, { world: world.id, account: account.id, order: working.id, watchlist: watchlist.id, competition: competition.id, strategy: strategy.id, backtest: backtest.id, job: backtest.job_id, session: session.id, token: listed.id })
    for (const [name, id] of Object.entries(ids)) check(id !== undefined && id !== null, `no id for ${name}`)
    await until(async () => (await alice.get(`/backtests/${backtest.id}`)).status === 'done', 'the backtest to finish', { timeoutMs: 60_000 })
  })

  await h.step('the owner sees a margin call as a notification', async () => {
    for (let session = 0; session < 10 && (await alice.list('/notifications')).length === 0; session += 1) await alice.stepWorld(ids.world)
    const [notice] = await alice.list('/notifications')
    check(notice, 'no margin call within ten sessions')
    const page = alice.page
    const bell = page.getByRole('button', { name: /^Notifications/ })
    await until(async () => /unread/.test(await bell.getAttribute('aria-label')), 'the unread count on the bell')
    await bell.click()
    await page.getByRole('dialog', { name: 'Notifications' }).getByText(notice.title).first().waitFor()
    await alice.shot('owner-notifications')
    await page.keyboard.press('Escape')
  })

  await h.step('every page of the neighbour is empty', async () => {
    const page = bob.page
    await bob.goto('/simulator/worlds')
    const worlds = page.getByRole('table', { name: 'Worlds', exact: true })
    await worlds.getByText('Live market').waitFor()
    checkEqual(await worlds.locator('tbody tr').count(), 1, 'worlds the neighbour sees')
    await page.getByRole('button', { name: /^World:/ }).click()
    checkEqual((await page.getByRole('menu').getByRole('menuitem').allTextContents()).length, 1, 'worlds in the neighbour’s header menu')
    await page.keyboard.press('Escape')
    await bob.shot('neighbour-worlds')
    for (const [path, text] of [
      ['/simulator/accounts', 'No paper account yet'],
      ['/markets', 'No watchlist yet'],
      ['/notifications', 'No notifications yet'],
      ['/strategies', /No strateg/i],
      ['/backtests', /No backtest/i],
    ]) {
      await bob.goto(path)
      await page.getByText(text).first().waitFor()
      check(!/alice/i.test(await page.locator('body').innerText()), `${path} of the neighbour mentions Alice`)
    }
    checkEqual(await page.getByRole('button', { name: /^Notifications/ }).getAttribute('aria-label').then((label) => /\d/.test(label)), false, 'an unread count for the neighbour')
    checkEqual((await bob.list('/worlds')).map((world) => world.id).join(), '1', 'worlds listed for the neighbour')
    for (const path of ['/accounts', '/competitions', '/watchlists', '/notifications', '/jobs', '/strategies', '/backtests', '/strategies/public']) {
      checkEqual((await bob.list(path)).length, 0, `items of GET ${path} for the neighbour`)
    }
    check(!(await bob.get('/auth/tokens')).some((token) => token.id === ids.token), 'the neighbour sees the owner’s API token')
    checkEqual((await bob.get('/auth/sessions')).length, 1, 'sessions the neighbour sees')
  })

  await h.step('no route answers for a foreign id: 404, as for an id that does not exist', async () => {
    const wrong = []
    for (const [method, route, values, body, query] of attempts(ids)) {
      const foreign = await bob.api(method, fill(route, values), body, { query })
      const missing = await bob.api(method, fill(route, withMissingIds(values)), withMissingIds(body), { query: withMissingIds(query) })
      const label = `${method} ${route}`
      if (foreign.status !== 404) wrong.push(`${label} answered ${foreign.status}: ${JSON.stringify(foreign.body).slice(0, 200)}`)
      else if (missing.status !== 404 || missing.body.error.code !== foreign.body.error.code || missing.body.error.message !== foreign.body.error.message) {
        wrong.push(`${label} tells a foreign id (${foreign.body.error.code}: ${foreign.body.error.message}) from a missing one (${missing.status} ${missing.body?.error?.code}: ${missing.body?.error?.message})`)
      }
    }
    check(wrong.length === 0, `routes that reveal foreign objects:\n         ${wrong.join('\n         ')}`)
    const byWorld = await bob.api('GET', '/accounts', undefined, { query: { world_id: ids.world } })
    check(byWorld.status === 404 || byWorld.body.items.length === 0, 'GET /accounts?world_id= lists accounts of a foreign world')

    // A route added later must be added to the list above.
    const { paths } = await bob.get('/openapi.json')
    const tried = new Set(attempts(ids).map(([method, route]) => `${method} ${route}`))
    const untried = []
    for (const [path, operations] of Object.entries(paths)) {
      const route = path.replace(/^\/api\/v1/, '')
      if (!route.includes('{') || !COVERED.test(route)) continue
      for (const method of Object.keys(operations)) if (!tried.has(`${method.toUpperCase()} ${route}`)) untried.push(`${method.toUpperCase()} ${route}`)
    }
    check(untried.length === 0, `routes without an isolation check: ${untried.join(', ')}`)
  })

  await h.step('the owner’s objects are untouched', async () => {
    const world = await alice.get(`/worlds/${ids.world}`)
    checkEqual(world.name, 'Alice time machine', 'name of the world')
    checkEqual(world.status, 'paused', 'status of the world')
    const account = await alice.get(`/accounts/${ids.account}`)
    checkEqual(account.name, 'Alice margin account', 'name of the account')
    checkEqual(account.reset_count, 0, 'resets of the account')
    checkEqual(account.net_deposits, '10000.00', 'net deposits of the account')
    checkEqual((await alice.get('/auth/sessions')).length, 1, 'sessions of the owner')
    checkEqual((await alice.get('/auth/tokens')).length, 1, 'API tokens of the owner')
    checkEqual((await alice.list('/watchlists'))[0].items.map((item) => item.symbol).join(), SYMBOL, 'symbols of the watchlist')
    checkEqual((await alice.list('/strategies')).map((strategy) => strategy.name).join(), STRATEGY.name, 'strategies of the owner')
    checkEqual((await alice.list('/competitions')).map((competition) => `${competition.name}: ${competition.members}`).join(), 'Alice cup: 0', 'competitions of the owner')
  })

  await h.step('pages opened with a foreign id show nothing', async () => {
    const page = bob.page
    for (const [path, api] of [
      [`/backtests/${ids.backtest}`, '/backtests/'],
      [`/strategies/${ids.strategy}`, '/strategies/'],
    ]) {
      await bob.expectingStatus(404, api, async () => {
        await bob.goto(path)
        await page.getByText(/not found|does not exist/i).first().waitFor()
      })
      check(!/secret sauce/i.test(await page.locator('body').innerText()), `${path} shows the owner’s strategy to the neighbour`)
    }
    await bob.shot('foreign-strategy')
  })

  await h.step('the event stream carries only the user’s own events', async () => {
    let ownerEvents = []
    const neighbourEvents = await bob.streamEvents(async () => {
      ownerEvents = await alice.streamEvents(async () => {
        await alice.call('PATCH', `/accounts/${ids.account}`, { name: 'Alice margin account' })
        await alice.stepWorld(ids.world, 2)
        const live = await alice.call('POST', '/accounts', { name: 'Alice live', world_id: 1 })
        await alice.call('POST', `/accounts/${live.id}/orders`, { symbol: LIVE_SYMBOL, side: 'buy', type: 'market', notional: '1000' })
        await until(async () => (await alice.list(`/accounts/${live.id}/fills`)).length === 1, 'the live order to fill')
        const backtest = await alice.call('POST', '/backtests', { strategy_id: ids.strategy, config: BACKTEST })
        await until(async () => (await alice.get(`/backtests/${backtest.id}`)).status === 'done', 'the backtest to finish', { timeoutMs: 60_000 })
        ids.live = live.id
      })
    })
    const kinds = new Set(ownerEvents.map((event) => event.event))
    for (const kind of ['world', 'order', 'fill', 'account', 'job', 'quote']) check(kinds.has(kind), `the owner received no ${kind} event (${[...kinds].join(', ')})`)
    // The page "Markets", which the neighbour opened before, keeps asking for the prices of its indices for a while.
    const ownSymbols = new Set((await bob.get('/market/overview', { world_id: 1 })).indices.map((item) => item.symbol))
    check(!ownSymbols.has(LIVE_SYMBOL), `the neighbour follows ${LIVE_SYMBOL} himself, so its quotes prove nothing`)
    const foreign = neighbourEvents.filter((event) => !(event.event === 'quote' && ownSymbols.has(event.data.symbol)))
    checkEqual(JSON.stringify(foreign), '[]', 'events the neighbour received, apart from quotes of the indices')
  })

  await h.step('the leaderboard shows only accounts that opted in', async () => {
    publicAccount = await alice.call('POST', '/accounts', { name: 'Alice public', world_id: 1, is_public: true })
    bobAccount = await bob.call('POST', '/accounts', { name: 'Bob private', world_id: 1 })
    // An open page asks again once the server is back. The foreign strategy of the step before would answer 404 once more.
    await bob.goto('/simulator/leaderboard')
    await bob.page.getByText('Nobody is ranked yet').waitFor()
    await h.restartServer({
      whileStopped: (path) => {
        const database = new DatabaseSync(path)
        try {
          seedTrackRecord(database, publicAccount.id, [100_000, 101_000, 100_500, 102_000, 103_000, 104_000, 105_000])
          seedTrackRecord(database, ids.live, [100_000, 120_000, 130_000, 140_000, 150_000, 160_000, 170_000])
          seedTrackRecord(database, bobAccount.id, [100_000, 110_000, 111_000, 112_000, 113_000, 114_000, 115_000])
        } finally {
          database.close()
        }
      },
    })
    const page = bob.page
    await bob.goto('/simulator/leaderboard')
    const table = page.getByRole('table', { name: 'Leaderboard' })
    await table.getByText('Alice Owner').waitFor()
    checkEqual(await table.locator('tbody tr').count(), 1, 'rows of the leaderboard')
    await table.getByText('+5.00%').waitFor()
    await bob.shot('leaderboard')
    await bob.checkLayout('leaderboard')
    const board = await bob.get('/leaderboard')
    checkEqual(board.entries.map((entry) => entry.account_name).join(), 'Alice public', 'ranked accounts')
    checkEqual(board.entries[0].is_mine, false, 'the ranked account belongs to someone else')
    checkEqual(board.pending_account_ids.length, 0, 'the neighbour’s pending accounts')
    checkEqual((await bob.api('GET', `/accounts/${publicAccount.id}`)).status, 404, 'a ranked account opened by the neighbour')

    // Leaving the leaderboard takes effect at once.
    const owner = alice.page
    await alice.goto('/simulator/accounts')
    await owner.getByRole('button', { name: 'Actions: Alice public' }).click()
    await owner.getByRole('menuitem', { name: 'Settings and rules' }).click()
    const dialog = owner.getByRole('dialog')
    await dialog.getByRole('checkbox', { name: /public leaderboard/ }).click()
    await dialog.getByRole('button', { name: 'Save settings' }).click()
    await owner.getByText('Account settings saved').first().waitFor()
    checkEqual((await bob.get('/leaderboard')).entries.length, 0, 'ranked accounts after the owner left')
    await page.reload()
    await page.getByText('Nobody is ranked yet').waitFor()
  })
}
