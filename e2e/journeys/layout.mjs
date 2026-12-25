// Layout: every page of the navigation and the main detail pages, filled with data, on two phones, in half a window, on two
// tablets and on two desktop screens in both themes, and with the copilot docked beside it. Nothing is wider than the window, no
// table is wider than its card, the controls of the header do not cover each other, no page reports an error, and every page gives
// the browser tab a title of its own. The last entry of a menu that is longer than the window can be reached.

import { checkEqual, PASSWORD, until } from '../harness.mjs'

export const env = { SQ_LIVE_TICK_SECONDS: '1' }

const SYMBOL = 'SYN-ALFA'
const OTHER_SYMBOL = 'SYN-BYTE'
const LIVE_SYMBOL = 'SYN-COIN'
/** Long names are what breaks a narrow layout, and most of all those without a place to break. */
const WORLD = 'The years after the great interest rate turn'
const ACCOUNT = 'Long-term savings for the time after the last working day'
const STRATEGY = 'momentum_strategy_long_only_2026_final'
const MEMBER = 'annika.schneider.wiwi'
const INVITED = 'annika.schneider@wirtschaft.uni-beispiel.example'
/** The header of a time column names the zone when it is neither the exchange's nor UTC, which is short: this one is long. */
const ZONE = 'America/Los_Angeles'
const PHONE = { width: 390, height: 844 }
const SIZES = [{ width: 1280, height: 800 }, { width: 1536, height: 864 }, { width: 820, height: 1180 }, { width: 768, height: 1024 }, { width: 640, height: 900 }, { width: 360, height: 740 }, PHONE]
/** Windows in which the copilot stands beside the page and takes a good part of its width. */
const DOCKED = [{ width: 1280, height: 800 }, { width: 1366, height: 768 }, { width: 1536, height: 864 }]
/** A phone on its side. */
const SIDEWAYS = { width: 740, height: 360 }
const THEMES = ['light', 'dark']
const BACKTEST = { start: '2023-01-03', end: '2023-12-29', data_mode: 'synthetic', symbols: [SYMBOL], benchmark: null }

