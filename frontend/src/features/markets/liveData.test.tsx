import { screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { SelectionProvider } from '@/app/selection'
import { makeUser, renderRoutes } from '@/test/render'

import { makeQuote, makeWorld, mockApi, type MockCall, type MockReply } from '../trade/testing'
import type { Fundamentals } from '../trade/types'
import { MarketsPage } from './MarketsPage'
import { SymbolPage } from './SymbolPage'

afterEach(() => vi.unstubAllGlobals())

const TS = '2026-12-18T15:00:00Z'

function show(path: string, answers: Record<string, unknown | ((call: MockCall) => unknown)>) {
  const calls = mockApi((call): MockReply => {
    if (call.path === '/worlds') return { body: [makeWorld({ id: 1, name: 'Live market', kind: 'live' })] }
    if (call.path === '/accounts' || call.path === '/watchlists') return { body: [] }
    const answer = answers[decodeURIComponent(call.path)]
    if (answer === undefined) return undefined
    return { body: typeof answer === 'function' ? (answer as (call: MockCall) => unknown)(call) : answer }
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

  it('says that the first prices are being loaded and asks again soon', async () => {
    let asked = 0
    show('/markets', {
      '/market/overview': () => {
        asked += 1
        return asked === 1 ? overview({ loading: 10 }) : overview({ indices: [{ symbol: '^SPX', name: 'S&P 500', price: 6800.5, change_pct: 0.01, ts: TS }] })
      },
    })
    expect(await screen.findByText(/Prices are being loaded for the first time. 10 are still to come/)).toBeInTheDocument()
    expect(screen.queryByText(/No market data/i)).not.toBeInTheDocument()
    expect(await screen.findByText('S&P 500', {}, { timeout: 5000 })).toBeInTheDocument()
    expect(screen.queryByText(/being loaded for the first time/)).not.toBeInTheDocument()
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

  it('shows an index in points and does not offer to trade it', async () => {
    show('/markets/%5ESPX', answers('^SPX', { asset_class: 'index', name: 'S&P 500 Index', tradable: false }, ['headlines']))
    expect(await screen.findByText('Not tradable')).toBeInTheDocument()
    expect((await screen.findAllByText('6,800.50')).length).toBeGreaterThan(0)
    expect(screen.queryByText('$6,800.50')).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /^Trade/ })).not.toBeInTheDocument()
  })
})
