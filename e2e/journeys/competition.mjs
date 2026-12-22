// A private competition on a generated market: an organizer who does not play, two members and an outsider.
// From the creation dialog to standings that no later action changes.

import { check, checkEqual, money, sumUnits, units, until } from '../harness.mjs'

const NAME = 'Spring cup'
const START = '2024-01-02'
const END = '2024-02-15'
const AFTER_TEN_SESSIONS = '2024-01-17' // 15 January is a holiday
const CASH = '50000.00'
const SYMBOL = 'SYN-ALFA'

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
    await dialog.getByRole('button', { name: 'Join', exact: true }).click()
    await actor.page.getByRole('heading', { name: NAME }).waitFor()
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
    await eve.expectingStatus(404, '/competitions/join', () => dialog.getByRole('button', { name: 'Join', exact: true }).click())
    await dialog.getByText('This join code is not valid.').waitFor()
    await eve.shot('wrong-code')
  })

  await h.step('two members join with the code; one account each', async () => {
    await mia.register({ username: 'mia', displayName: 'Mia' })
    await ben.register({ username: 'ben', displayName: 'Ben' })
    await joinWithCode(mia, code)
    // Case, spaces and dashes do not matter.
    await joinWithCode(ben, ` ${code.toLowerCase().replaceAll('-', ' ')} `)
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
    await ticket.getByLabel('Quantity').fill('100')
    await ticket.getByRole('region', { name: 'Order preview' }).waitFor()
    const submitted = mia.page.waitForResponse((response) => response.request().method() === 'POST' && response.url().endsWith(`/accounts/${accounts.mia}/orders`))
    await ticket.getByRole('button', { name: `Buy ${SYMBOL}` }).click()
    checkEqual((await submitted).status(), 201, 'status of the order')
    await ben.call('POST', `/accounts/${accounts.ben}/orders`, { symbol: 'SYN-BYTE', side: 'buy', type: 'market', qty: '50' })
    const other = await ben.api('POST', `/accounts/${accounts.ben}/orders`, { symbol: 'SYN-MKTX', side: 'buy', type: 'market', qty: '1' })
    checkEqual(other.body.error?.code, 'competition_symbol_not_allowed', 'reason for refusing a symbol that is not listed')
    const { token } = await ben.call('POST', '/auth/tokens', { name: 'script', scopes: ['read', 'trade'] })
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
    checkEqual(standings.entries.length, 2, 'ranked members')
    for (const entry of standings.entries) {
      checkEqual(units(entry.equity), units(details[entry.name].equity), `equity of ${entry.name}`)
      check(Math.abs(entry.return_pct - (Number(entry.equity) / Number(CASH) - 1)) < 1e-9, `return of ${entry.name}`)
      check(units(entry.equity) !== units(CASH), `${entry.name} has not traded`)
    }
    check(units(standings.entries[0].equity) >= units(standings.entries[1].equity), 'the ranking is by return')
    check(!/position|order|symbol|user/i.test(JSON.stringify(standings)), 'the standings show more than names and results')
    await mia.goto(pagePath())
    const row = standingsOf(mia).getByRole('row', { name: /Mia/ })
    await row.getByText(money(details.Mia.equity)).waitFor()
    await row.getByText('You').waitFor()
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
    await mia.page.getByText('Final standings').waitFor()
    await mia.shot('final-standings')
    const order = await ben.get(`/accounts/${accounts.ben}/orders/${waiting.id}`)
    checkEqual(order.status, 'canceled', 'state of the order that was still working')
    checkEqual((await ben.list('/notifications')).filter((item) => item.kind === 'competition_finished').length, 1, 'notices of the end')
    const refused = await ben.api('POST', `/accounts/${accounts.ben}/orders`, { symbol: SYMBOL, side: 'buy', type: 'market', qty: '1' })
    check(refused.status >= 400, `an order after the end answered ${refused.status}`)
    checkEqual(refused.body.error.code, 'competition_ended', 'reason for refusing an order after the end')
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