export async function run(h) {
  const user = await h.actor('lena', { timezoneId: ZONE })
  const page = user.page
  const ids = {}
  const titles = new Map()

  const finished = (path) =>
    until(async () => {
      const item = await user.get(path)
      return ['queued', 'running'].includes(item.status) ? null : item
    }, `${path} to finish`, { timeoutMs: 60_000 })
  /** The page has loaded its data: no placeholder is left. */
  const settled = async (path) => {
    await page.locator('main h1').first().waitFor()
    await until(
      () => page.evaluate(() => document.querySelectorAll('main [role=status][aria-label^=Loading], main .animate-pulse-soft, main [aria-busy=true]').length === 0),
      `${path} to show its data`,
      { intervalMs: 50 },
    )
  }
  const checkPages = async (paths) => {
    for (const path of paths) {
      await user.goto(path)
      await settled(path)
      const title = await page.title()
      const address = path.replace(/[?&]tab=.*/, '')
      checkEqual(titles.get(title) ?? address, address, `the other page that is called "${title}"`)
      titles.set(title, address)
      for (const viewport of SIZES) {
        await page.setViewportSize(viewport)
        for (const colorScheme of THEMES) {
          await page.emulateMedia({ colorScheme })
          for (const problem of await user.layoutProblems()) h.problems.record('layout', `${path} at ${viewport.width} px (${colorScheme}): ${problem}`)
        }
      }
      await user.shot(`${path === '/' ? 'dashboard' : path} phone`)
      await page.setViewportSize(SIZES[0])
      const copilot = (action) => page.locator('header').getByRole('button', { name: `${action} Copilot` })
      if ((await copilot('Open').count()) === 0) continue // the pages of the copilot itself
      await copilot('Open').click()
      await page.getByRole('complementary', { name: 'Copilot' }).getByRole('textbox').waitFor()
      for (const viewport of DOCKED) {
        await page.setViewportSize(viewport)
        for (const problem of await user.layoutProblems()) h.problems.record('layout', `${path} at ${viewport.width} px beside the copilot: ${problem}`)
      }
      await page.setViewportSize(SIZES[0])
      await copilot('Close').click()
    }
  }

  await h.step('a user with something on every page', async () => {
    await user.register({ username: 'lena', displayName: 'Lena Layout-Schwarzenberger' })
    const world = await user.call('POST', '/worlds', { name: WORLD, start: '2024-03-01', data_mode: 'synthetic' })
    const account = await user.call('POST', '/accounts', { name: ACCOUNT, world_id: world.id, starting_cash: '1000000000' })
    const live = await user.call('POST', '/accounts', { name: 'Live account', world_id: 1, is_public: true })
    const agents = await user.call('POST', '/accounts', { name: 'Agent account', world_id: world.id })
    const order = (target, body) => user.call('POST', `/accounts/${target.id}/orders`, body)
    await order(account, { symbol: SYMBOL, side: 'buy', type: 'market', qty: '1200' })
    await order(account, { symbol: OTHER_SYMBOL, side: 'buy', type: 'market', qty: '800' })
    // A coin has quantities with eight decimal places.
    await order(account, { symbol: LIVE_SYMBOL, side: 'buy', type: 'market', notional: '98765.43' })
    await user.stepWorld(world.id, 2)
    await order(account, { symbol: SYMBOL, side: 'sell', type: 'market', qty: '300' })
    await order(account, { symbol: LIVE_SYMBOL, side: 'sell', type: 'market', notional: '45678.91' })
    await order(account, { symbol: SYMBOL, side: 'sell', type: 'limit', qty: '100', limit_price: '900', tif: 'gtc' })
    await user.stepWorld(world.id, 2)
    const game = await user.call('POST', '/competitions', { name: 'The great spring competition of the savings club', description: 'For everybody who wants to find out how it feels.', market: 'generated', visibility: 'private', start: '2024-03-01', end: '2024-03-28', symbols: [SYMBOL, OTHER_SYMBOL, 'SYN-MKTX'] })
    const entry = await user.call('POST', `/competitions/${game.id}/join`)
    await user.stepWorld(game.world_id, 1)
    // The prices of a competition are new every time; the starting cash always pays for a hundred.
    await order({ id: entry.account_id }, { symbol: SYMBOL, side: 'buy', type: 'market', qty: '100' })
    await user.stepWorld(game.world_id, 2)
    await order(live, { symbol: LIVE_SYMBOL, side: 'buy', type: 'market', notional: '1000' })
    await user.call('POST', '/watchlists', { name: 'Everything that could become interesting', symbols: [SYMBOL, OTHER_SYMBOL, LIVE_SYMBOL] })

    const strategy = await user.call('POST', '/strategies', { template: 'rsi_mean_reversion', name: STRATEGY })
    const backtest = await user.call('POST', '/backtests', { strategy_id: strategy.id, config: BACKTEST })
    const search = await user.call('POST', '/optimizations', { strategy_id: strategy.id, config: { backtest: BACKTEST, max_trials: 12, min_trades: 1 } })
    const windows = await user.call('POST', '/optimizations', { strategy_id: strategy.id, config: { backtest: BACKTEST, max_trials: 4, min_trades: 1, walk_forward: { train_bars: 120, test_bars: 40 } } })
    const bot = await user.call('POST', '/deployments', { name: 'Reversion bot', strategy_id: strategy.id, account_id: account.id, symbols: [SYMBOL] })
    const analysis = await user.call('POST', '/ai/analyses', { symbol: SYMBOL, world_id: world.id })
    const agent = await user.call('POST', '/agents', { name: 'Momentum agent', account_id: agents.id, instructions: 'Follow the momentum.', config: { universe: { symbols: [SYMBOL, OTHER_SYMBOL] } } })
    const started = await user.call('POST', `/agents/${agent.id}/run`)
    const trial = await user.call('POST', `/agents/${agent.id}/trials`, { market: 'generated', symbols: [SYMBOL, OTHER_SYMBOL], sessions: 4, decide_every: 2, repetitions: 2, strategy_id: strategy.id })
    const thread = await user.call('POST', '/chat/threads', { title: 'A conversation about nothing in particular' })
    for (const path of [`/backtests/${backtest.id}`, `/optimizations/${search.id}`, `/optimizations/${windows.id}`]) checkEqual((await finished(path)).status, 'done', `status of ${path}`)
    await finished(`/ai/analyses/${analysis.id}`)
    checkEqual((await finished(`/agent-trials/${trial.id}`)).status, 'done', 'status of the trial')
    const [run] = await until(async () => {
      const runs = await user.list(`/agents/${agent.id}/runs`)
      return runs.length > 0 && runs[0].status !== 'running' ? runs : null
    }, `the agent run ${JSON.stringify(started)} to finish`)
    await user.stepWorld(world.id, 1)
    await user.call('POST', '/auth/tokens', { name: 'ci', scopes: ['read'], expires_in_days: 30, current_password: PASSWORD })
    await user.call('POST', '/admin/invites', { note: INVITED, expires_in_hours: 168, max_uses: 1 })
    const member = await (await h.actor('annika')).call('POST', '/auth/register', { username: MEMBER, password: PASSWORD, display_name: 'Annika Schneider' })
    await user.call('POST', `/admin/users/${member.user.id}/reset-password`, { current_password: PASSWORD })
    Object.assign(ids, { world: world.id, account: account.id, game: game.id, strategy: strategy.id, backtest: backtest.id, search: search.id, windows: windows.id, bot: bot.id, analysis: analysis.id, agent: agent.id, run: run.id, trial: trial.id, thread: thread.id })

    await user.goto('/')
    for (const [kind, name] of [['World', WORLD], ['Account', ACCOUNT]]) {
      await page.getByRole('button', { name: new RegExp(`^${kind}: `) }).click()
      await page.getByRole('menuitemradio', { name }).or(page.getByRole('menuitem', { name })).first().click()
      await page.getByRole('button', { name: `${kind}: ${name}` }).waitFor()
    }
  })

  await h.step('dashboard, markets and trading', () =>
    checkPages(['/', '/markets', '/markets/screener', `/markets/${SYMBOL}`, `/trade?symbol=${SYMBOL}`, ...['orders', 'fills', 'ledger', 'trades'].map((tab) => `/trade?symbol=${SYMBOL}&tab=${tab}`)]),
  )
  await h.step('simulator', () => checkPages(['accounts', 'worlds', 'competitions', `competitions/${ids.game}`, 'performance', 'leaderboard'].map((name) => `/simulator/${name}`)))
  await h.step('an account', () => checkPages(['', ...['orders', 'fills', 'ledger', 'trades', 'performance'].map((tab) => `?tab=${tab}`)].map((tab) => `/simulator/accounts/${ids.account}${tab}`)))
  await h.step('strategies, backtests, optimizations and bots', () =>
    checkPages([
      '/strategies',
      `/strategies/${ids.strategy}`,
      '/backtests',
      `/backtests/new?strategy=${ids.strategy}`,
      `/backtests/${ids.backtest}`,
      '/backtests/optimizations',
      `/backtests/optimizations/new?strategy=${ids.strategy}`,
      `/backtests/optimizations/${ids.search}`,
      `/backtests/optimizations/${ids.windows}`,
      '/bots',
      `/bots/${ids.bot}`,
    ]),
  )
  await h.step('copilot, analyst and agents', () =>
    checkPages(['/ai/copilot', `/ai/copilot/${ids.thread}`, '/ai/proposals', '/ai/analyst', '/ai/analyst/scorecard', `/ai/analyst/${ids.analysis}`, '/ai/agents', '/ai/agents/new', `/ai/agents/${ids.agent}`, `/ai/agents/${ids.agent}/runs/${ids.run}`, `/ai/agents/${ids.agent}/trials/new`, '/ai/agents/trials', `/ai/agents/trials/${ids.trial}`]),
  )
  await h.step('settings, administration and notifications', () =>
    checkPages([...['profile', 'appearance', 'providers', 'security', 'tokens', 'account'].map((name) => `/settings/${name}`), ...['users', 'invites', 'settings', 'providers', 'market-data', 'jobs', 'audit'].map((name) => `/admin/${name}`), '/notifications']),
  )
  await h.step('menus that are longer than the window', async () => {
    for (let n = 1; n <= 8; n += 1) await user.call('POST', '/accounts', { name: `Savings plan ${n}`, world_id: ids.world })
    await user.goto('/')
    await page.setViewportSize(SIDEWAYS)
    for (const name of [/^World: /, /^Account: /, /^Account menu/]) {
      await page.getByRole('button', { name }).click()
      const menu = page.getByRole('menu')
      await menu.waitFor()
      await page.keyboard.press('End')
      await until(
        () =>
          menu.getByRole('menuitem').last().evaluate((item) => {
            const { x, y, width, height } = item.getBoundingClientRect()
            return item.contains(document.elementFromPoint(x + width / 2, y + height / 2))
          }),
        `the last entry of the menu ${name} to be in sight`,
      )
      await page.keyboard.press('Escape')
      await menu.waitFor({ state: 'detached' })
    }
  })
}
