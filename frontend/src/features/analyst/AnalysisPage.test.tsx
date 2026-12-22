import { screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { SelectionProvider } from '@/app/selection'
import { makeUser, renderRoutes } from '@/test/render'

import { makeWorld, mockApi } from '../trade/testing'
import { AnalysisPage } from './AnalysisPage'
import { parseSignal } from './signal'

afterEach(() => vi.unstubAllGlobals())

const LIVE = makeWorld({ id: 1, kind: 'live', name: 'Live', start: null, last_session: null })
const REPLAY = makeWorld({ id: 2, name: 'Spring 2024' })

const ANALYSIS = {
  id: 9, job_id: null, symbol: 'AAPL', horizon: 'swing', world_id: 2, status: 'done', model: 'm', provider_id: 1, provider_name: 'P', as_of: '2024-03-01T21:00:00Z', created_at: '2026-03-02T10:00:00Z', finished_at: '2026-03-02T10:01:00Z', error: '', report_md: '', usage: {}, outcomes: [],
  signal: { rating: 'buy', confidence: 0.6, horizon: 'swing', thesis: 'Up.', key_levels: { support: [119.12, 120.68, 105.48], resistance: [131, 128.5] } },
  data_pack: { as_of: '2024-03-01T21:00:00+00:00', price: { last: 123.4, price_time: '2024-03-01T21:00:00+00:00' }, news: [{ published_at: '2024-02-28T12:30:00+00:00' }] },
}

function open(worlds: unknown[]) {
  const page = (items: unknown[]) => ({ body: { items, next_cursor: null } })
  mockApi((call) => (call.path === '/ai/analyses/9' ? { body: ANALYSIS } : call.path === '/worlds' ? page(worlds) : call.path === '/accounts' ? page([]) : undefined))
  renderRoutes([{ path: '/ai/analyst/:analysisId', element: <SelectionProvider><AnalysisPage /></SelectionProvider> }], { path: '/ai/analyst/9', preferences: { timeZone: 'UTC' }, session: { user: makeUser() } })
}

it('names the world of the analysis when another one is selected, and writes times like everywhere else', async () => {
  open([LIVE, REPLAY])
  expect(await screen.findAllByText('(another one is selected above)')).not.toHaveLength(0)
  const about = screen.getByText('World').closest('div') as HTMLElement
  expect(within(about).getByText('Spring 2024')).toBeInTheDocument()
  expect(screen.getAllByText('Mar 1, 2024, 21:00').length).toBeGreaterThanOrEqual(3)
  expect(screen.getByText('Feb 28, 2024, 12:30')).toBeInTheDocument()
  const raw = screen.getByText('Raw data pack (JSON)').closest('details') as HTMLElement
  for (const text of screen.queryAllByText(/T21:00:00\+00:00/)) expect(raw).toContainElement(text)
})

it('says that the world is gone', async () => {
  open([LIVE])
  expect(await screen.findAllByText('A deleted world')).not.toHaveLength(0)
  // Only replays can be deleted: their simulated times stay marked as such.
  const asOf = screen.getByText(/later prices are not part of this report/)
  expect(within(asOf).getByText('sim')).toBeInTheDocument()
})

it('puts the nearest level first', () => {
  expect(parseSignal(ANALYSIS.signal)).toMatchObject({ support: [120.68, 119.12, 105.48], resistance: [128.5, 131] })
})
