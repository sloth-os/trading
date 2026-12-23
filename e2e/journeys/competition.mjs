// A private competition on a generated market: an organizer who does not play, two members and an outsider.
// From the creation dialog to standings that no later action changes.

import { check, checkEqual, money, PASSWORD, sumUnits, units, until } from '../harness.mjs'

const NAME = 'Spring cup'
const START = '2024-01-02'
const END = '2024-02-15'
const AFTER_TEN_SESSIONS = '2024-01-17' // 15 January is a holiday
const CASH = '50000.00'
const SYMBOL = 'SYN-ALFA'
const MAX_POSITION = 0.4

export async function run(h) {
  const admin = await h.actor('admin')
  const olga = await h.actor('olga')
  const mia = await h.actor('mia')
  const ben = await h.actor('ben')
  const eve = await h.actor('eve')
  let code = null
  let game = null
  const accounts = {}
  const competitionPath = (path = '') => `/competitions/${game.id}${path}`
  const pagePath = () => `/simulator/competitions/${game.id}`
  const clockOf = (actor) => actor.page.getByRole('region', { name: `Clock of ${NAME}` })
  const standingsOf = (actor) => actor.page.getByRole('table', { name: 'Standings' })
  const ticketOf = (actor) => actor.page.getByRole('form', { name: 'Order ticket' })
  const refresh = async () => (game = await olga.get(competitionPath()))

  const openJoinDialog = async (actor) => {
    await actor.goto('/simulator/competitions')
    await actor.page.getByRole('button', { name: 'Join with a code' }).click()
    return actor.page.getByRole('dialog')
  }
  const joinWithCode = async (actor, text) => {
    const dialog = await openJoinDialog(actor)
    await dialog.getByLabel('Join code').fill(text)
    await dialog.getByRole('button', { name: 'Show the rules' }).click()
    // The rules can be read before joining; until then nothing has been joined.
    await dialog.getByText('At most 40% of the equity in one instrument').waitFor()
    await dialog.getByText('Trades needed for a rank').waitFor()
    checkEqual((await actor.api('GET', competitionPath())).status, 404, 'status of the competition before joining')
    if (actor === mia) await actor.shot('rules-before-joining')
    await dialog.getByRole('button', { name: 'Join', exact: true }).click()
    await actor.page.waitForURL(`**${pagePath()}`)
    await actor.page.getByRole('heading', { name: NAME, exact: true }).waitFor()
    accounts[actor.name] = (await actor.get(competitionPath())).account_id
  }

  await h.step('the organizer creates a private competition and sees its code once', async () => {
    // The first user is the administrator, who may do more than an organizer.
    await admin.register({ username: 'admin' })
    await olga.register({ username: 'olga', displayName: 'Olga Organizer' })
    await olga.goto('/simulator/competitions')
    const page = olga.page
    await page.getByRole('button', { name: 'New competition' }).click()
    const dialog = page.getByRole('dialog')
    await dialog.getByLabel('Name').fill(NAME)
    await dialog.getByLabel('First day').fill(START)
    await dialog.getByLabel('Last day').fill(END)
    await dialog.getByLabel('Starting cash').fill('50000')
    await dialog.getByLabel('Allowed symbols').fill('SYN-ALFA, SYN-BYTE')
    await dialog.getByLabel('Strategy bots may trade').click()
    checkEqual(await dialog.getByRole('radio', { name: 'Difference to the benchmark' }).count(), 0, 'ranking by the difference without joining later')
    await dialog.getByLabel('Largest position').fill('4')
    await dialog.getByText('Between 5 and 100 percent.').waitFor()
    await dialog.getByLabel('Largest position').fill('40')
    await dialog.getByLabel('Trades needed for a rank').fill('2')
    await olga.shot('creation-dialog')
    await dialog.getByRole('button', { name: 'Create competition' }).click()
    code = (await page.getByTestId('join-code').innerText()).trim()
    check(code.replace(/[^A-Za-z0-9]/g, '').length >= 13, `the join code ${code.length} characters long is too short`)
    await page.getByRole('button', { name: 'Done' }).click()
    await page.getByRole('heading', { name: NAME }).waitFor()
    ;[game] = await olga.list('/competitions')
    checkEqual(game.state, 'scheduled', 'state of the new competition')
    checkEqual(game.members, 0, 'members of the new competition')
    checkEqual(units(game.rules.starting_cash), units(CASH), 'starting cash')
    checkEqual(game.rules.max_position_pct, MAX_POSITION, 'largest position')
    checkEqual(game.rules.min_trades, 2, 'trades needed for a rank')
    check(!JSON.stringify(await olga.get(competitionPath())).includes(code), 'the join code is readable again')
  })

  await h.step('an outsider sees nothing, and a wrong code says nothing', async () => {
    await eve.register({ username: 'eve', displayName: 'Eve Outside' })
    await eve.goto('/simulator/competitions')
    await eve.page.getByText('No competition yet').waitFor()
    for (const path of [competitionPath(), competitionPath('/standings'), `/worlds/${game.world_id}`, `/market/bars?symbol=${SYMBOL}&world_id=${game.world_id}`]) checkEqual((await eve.api('GET', path)).status, 404, `status of ${path} for an outsider`)
    checkEqual((await eve.api('POST', competitionPath('/join'))).status, 404, 'status of joining without the code')
    checkEqual((await eve.api('POST', `/worlds/${game.world_id}/step`, { steps: 1 })).status, 404, 'status of moving the clock as an outsider')
    const dialog = await openJoinDialog(eve)
    await dialog.getByLabel('Join code').fill('AAAA-BBBB-CCCC-DDDD')
    await eve.expectingStatus(404, '/competitions/find', () => dialog.getByRole('button', { name: 'Show the rules' }).click())
    await dialog.getByText('This join code is not valid.').waitFor()
    await eve.shot('wrong-code')
  })

  await h.step('two members join with the code; one account each', async () => {
    await mia.register({ username: 'mia', displayName: 'Mia' })
    await ben.register({ username: 'ben', displayName: 'Ben' })
    await joinWithCode(mia, code)
    // Another window of Ben, open at his accounts, and the page of the organizer follow without a reload.
    const window = await ben.page.context().newPage()
    const listening = window.waitForResponse('**/api/v1/stream')
    await window.goto('/simulator/accounts')
    await window.getByText('No paper account yet').waitFor()
    await listening
    // Case, spaces and dashes do not matter.
    await joinWithCode(ben, ` ${code.toLowerCase().replaceAll('-', ' ')} `)
    const row = window.getByRole('row').filter({ has: window.getByRole('link', { name: NAME }) })
    await row.getByRole('cell', { name: NAME, exact: true }).first().waitFor()
    checkEqual(await window.getByText(/Replay world \d/).count(), 0, 'worlds without their name')
    await window.close()
    await olga.page.getByText(/^2 of \d+$/).waitFor()
    const again = await mia.api('POST', '/competitions/join', { code })
    checkEqual(again.status, 409, 'status of joining twice')
    checkEqual(again.body.error.code, 'already_member', 'reason for refusing the second account')
    checkEqual((await refresh()).members, 2, 'members')
    checkEqual((await eve.api('GET', `/accounts/${accounts.mia}`)).status, 404, "a member's account for an outsider")
    checkEqual((await ben.api('GET', `/accounts/${accounts.mia}`)).status, 404, "a member's account for another member")
  })

  await h.step('before the start the order ticket explains why it refuses', async () => {
    await mia.page.getByRole('button', { name: 'Trade' }).click()
    await mia.page.waitForURL('**/trade**')
    await mia.page.getByRole('button', { name: `Account: ${NAME} (competition)` }).waitFor()
    const ticket = ticketOf(mia)
    await ticket.getByRole('combobox', { name: /symbol/i }).fill(SYMBOL)
    await mia.page.keyboard.press('Enter')
    await ticket.getByLabel('Quantity').fill('100')
    await ticket.getByText('The competition has not started yet. Orders are accepted from its start.').waitFor()
    await mia.shot('order-before-the-start')
    const refused = await mia.api('POST', `/accounts/${accounts.mia}/orders`, { symbol: SYMBOL, side: 'buy', type: 'market', qty: '100' })
    checkEqual(refused.body.error?.code, 'competition_not_started', 'reason for refusing an order before the start')
  })

  await h.step('only the organizer moves the clock; the first step starts the competition for everybody', async () => {
    await mia.goto(pagePath())
    await clockOf(mia).getByText('The organizer of the competition moves this clock.').waitFor()
    checkEqual(await mia.page.getByRole('button', { name: 'Step 1 day' }).count(), 0, 'clock buttons of a member')
    for (const [path, body] of [['step', { steps: 1 }], ['play', {}], ['pause', undefined], ['run-to', { date: END }]]) checkEqual((await mia.api('POST', `/worlds/${game.world_id}/${path}`, body)).status, 403, `status of ${path} for a member`)
    await olga.goto(pagePath())
    await clockOf(olga).getByRole('button', { name: 'Step 1 day' }).click()
    await until(async () => (await refresh()).state === 'running' && game.last_session === START, 'the competition to start')
    // Nobody reloads: the page of the member follows the organizer's clock.
    await mia.page.getByText('Running', { exact: true }).first().waitFor()
    await until(async () => Date.parse(await clockOf(mia).locator('time').first().getAttribute('datetime')) === Date.parse(game.now_ts), "the member's page to show the new time")
    checkEqual((await mia.list('/notifications')).filter((item) => item.kind === 'competition_started').length, 1, 'start notices')
  })

  await h.step('its market is its own: a private world with the same dates has other prices', async () => {
    const world = await mia.call('POST', '/worlds', { name: 'Rehearsal', data_mode: 'synthetic', start: START, end: END, speed: 1 })
    const closes = async (worldId) => (await mia.get('/market/bars', { symbol: SYMBOL, world_id: worldId, limit: 5 })).bars.map((bar) => bar.c)
    const [own, theirs] = [await closes(world.id), await closes(game.world_id)]
    check(own.length > 0 && theirs.length > 0, 'both worlds have prices')
    check(own.at(-1) !== theirs.at(-1), 'a world of a member shows the prices of the competition')
    for (const [what, body] of [['the competition', await olga.get(competitionPath())], ['its world', await olga.get(`/worlds/${game.world_id}`)]]) check(!/seed/i.test(JSON.stringify(body)), `${what} mentions its seed`)
  })

  await h.step('members trade in their own accounts under the rules of the competition', async () => {
    await mia.page.getByRole('button', { name: 'Trade' }).click()
    await mia.page.waitForURL('**/trade**')
    const ticket = ticketOf(mia)
    await ticket.getByRole('combobox', { name: /symbol/i }).fill(SYMBOL)
    await mia.page.keyboard.press('Enter')
    await ticket.getByText(/^Rules of the competition: at most 40% of the equity in one instrument\.$/).waitFor()
    const { position_limit: limit } = await mia.call('POST', `/accounts/${accounts.mia}/orders/preview`, { symbol: SYMBOL, side: 'buy', type: 'market', qty: '1' })
    checkEqual(units(limit.max_value), units('20000.00'), 'largest value of a position')
    const most = Math.floor(Number(limit.max_qty))
    check(most > 0, `the largest quantity is ${limit.max_qty}`)
    await ticket.getByLabel('Quantity').fill(String(most + 1))
    await ticket.getByRole('alert').getByText(/^The largest quantity you can order now is /).waitFor()
    await mia.shot('order-too-large')
    const tooLarge = await mia.api('POST', `/accounts/${accounts.mia}/orders`, { symbol: SYMBOL, side: 'buy', type: 'market', qty: String(most + 1) })
    checkEqual(tooLarge.body.error?.code, 'competition_position_too_large', 'reason for refusing a position that is too large')
    // Two orders at the same moment, each of which would fit alone: one of them is refused.
    const half = String(Math.ceil(most * 0.6))
    const race = await Promise.all([1, 2].map(() => ben.api('POST', `/accounts/${accounts.ben}/orders`, { symbol: SYMBOL, side: 'buy', type: 'market', qty: half })))
    checkEqual(race.map((answer) => answer.status).sort().join(), '201,422', 'status of two orders that do not fit together')
    await ticket.getByLabel('Quantity').fill(String(most))
    await ticket.getByRole('region', { name: 'Order preview' }).getByText('Largest quantity allowed').waitFor()
    const submitted = mia.page.waitForResponse((response) => response.request().method() === 'POST' && response.url().endsWith(`/accounts/${accounts.mia}/orders`))
    await ticket.getByRole('button', { name: `Buy ${SYMBOL}` }).click()
    checkEqual((await submitted).status(), 201, 'status of the order')
    await ben.call('POST', `/accounts/${accounts.ben}/orders`, { symbol: 'SYN-BYTE', side: 'buy', type: 'market', qty: '5' })
    const other = await ben.api('POST', `/accounts/${accounts.ben}/orders`, { symbol: 'SYN-MKTX', side: 'buy', type: 'market', qty: '1' })
    checkEqual(other.body.error?.code, 'competition_symbol_not_allowed', 'reason for refusing a symbol that is not listed')
    const { token } = await ben.call('POST', '/auth/tokens', { current_password: PASSWORD, name: 'script', scopes: ['read', 'trade'] })
    const script = await ben.api('POST', `/accounts/${accounts.ben}/orders`, { symbol: SYMBOL, side: 'buy', type: 'market', qty: '1' }, { token })
    checkEqual(script.body.error?.code, 'competition_automation_not_allowed', 'reason for refusing an order of a script')
    checkEqual((await ben.api('POST', `/accounts/${accounts.ben}/cash`, { action: 'deposit', amount: '1000', memo: '' })).status, 403, 'status of adding cash')
  })

  await h.step("the standings equal the accounts' equity", async () => {
    await clockOf(olga).getByLabel('Number of days to step').fill('10')
    await clockOf(olga).getByRole('button', { name: 'Step 10 days' }).click()
    // Exactly the tenth session: the world is idle for a moment between two sessions of the step as well.
    await until(async () => (await refresh()).last_session === AFTER_TEN_SESSIONS && (await olga.get(`/worlds/${game.world_id}`)).phase === 'idle', 'the clock to move by ten sessions')
    const details = { Mia: await mia.get(`/accounts/${accounts.mia}`), Ben: await ben.get(`/accounts/${accounts.ben}`) }
    const standings = await until(async () => {
      const found = await mia.get(competitionPath('/standings'))
      return found.as_of_ts === game.now_ts ? found : null
    }, 'standings as of the clock')
    // Mia has one filled order of the two that are needed, whatever her return is.
    checkEqual(standings.entries.map((entry) => `${entry.rank} ${entry.name} ${entry.unranked} ${entry.trades_missing}`).join(), '1 Ben null 0,null Mia too_few_trades 1', 'ranking')
    const [first, second] = standings.entries
    check(first.excess_return !== null && first.excess_return !== first.return_pct, 'the difference to the benchmark')
    check(Math.abs(first.return_pct - first.excess_return - (second.return_pct - second.excess_return)) < 1e-9, 'members with the same start are compared with the same benchmark')
    for (const entry of standings.entries) {
      checkEqual(units(entry.equity), units(details[entry.name].equity), `equity of ${entry.name}`)
      check(Math.abs(entry.return_pct - (Number(entry.equity) / Number(CASH) - 1)) < 1e-9, `return of ${entry.name}`)
      check(units(entry.equity) !== units(CASH), `${entry.name} has not traded`)
    }
    check(!/position|order|symbol|user/i.test(JSON.stringify(standings)), 'the standings show more than names and results')
    await mia.goto(pagePath())
    const row = standingsOf(mia).getByRole('row', { name: /Mia/ })
    await row.getByText(money(details.Mia.equity)).waitFor()
    await row.getByText('You').waitFor()
    await row.getByText('1 more trade needed for a rank').waitFor()
    await mia.shot('standings')
    await mia.checkLayout('the competition page')
  })

  await h.step('at the end the orders are canceled and the standings are final', async () => {
    // Far below the market: it is still working when the competition ends.
    const waiting = await ben.call('POST', `/accounts/${accounts.ben}/orders`, { symbol: SYMBOL, side: 'buy', type: 'limit', limit_price: '1.00', qty: '10', tif: 'gtc' })
    await clockOf(olga).getByLabel('Run to date').fill(END)
    await clockOf(olga).getByRole('button', { name: 'Run to date' }).click()
    await until(async () => (await refresh()).state === 'finished', 'the final standings', { timeoutMs: 60_000 })
    checkEqual(game.last_session, END, 'last session')
    await olga.page.getByText('The standings below are final.').waitFor()
    await mia.page.getByRole('heading', { name: 'Final standings' }).waitFor()
    await mia.page.getByText('Orders are no longer accepted.').waitFor({ state: 'detached' }) // what the page says until then
    await mia.shot('final-standings')
    const order = await ben.get(`/accounts/${accounts.ben}/orders/${waiting.id}`)
    checkEqual(order.status, 'canceled', 'state of the order that was still working')
    checkEqual((await ben.list('/notifications')).filter((item) => item.kind === 'competition_finished').length, 1, 'notices of the end')
    const refused = await ben.api('POST', `/accounts/${accounts.ben}/orders`, { symbol: SYMBOL, side: 'buy', type: 'market', qty: '1' })
    check(refused.status >= 400, `an order after the end answered ${refused.status}`)
    checkEqual(refused.body.error.code, 'competition_ended', 'reason for refusing an order after the end')
  })

  await h.step('a member reads the closed account: from the notice to the competition, and on to the own orders', async () => {
    const { page } = ben
    checkEqual(await clockOf(mia).getByText('The organizer of the competition moves this clock.').count(), 0, 'words about moving a clock that has stopped')
    await page.getByRole('button', { name: /^Notifications/ }).click()
    await page.getByRole('link', { name: `Competition ended: ${NAME}` }).click()
    await page.getByRole('link', { name: 'Your orders and performance' }).click()
    await page.getByText('This account is closed.', { exact: false }).waitFor()
    checkEqual(new URL(page.url()).pathname, `/simulator/accounts/${accounts.ben}`, 'address of the account')
    checkEqual(await page.locator('main').getByRole('button', { name: /^(Trade|Close|Cancel)/ }).count(), 0, 'actions on a closed account')
    await page.getByRole('tab', { name: 'Orders' }).click()
    await page.getByRole('table', { name: 'Orders' }).getByText('Canceled').first().waitFor()
    await page.getByRole('tab', { name: 'Performance' }).click()
    await page.getByText('Growth of 100').waitFor()
    await ben.shot('closed-account')
    await ben.checkLayout('the page of a closed account')
    await ben.goto('/simulator/accounts')
    await page.getByRole('checkbox', { name: 'Show closed' }).click()
    await page.getByRole('link', { name: NAME, exact: true }).waitFor()
  })

  await h.step('open pages follow when a member leaves a running competition and when it is deleted', async () => {
    const cup = await olga.call('POST', '/competitions', { name: 'Short cup', market: 'generated', visibility: 'private', start: START, end: END })
    for (const actor of [mia, ben]) await actor.call('POST', '/competitions/join', { code: cup.join_code })
    await olga.stepWorld(cup.world_id, 2)
    for (const actor of [mia, ben]) await actor.goto(`/simulator/competitions/${cup.id}`)
    const rows = standingsOf(mia).locator('tbody tr')
    await until(async () => (await rows.count()) === 2, 'two members in the standings')
    await ben.page.getByRole('button', { name: 'Manage' }).click()
    await ben.page.getByRole('menuitem', { name: 'Leave the competition' }).click()
    await ben.page.getByRole('button', { name: 'Leave', exact: true }).click()
    await ben.page.getByText('Your account is closed. You can still follow the competition').waitFor()
    await rows.nth(1).getByText('Withdrawn', { exact: true }).waitFor() // on the page of Mia, whose clock stands still
    // Whatever the pages were showing of it is gone.
    await h.expectingStatus(404, '/api/v1/', async () => {
      await admin.call('DELETE', `/competitions/${cup.id}`)
      for (const actor of [mia, ben]) await actor.page.getByText('This competition does not exist').waitFor()
      for (const actor of [mia, ben]) await actor.goto('/')
    })
  })

  await h.step('the final standings survive a restart and never change', async () => {
    const before = JSON.stringify(await mia.get(competitionPath('/standings')))
    const details = { Mia: await mia.get(`/accounts/${accounts.mia}`), Ben: await ben.get(`/accounts/${accounts.ben}`) }
    const final = JSON.parse(before)
    checkEqual(final.final, true, 'final')
    for (const entry of final.entries) {
      checkEqual(units(entry.equity), units(details[entry.name].equity), `final equity of ${entry.name}`)
      const detail = details[entry.name]
      checkEqual(sumUnits(detail.positions.map((position) => position.market_value)) + units(detail.cash), units(entry.equity), `cash plus positions of ${entry.name}`)
    }
    check((await olga.api('POST', `/worlds/${game.world_id}/step`, { steps: 1 })).status >= 400, 'the clock moves after the end')
    checkEqual((await mia.api('POST', competitionPath('/leave'))).status, 409, 'status of leaving after the end')
    checkEqual((await olga.api('DELETE', competitionPath())).status, 409, 'status of deleting the game of others')
    await h.restartServer()
    checkEqual(JSON.stringify(await mia.get(competitionPath('/standings'))), before, 'final standings after a restart')
    await eve.goto('/simulator/competitions')
    await eve.page.getByText('No competition yet').waitFor()
  })
}
