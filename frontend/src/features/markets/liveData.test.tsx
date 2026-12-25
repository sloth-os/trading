import { act, renderHook, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { SelectionProvider } from '@/app/selection'
import { settingKey, writeSetting } from '@/lib/hooks/useLocalSetting'
import { TestProviders, createTestQueryClient, makeUser, renderRoutes } from '@/test/render'

import { makeQuote, makeWorld, mockApi, type MockCall, type MockReply } from '../trade/testing'
import type { Fundamentals } from '../trade/types'
import { overviewPause, useOverview } from './api'
import { MarketsPage } from './MarketsPage'
import { SymbolPage } from './SymbolPage'

afterEach(() => vi.unstubAllGlobals())

const TS = '2026-12-18T15:00:00Z'

function show(path: string, answers: Record<string, unknown | ((call: MockCall) => unknown)>) {
  const calls = mockApi(async (call): Promise<MockReply> => {
    if (call.path === '/worlds') return { body: [makeWorld({ id: 1, name: 'Live market', kind: 'live' })] }
    if (call.path === '/accounts' || call.path === '/watchlists') return { body: [] }
    const answer = answers[decodeURIComponent(call.path)]
    if (answer === undefined) return undefined
    return { body: typeof answer === 'function' ? await (answer as (call: MockCall) => unknown)(call) : answer }
  })
  renderRoutes(
    [
      { path: '/markets', element: <SelectionProvider><MarketsPage /></SelectionProvider> },
      { path: '/markets/:symbol', element: <SelectionProvider><SymbolPage /></SelectionProvider> },
    ],
    { path, session: { user: makeUser() } },
  )
  return calls
}

describe('market overview', () => {
  const overview = (fields: object) => ({ world_id: 1, now_ts: TS, indices: [], watchlist: [], loading: 0, ...fields })

  it('says that prices are being loaded and asks again soon', async () => {
    let asked = 0
    show('/markets', {
      '/market/overview': () => {
        asked += 1
        return asked === 1 ? overview({ loading: 10 }) : overview({ indices: [{ symbol: '^SPX', name: 'S&P 500', price: 6800.5, change_pct: 0.01, ts: TS }] })
      },
    })
    expect(await screen.findByText(/Prices are being loaded\. 10 are still to come/)).toBeInTheDocument()
    expect(screen.queryByText(/No market data/i)).not.toBeInTheDocument()
    expect(await screen.findByText('S&P 500', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.queryByText(/being loaded/)).not.toBeInTheDocument()
  }, 10_000)

  it('asks less often when the prices do not come', () => {
    expect([1, 19, 20, 500].map((answers) => overviewPause(10, answers, true))).toEqual([3_000, 3_000, 15_000, 15_000])
    expect([overviewPause(0, 500, true), overviewPause(0, 1, false)]).toEqual([60_000, false])
  })

  it('counts from the moment the prices went missing, however long the page has been open', async () => {
    let loading = 0
    let asked = 0
    const queryClient = createTestQueryClient()
    mockApi((call) => (call.path === '/market/overview' ? ((asked += 1), { body: overview({ loading }) }) : undefined))
    const { result } = renderHook(() => useOverview(1), { wrapper: ({ children }) => <TestProviders queryClient={queryClient}>{children}</TestProviders> })
    await waitFor(() => expect(result.current.data?.loading).toBe(0))
    for (let round = 0; round < 30; round++) await act(() => result.current.refetch())
    loading = 10
    await act(() => result.current.refetch())
    await waitFor(() => expect(result.current.data?.loading).toBe(10))
    const before = asked
    await waitFor(() => expect(asked).toBe(before + 1), { timeout: 5000 })
  }, 10_000)
})

describe('symbol page without the first source', () => {
  const instrument = { symbol: 'AAPL', name: 'Apple Inc.', exchange: 'NASDAQ', asset_class: 'equity', currency: 'USD', tradable: true, synthetic: false, known: true, world_id: 1, coverage: null }
  const answers = (symbol: string, fields: object, missing: Fundamentals['missing']) => ({
    [`/market/instruments/${symbol}`]: { ...instrument, symbol, ...fields },
    '/market/quotes': { world_id: 1, quotes: [makeQuote({ symbol, price: 6800.5 })], missing: [] },
    '/market/news': [],
    '/market/bars': (call: MockCall) => ({ symbol, timeframe: call.query.get('timeframe') ?? '1d', source: 'tencent', bars: [{ t: 1_766_070_000, o: 1, h: 2, l: 1, c: 1.5, v: 10 }] }),
    [`/market/fundamentals/${symbol}`]: { symbol, world_id: 1, profile: { market_cap: 5e12, pe_ratio: 40.25, week_52_high: 300, source: 'tencent', as_of: TS }, financials: {}, withheld: [], missing },
  })

  it('shows the figures with their source, one sentence for the rest and no empty card', async () => {
    const calls = show('/markets/AAPL', answers('AAPL', {}, ['sector', 'description', 'statements', 'headlines']))
    expect(await screen.findByText('Market value')).toBeInTheDocument()
    expect(screen.getByText('Price / earnings')).toBeInTheDocument()
    expect(screen.getByText(/Source: Tencent, as of/)).toBeInTheDocument()
    expect(screen.getByText(/has the sector, description, annual statements, or headlines of this instrument\./)).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByText('Headlines')).not.toBeInTheDocument())
    expect(await screen.findByText('Latest session')).toBeInTheDocument()
    expect(calls.some((call) => call.path === '/market/bars' && call.query.get('timeframe') === '1m')).toBe(true)
    expect(await screen.findByRole('link', { name: 'Trade AAPL' })).toBeInTheDocument()
  })

  it('says that the longest chart holds the latest bars only, when there are more', async () => {
    const calls = show('/markets/AAPL', {
      ...answers('AAPL', {}, []),
      '/market/bars': (call: MockCall) => ({ symbol: 'AAPL', timeframe: '1d', source: 'tencent', bars: Array.from({ length: Number(call.query.get('limit')) }, (_, index) => ({ t: 1_000_000_000 - (1_000_000_000 % 86_400) + index * 86_400, o: 1, h: 2, l: 1, c: 1.5, v: 10 })) }),
    })
    const all = await screen.findByRole('radio', { name: 'All' })
    expect(screen.queryByText(/older ones are not shown/)).not.toBeInTheDocument()
    await userEvent.setup().click(all)
    expect(await screen.findByText('These are the latest 5,000 bars; older ones are not shown.')).toBeInTheDocument()
    expect(calls.some((call) => call.path === '/market/bars' && call.query.get('limit') === '5000')).toBe(true)
  })

  it('gives indicators that begin alike names of their own, also those that were stored alike', async () => {
    const long = (days: number) => `sma(close, 20) * (1 + 2 * stdev(close, ${days}) / sma(close, ${days}))`
    const start = long(20).slice(0, 32)
    writeSetting(settingKey('markets.indicators', makeUser().id), JSON.stringify([{ name: start, expr: long(20) }, { name: start, expr: long(50) }]))
    const calls = show('/markets/AAPL', { ...answers('AAPL', {}, []), '/market/indicators': { t: [], series: [] } })
    const user = userEvent.setup()
    const names = () => screen.getAllByRole('button', { name: /^Remove indicator/ }).map((button) => button.getAttribute('aria-label'))
    const own = (...ends: string[]) => ends.map((end) => `Remove indicator ${start.slice(0, end ? 28 : 32)}${end}`)
    await screen.findByRole('textbox', { name: 'Expression' })
    expect(names()).toEqual(own('', ' (2)'))
    await user.click(screen.getByRole('textbox', { name: 'Expression' }))
    await user.paste(long(90))
    await user.keyboard('{Enter}')
    expect(names()).toEqual(own('', ' (2)', ' (3)'))
    await waitFor(() => expect(calls.findLast((call) => call.path === '/market/indicators')?.body).toMatchObject({ expressions: [20, 50, 90].map((days) => ({ expr: long(days) })) }))
    await user.click(screen.getByRole('button', { name: own(' (2)')[0] }))
    expect(names()).toEqual(own('', ' (3)'))
    writeSetting(settingKey('markets.indicators', makeUser().id), null)
  })

  it('shows an index in points and does not offer to trade it', async () => {
    show('/markets/%5ESPX', answers('^SPX', { asset_class: 'index', name: 'S&P 500 Index', tradable: false }, ['headlines']))
    expect(await screen.findByText('Not tradable')).toBeInTheDocument()
    expect((await screen.findAllByText('6,800.50')).length).toBeGreaterThan(0)
    expect(screen.queryByText('$6,800.50')).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /^Trade/ })).not.toBeInTheDocument()
  })

  it('says that a first price and the bars are loading, shows preliminary bars and replaces them', async () => {
    const open: Record<string, (value: unknown) => void> = {}
    const later = (name: string) => new Promise((resolve) => { open[name] = resolve })
    const base = answers('AAPL', {}, [])
    let asked = 0
    const bars = (fields: object) => ({ symbol: 'AAPL', timeframe: '1d', source: 'tencent', bars: [{ t: 1_766_070_000, o: 1, h: 2, l: 1, c: 1.5, v: 10 }], preliminary: false, loading: false, ...fields })
    const calls = show('/markets/AAPL', {
      ...base,
      '/market/quotes': () => later('quotes'),
      '/market/bars': (call: MockCall) => {
        if (call.query.get('timeframe') === '1m') return bars({ timeframe: '1m' })
        asked += 1
        return asked === 1 ? later('bars') : asked === 2 ? bars({ loading: true }) : bars({})
      },
    })
    // The rest of the page does not wait for the history.
    expect(await screen.findByText('Apple Inc.')).toBeInTheDocument()
    expect(screen.getByText('Loading the price…')).toBeInTheDocument()
    expect(screen.getByText('Loading the price history…')).toBeInTheDocument()

    await waitFor(() => expect(Object.keys(open)).toHaveLength(2))
    open.quotes?.({ world_id: 1, quotes: [makeQuote({ symbol: 'AAPL', price: 180 })], missing: [] })
    expect((await screen.findAllByText('$180.00')).length).toBeGreaterThan(0)
    expect(screen.queryByText('Loading the price…')).not.toBeInTheDocument()

    open.bars?.(bars({ preliminary: true, loading: true }))
    expect(await screen.findByText('Preliminary: splits are still being checked.')).toBeInTheDocument()
    const minutes = () => calls.filter((call) => call.path === '/market/bars' && call.query.get('timeframe') === '1m').length
    expect(minutes()).toBe(0)
    expect(await screen.findByText('Loading older bars…', {}, { timeout: 5000 })).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByText('Loading older bars…')).not.toBeInTheDocument(), { timeout: 5000 })
    expect(asked).toBe(3)
    expect(minutes()).toBe(1)
    expect(calls.find((call) => call.path === '/market/bars')?.query.get('preliminary')).toBe('true')
  }, 15_000)
})
