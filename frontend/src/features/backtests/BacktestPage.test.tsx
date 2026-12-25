import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import { BacktestPage } from './BacktestPage'

afterEach(() => vi.unstubAllGlobals())

const report = { id: 7, name: 'Trend 2024', strategy_id: 3, strategy_version: 1, job_id: null, status: 'failed', progress: 1, config: { start: '2024-01-02', end: '2024-12-31' }, spec: {}, metrics: {}, error: 'No data.', tries: null, created_at: '2026-03-02T10:00:00Z', finished_at: '2026-03-02T10:00:01Z' }

it.each([
  { item: 'Optimize parameters', address: '/backtests/optimizations/new?strategy=3&version=1&from=7' },
  { item: 'Deploy as a bot', address: '/bots?deploy=3&version=1' },
])('goes on with the version of the report: $item', async ({ item, address }) => {
  mockApi((call) => (call.path === '/backtests/7' ? { body: report } : undefined))
  const { router } = renderRoutes(
    [
      { path: '/backtests/:backtestId', element: <BacktestPage /> },
      { path: '*', element: <p>Next page</p> },
    ],
    { path: '/backtests/7' },
  )
  const user = userEvent.setup()
  expect(await screen.findByRole('link', { name: 'Strategy version 1' })).toHaveAttribute('href', '/strategies/3?version=1')
  await user.click(screen.getByRole('button', { name: 'More actions' }))
  await user.click(await screen.findByRole('menuitem', { name: item }))
  await screen.findByText('Next page')
  expect(router.state.location.pathname + router.state.location.search).toBe(address)
})

it.each([
  { trades: [], asked: true },
  { trades: [{ symbol: 'AAA', side: 'long', entry_t: 1704153600, exit_t: null, entry_price: 100, exit_price: null, qty: 1, pnl: 0, return: 0, bars_held: 1, exit_reason: '', open: true }], asked: false },
])('looks into the order log only for a test without trades: $trades.length', async ({ trades, asked }) => {
  const refused = { id: 1, symbol: 'AAA', side: 'sell', status: 'rejected', reason: 'insufficient_position' }
  const parts: string[] = []
  mockApi((call) => {
    if (call.path === '/backtests/7') return { body: { ...report, status: 'done', error: '' } }
    if (call.path !== '/backtests/7/artifacts') return undefined
    const asks = call.query.get('parts') ?? ''
    parts.push(asks)
    if (asks === 'orders') return { body: { orders: [refused] } }
    return { body: asks === 'trades,series' ? { trades, series: {} } : { equity: null, monthly_returns: [], per_symbol: [], warnings: [] } }
  })
  renderRoutes([{ path: '/backtests/:backtestId', element: <BacktestPage /> }], { path: '/backtests/7' })
  const table = await screen.findByRole('table', { name: 'Trades' })
  if (asked) expect(await screen.findByText(/^The rules sent one order, and it was not filled\. Short selling was not allowed in this test/)).toBeVisible()
  else expect(await within(table).findByText('AAA')).toBeVisible()
  expect(parts.includes('orders')).toBe(asked)
})

it.each([
  { test: 'generated prices', server: 'synthetic', loads: true },
  { test: 'generated prices', server: 'live', loads: false },
])('charts a test on $test with the bars of a server only when these are the same prices: $server', async ({ server, loads }) => {
  const series = { AAA: { t: [1704153600, 1704240000], close: [100, 109] } }
  const calls = mockApi((call) => {
    if (call.path === '/meta') return { body: { data_mode: server, sources_answering: true, features: {}, disclaimers: [] } }
    if (call.path === '/market/bars') return { body: { symbol: 'AAA', timeframe: '1d', bars: [{ t: 1704153600, o: 99, h: 103, l: 98, c: 100, v: 10 }, { t: 1704240000, o: 100, h: 111, l: 99, c: 109, v: 10 }] } }
    if (call.path === '/backtests/7') return { body: { ...report, status: 'done', error: '', config: { ...report.config, data_mode: 'synthetic' } } }
    if (call.path !== '/backtests/7/artifacts') return undefined
    return { body: call.query.get('parts') === 'trades,series' ? { trades: [], series } : { equity: null, monthly_returns: [], per_symbol: [], warnings: [], orders: [] } }
  })
  renderRoutes([{ path: '/backtests/:backtestId', element: <BacktestPage /> }], { path: '/backtests/7' })
  const chart = await screen.findByRole('figure', { name: /AAA with trades/ })
  await waitFor(() => expect(calls.some((call) => call.path === '/meta')).toBe(true))
  const legend = await within(chart).findByRole('list', { name: 'Legend' })
  await waitFor(() => expect(legend).toHaveTextContent(loads ? 'Price (rising / falling)' : 'Closing price'))
  expect(calls.some((call) => call.path === '/market/bars')).toBe(loads)
})
