// The server is stopped and started again on the same data directory: the session, worlds, accounts,
// working orders and the replay clock survive, and the working orders still fill afterwards.

import { check, checkEqual, checkLedger, money, units, until } from '../harness.mjs'

export const env = { SQ_LIVE_TICK_SECONDS: '1' }

const SYMBOL = 'SYN-ALFA'
const LIVE_SYMBOL = 'SYN-COIN'
/** Sessions per second of the playing world. */
const SPEED = 1

export async function run(h) {
  const rita = await h.actor('rita', { colorScheme: 'dark' })
  const page = rita.page
  const orders = page.getByRole('table', { name: 'Orders' })
  const orderRow = (id) => orders.getByRole('row', { name: `order ${id},` })
  const clock = page.getByRole('region', { name: 'Clock of Paused world' })
  const shownTime = async () => Date.parse(await clock.locator('time').first().getAttribute('datetime'))
  let paused = null
  let playing = null
  let replayAccount = null
  let liveAccount = null
  let replayOrder = null
  let liveOrder = null
  let before = null

  const showWorkingOrders = async () => {
    await page.getByRole('tab', { name: 'Orders' }).click()
    await page.getByRole('radiogroup', { name: 'Order status' }).getByRole('radio', { name: 'Working' }).click()
  }
  const select = async (world, account) => {
    await page.getByRole('button', { name: /^World:/ }).click()
    await page.getByRole('menuitem', { name: world }).click()
    await page.getByRole('button', { name: `World: ${world}` }).waitFor()
    await page.getByRole('button', { name: /^Account:/ }).click()
    await page.getByRole('menuitem', { name: account }).click()
    await page.getByRole('button', { name: `Account: ${account}` }).waitFor()
  }
  /** Everything a restart must not change, as the API reports it. */
  const state = async () => {
    const result = { me: (await rita.get('/auth/me')).user.id, world: await rita.get(`/worlds/${paused.id}`) }
    for (const [name, account, order] of [
      ['replay', replayAccount, replayOrder],
      ['live', liveAccount, liveOrder],
    ]) {
      const { cash, reserved, net_deposits: deposits, positions } = await rita.get(`/accounts/${account.id}`)
      result[name] = {
        cash,
        reserved,
        deposits,
        positions: positions?.map(({ symbol, qty }) => ({ symbol, qty })),
        order: await rita.get(`/accounts/${account.id}/orders/${order.id}`),
        fills: await rita.list(`/accounts/${account.id}/fills`),
        ledger: await rita.list(`/accounts/${account.id}/ledger`),
      }
    }
    return result
  }

  await h.step('worlds, accounts and working orders before the restart', async () => {
    await rita.register({ username: 'rita', displayName: 'Rita Restart' })
    paused = await rita.call('POST', '/worlds', { name: 'Paused world', start: '2023-03-01', data_mode: 'synthetic' })
    playing = await rita.call('POST', '/worlds', { name: 'Playing world', start: '2022-06-01', data_mode: 'synthetic' })
    replayAccount = await rita.call('POST', '/accounts', { name: 'Replay account', world_id: paused.id, starting_cash: '50000' })
    liveAccount = await rita.call('POST', '/accounts', { name: 'Live account', world_id: 1 })

    await rita.call('POST', `/accounts/${replayAccount.id}/orders`, { symbol: SYMBOL, side: 'buy', type: 'market', qty: '20' })
    paused = await rita.stepWorld(paused.id, 3)
    const { quotes } = await rita.get('/market/quotes', { symbols: SYMBOL, world_id: paused.id })
    replayOrder = await rita.call('POST', `/accounts/${replayAccount.id}/orders`, {
      symbol: SYMBOL,
      side: 'buy',
      type: 'limit',
      qty: '30',
      limit_price: (quotes[0].price * 0.99).toFixed(2),
      tif: 'gtc',
    })

    const live = (await rita.get('/market/quotes', { symbols: LIVE_SYMBOL })).quotes[0]
    liveOrder = await rita.call('POST', `/accounts/${liveAccount.id}/orders`, {
      symbol: LIVE_SYMBOL,
      side: 'buy',
      type: 'limit',
      qty: '0.5',
      limit_price: (live.price * 0.5).toFixed(2),
      tif: 'gtc',
    })
    for (const order of [replayOrder, liveOrder]) checkEqual(order.closed_ts, null, `closing time of the order for ${order.symbol}`)

    await rita.goto('/trade')
    await select('Paused world', 'Replay account')
    await showWorkingOrders()
    await orderRow(replayOrder.id).waitFor()
    await until(async () => (await shownTime()) === Date.parse(paused.now_ts), 'the clock of the paused world')
    await rita.shot('before')
  })

  await h.step('restart with the page left open', async () => {
    await rita.call('POST', `/worlds/${playing.id}/play`, { speed: SPEED })
    before = await state()
    checkEqual(before.replay.fills.length, 1, 'fills before the restart')
    await h.restartServer({
      whileStopped: async () => {
        // The open page notices that the server is gone and says so.
        await page.getByText('Reconnecting').waitFor()
        await rita.shot('server-away')
      },
    })
    const row = orderRow(replayOrder.id)
    await page.getByText('Reconnecting').waitFor({ state: 'hidden', timeout: 45_000 })
    await row.waitFor()
    checkEqual(await shownTime(), Date.parse(paused.now_ts), 'the shown clock after the restart')
  })

  await h.step('session, accounts, orders and the paused clock are unchanged', async () => {
    const after = await state()
    checkEqual(JSON.stringify(after), JSON.stringify(before), 'the state after the restart')
    const names = (await rita.list('/worlds')).map((world) => world.name).sort().join()
    checkEqual(names, 'Live market,Paused world,Playing world', 'worlds after the restart')
    checkEqual((await rita.list('/accounts')).length, 2, 'accounts after the restart')

    // A fresh load needs no sign-in and comes back to the same world and account.
    await page.reload()
    await page.getByRole('button', { name: 'World: Paused world' }).waitFor()
    await page.getByRole('button', { name: 'Account: Replay account' }).waitFor()
    await showWorkingOrders()
    await orderRow(replayOrder.id).getByText(`Limit ${money(replayOrder.limit_price)}`).waitFor()
    await rita.shot('after')
    await rita.checkLayout('after the restart')
  })

  await h.step('a world that was playing plays on', async () => {
    const world = await rita.get(`/worlds/${playing.id}`)
    checkEqual(world.status, 'running', 'status of the playing world')
    await until(async () => (await rita.get(`/worlds/${playing.id}`)).now_ts > world.now_ts, 'the playing world to advance')
    await rita.call('POST', `/worlds/${playing.id}/pause`)
  })

  await h.step('the working replay order fills when the price reaches it', async () => {
    const path = `/accounts/${replayAccount.id}/orders/${replayOrder.id}`
    let order = null
    for (let session = 0; session < 40 && !order?.closed_ts; session += 1) {
      const shown = await shownTime()
      await clock.getByRole('button', { name: 'Step 1 day' }).click()
      await until(async () => (await shownTime()) > shown && (await rita.get(`/worlds/${paused.id}`)).phase === 'idle', 'the world to advance by a session')
      order = await rita.get(path)
    }
    checkEqual(order.status, 'filled', 'status of the replay order')
    check(units(order.fills[0].price) <= units(order.limit_price), 'the purchase was filled above its limit')
    checkEqual(order.filled_qty, '30', 'filled quantity')
    await page.getByText('No working orders').waitFor()
    await page.getByRole('tab', { name: 'Positions' }).click()
    await page.getByRole('table', { name: 'Positions' }).getByRole('row', { name: new RegExp(SYMBOL) }).getByText('50', { exact: true }).waitFor()
    checkLedger(await rita.list(`/accounts/${replayAccount.id}/ledger`), (await rita.get(`/accounts/${replayAccount.id}`)).cash)
    await rita.shot('replay-order-filled')
  })

  await h.step('the working live order fills once its limit is above the market', async () => {
    await select('Live market', 'Live account')
    await showWorkingOrders()
    const row = orderRow(liveOrder.id)
    await row.getByRole('button', { name: /^Actions/ }).click()
    await page.getByRole('menuitem', { name: 'Replace' }).click()
    const { quotes } = await rita.get('/market/quotes', { symbols: LIVE_SYMBOL })
    const limit = (quotes[0].price * 1.1).toFixed(2)
    await page.getByRole('dialog').getByLabel('Limit price').fill(limit)
    await page.getByRole('dialog').getByRole('button', { name: 'Replace order' }).click()
    await page.getByText('No working orders').waitFor({ timeout: 30_000 })
    const order = await rita.get(`/accounts/${liveAccount.id}/orders/${liveOrder.id}`)
    checkEqual(order.status, 'filled', 'status of the live order')
    check(units(order.fills[0].price) <= units(limit), 'the purchase was filled above its limit')
    checkEqual(order.events.map((event) => event.kind).join(), 'accepted,replaced,fill', 'events of the live order')
    checkLedger(await rita.list(`/accounts/${liveAccount.id}/ledger`), (await rita.get(`/accounts/${liveAccount.id}`)).cash)
    await rita.shot('live-order-filled')
  })
}
