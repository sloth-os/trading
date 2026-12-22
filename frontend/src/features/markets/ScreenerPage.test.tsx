import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { SelectionProvider } from '@/app/selection'
import { makeUser, renderRoutes } from '@/test/render'

import { apiError, makeWorld, mockApi, type MockCall, type MockReply } from '../trade/testing'
import { EMPTY_SCREEN, EXAMPLES, formatValue, fromSearchParams, parseSymbols, screenProblem, toRequest, toSearchParams, type Screen, type ScreenResult, type ScreenRow } from './screen'
import { ScreenerPage } from './ScreenerPage'

afterEach(() => vi.unstubAllGlobals())

function makeRow(overrides: Partial<ScreenRow> = {}): ScreenRow {
  return { symbol: 'SPY', name: 'S&P 500 fund', asset_class: 'etf', bar_date: '2024-01-03', close: 468.79, change: -3.86, change_pct: -0.0082, rank: 12.5, values: [], source: 'synthetic', ...overrides }
}

function makeResult(overrides: Partial<ScreenResult> = {}): ScreenResult {
  return {
    world_id: 2,
    as_of_ts: '2024-01-03T21:00:00Z',
    last_session: '2024-01-03',
    universe: 'Broad market funds',
    requested: 3,
    evaluated: 2,
    passed: 2,
    loading: 0,
    sources: ['synthetic'],
    expressions: [{ role: 'rank', label: 'rank', expr: 'roc(close, 126)', ok: true, type: 'series', warmup: 126, error: null }],
    rows: [makeRow(), makeRow({ symbol: 'QQQ', name: 'Nasdaq 100 fund', close: 396.28, rank: 8.25 })],
    skipped: [{ symbol: 'NEWX', reason: 'insufficient_history', message: 'Only 40 bars; 127 are needed.' }],
    ...overrides,
  }
}

const WATCHLIST = { id: 5, name: 'Mine', position: 0, created_at: '2024-01-01T00:00:00Z', items: [{ symbol: 'SPY', name: 'S&P 500 fund', asset_class: 'etf', position: 0, added_at: '2024-01-01T00:00:00Z' }] }

function renderScreener(path: string, handler: (call: MockCall) => MockReply) {
  const calls = mockApi((call) => {
    const reply = handler(call)
    if (reply) return reply
    if (call.path === '/worlds') return { body: { items: [makeWorld()], next_cursor: null } }
    if (call.path === '/accounts') return { body: { items: [], next_cursor: null } }
    if (call.path === '/watchlists' && call.method === 'GET') return { body: { items: [WATCHLIST], next_cursor: null } }
    if (call.path === '/quant/reference') return { body: { language: { functions: [{ name: 'roc', group: 'Momentum', signature: 'roc(x, n)', description: 'Rate of change.', returns: 'series', warmup: 'n' }], fields: [{ name: 'close', description: 'Closing price.' }], groups: ['Momentum'], syntax: [] } } }
    return undefined
  })
  const view = renderRoutes(
    [
      {
        path: '/markets/screener',
        element: (
          <SelectionProvider enabled>
            <ScreenerPage />
          </SelectionProvider>
        ),
      },
    ],
    { path: `/markets/screener${path}`, session: { status: 'authenticated', user: makeUser() } },
  )
  return { ...view, calls, screens: () => calls.filter((call) => call.path === '/market/screen') }
}

describe('screen address and request', () => {
  const full: Screen = { universe: 'symbols', symbols: 'aapl  msft,aapl', filter: 'rsi(close, 14) < 30', rank: 'volume / sma(volume, 20)', direction: 'asc', columns: [{ label: 'A: b', expr: 'close[1]' }, { label: '', expr: 'volume' }], limit: 100 }

  it('survives the way through the address', () => {
    expect(fromSearchParams(new URLSearchParams(toSearchParams(full).toString()))).toEqual({ ...full, symbols: 'AAPL, MSFT' })
  })

  it('ignores addresses that describe no screen and values that are not offered', () => {
    expect(fromSearchParams(new URLSearchParams(''))).toBeNull()
    expect(fromSearchParams(new URLSearchParams('universe=symbols&rank=close'))).toBeNull()
    expect(fromSearchParams(new URLSearchParams('universe=toString&rank=close&limit=7&order=up'))).toEqual({ ...EMPTY_SCREEN, rank: 'close' })
  })

  it('builds the request', () => {
    expect(toRequest(full, 2)).toEqual({
      world_id: 2,
      universe: { kind: 'symbols', symbols: ['AAPL', 'MSFT'] },
      filter: 'rsi(close, 14) < 30',
      rank: 'volume / sma(volume, 20)',
      direction: 'asc',
      columns: [
        { label: 'A: b', expr: 'close[1]' },
        { label: 'volume', expr: 'volume' },
      ],
      limit: 100,
    })
    expect(toRequest({ ...full, universe: 'watchlist:5' }, 2).universe).toEqual({ kind: 'watchlist', watchlist_id: 5 })
  })

  it('checks what the server would refuse', () => {
    expect(parseSymbols(' spy;qqq\nSPY ')).toEqual(['SPY', 'QQQ'])
    expect(screenProblem(EMPTY_SCREEN)?.field).toBe('filter')
    expect(screenProblem({ ...EMPTY_SCREEN, rank: 'close', universe: 'symbols', symbols: Array.from({ length: 201 }, (_, i) => `S${i}`).join(' ') })?.field).toBe('symbols')
    for (const example of EXAMPLES) expect(screenProblem({ ...EMPTY_SCREEN, ...example.screen })).toBeNull()
  })

  it('formats values by their size', () => {
    expect([1234567.8, 71.456, 1.99, 0.0012345, 0, null].map(formatValue)).toEqual(['1,234,568', '71.46', '1.990', '0.001235', '0', '—'])
  })
})

describe('screener page', () => {
  it('runs an example, keeps it in the address and shows sortable rows and what was left out', async () => {
    const { router, screens } = renderScreener('', (call) => (call.path === '/market/screen' ? { body: makeResult() } : undefined))
    const example = screen.getByRole('button', { name: /^Momentum rank/ })
    await waitFor(() => expect(example).toBeEnabled())
    expect(screens()).toHaveLength(0)
    await userEvent.click(example)

    const table = await screen.findByRole('table', { name: 'Screen result' })
    expect(within(table).getByRole('link', { name: 'SPY' })).toHaveAttribute('href', '/markets/SPY')
    expect(router.state.location.search).toContain('rank=roc%28close%2C+126%29')
    expect(screens()[0]?.body).toMatchObject({ world_id: 2, universe: { kind: 'preset', preset: 'broad_market' }, filter: null, rank: 'roc(close, 126)' })

    const symbols = () => within(table).getAllByRole('link').map((link) => link.textContent)
    expect(symbols()).toEqual(['SPY', 'QQQ'])
    await userEvent.click(within(table).getByRole('button', { name: /^Rank/ }))
    expect(symbols()).toEqual(['QQQ', 'SPY'])

    expect(screen.getByText('1 symbol left out')).toBeInTheDocument()
    expect(screen.getByText('Only 40 bars; 127 are needed.')).toBeInTheDocument()
  })

  it('shows where an expression is wrong until it is changed', async () => {
    renderScreener('?filter=foo(close)', (call) =>
      call.path === '/market/screen'
        ? { body: makeResult({ rows: [], skipped: [], evaluated: 0, passed: 0, expressions: [{ role: 'filter', label: 'filter', expr: 'foo(close)', ok: false, type: null, warmup: null, error: { message: "unknown function 'foo'", position: 0 } }] }) }
        : undefined,
    )
    expect(await screen.findByText("unknown function 'foo' (at character 1)")).toBeInTheDocument()
    expect(screen.getByText('The screen did not run')).toBeInTheDocument()
    expect(screen.queryByRole('table', { name: 'Screen result' })).not.toBeInTheDocument()
    await userEvent.type(screen.getByRole('textbox', { name: /^Filter/ }), ' ')
    await userEvent.type(screen.getByRole('textbox', { name: /^Filter/ }), '> 1')
    expect(screen.queryByText("unknown function 'foo' (at character 1)")).not.toBeInTheDocument()
  })

  it('completes function names from the catalogue', async () => {
    renderScreener('', () => undefined)
    const rank = screen.getByRole('textbox', { name: /^Rank by/ })
    await waitFor(async () => {
      await userEvent.clear(rank)
      await userEvent.type(rank, 'ro')
      expect(screen.getByRole('option', { name: /roc\(x, n\)/ })).toBeInTheDocument()
    })
    await userEvent.keyboard('{Enter}')
    expect(rank).toHaveValue('roc(')
  })

  it('adds the result to an existing watchlist and leaves what the list holds to the server', async () => {
    const { calls } = renderScreener('?rank=roc(close,+126)', (call) => {
      if (call.path === '/market/screen') return { body: makeResult() }
      if (call.method === 'POST' && call.path === '/watchlists/5/items') return { body: WATCHLIST }
      return undefined
    })
    await userEvent.click(await screen.findByRole('button', { name: 'Add all to a watchlist' }))
    const dialog = await screen.findByRole('dialog')
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Add to watchlist' })).toBeEnabled())
    await userEvent.click(within(dialog).getByRole('button', { name: 'Add to watchlist' }))
    await waitFor(() => expect(calls.find((call) => call.path === '/watchlists/5/items')?.body).toEqual({ symbols: makeResult().rows.map((row) => row.symbol) }))
    // Sending the whole list would drop what another tab added since this page loaded it.
    expect(calls.some((call) => call.method === 'PATCH')).toBe(false)
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('puts a result of more than 100 symbols into a new watchlist with one request', async () => {
    const rows = Array.from({ length: 150 }, (_, index) => ({ ...makeResult().rows[0]!, symbol: `SYM${index}` }))
    const { calls } = renderScreener('?rank=roc(close,+126)', (call) => {
      if (call.path === '/market/screen') return { body: makeResult({ rows, passed: 150, evaluated: 150 }) }
      if (call.method === 'POST' && call.path === '/watchlists') return { status: 201, body: { ...WATCHLIST, id: 6 } }
      return undefined
    })
    await userEvent.click(await screen.findByRole('button', { name: 'Add all to a watchlist' }))
    const dialog = await screen.findByRole('dialog')
    await waitFor(() => expect(within(dialog).getByRole('combobox')).toBeEnabled())
    await userEvent.selectOptions(within(dialog).getByRole('combobox'), 'New watchlist')
    await userEvent.type(within(dialog).getByRole('textbox'), 'Momentum')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Add to watchlist' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    const sent = calls.filter((call) => call.method === 'POST' && call.path.startsWith('/watchlists'))
    expect(sent.map((call) => call.path)).toEqual(['/watchlists'])
    expect(sent[0]?.body).toEqual({ name: 'Momentum', symbols: rows.map((row) => row.symbol) })
  })

  it('says that histories are still loading and that nothing passed', async () => {
    renderScreener('?filter=close+>+1', (call) => (call.path === '/market/screen' ? { body: makeResult({ loading: 2, rows: [], passed: 0, evaluated: 1 }) } : undefined))
    expect(await screen.findByText('Loading the history of 2 symbols')).toBeInTheDocument()
    expect(screen.getByText('No symbol passed the filter')).toBeInTheDocument()
  })

  it('shows a refused request with a way to retry', async () => {
    renderScreener('?universe=watchlist:9&rank=close', (call) => (call.path === '/market/screen' ? apiError(404, 'watchlist_not_found', 'No such watchlist.') : undefined))
    expect(await screen.findByText('No such watchlist.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
  })
})
