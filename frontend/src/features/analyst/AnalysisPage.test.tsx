import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useLocation } from 'react-router'
import { afterEach, expect, it, vi } from 'vitest'

import { SelectionProvider, useSelection } from '@/app/selection'
import { settingKey, writeSetting } from '@/lib/hooks/useLocalSetting'
import { makeUser, renderRoutes } from '@/test/render'

import { makeWorld, mockApi } from '../trade/testing'
import { AnalysisPage } from './AnalysisPage'
import { parseSignal } from './signal'

afterEach(() => {
  vi.unstubAllGlobals()
  writeSetting(settingKey('selection', makeUser().id), null)
})

const LIVE = makeWorld({ id: 1, kind: 'live', name: 'Live', start: null, last_session: null })
const REPLAY = makeWorld({ id: 2, name: 'Spring 2024' })

const ANALYSIS = {
  id: 9, job_id: null, symbol: 'AAPL', horizon: 'swing', world_id: 2, status: 'done', model: 'm', provider_id: 1, provider_name: 'P', as_of: '2024-03-01T21:00:00Z', created_at: '2026-03-02T10:00:00Z', finished_at: '2026-03-02T10:01:00Z', error: '', report_md: '', usage: {}, outcomes: [],
  signal: { rating: 'buy', confidence: 0.6, horizon: 'swing', thesis: 'Up.', key_levels: { support: [119.12, 120.68, 105.48], resistance: [131, 128.5] } },
  data_pack: { as_of: '2024-03-01T21:00:00+00:00', price: { last: 123.4, price_time: '2024-03-01T21:00:00+00:00' }, news: [{ published_at: '2024-02-28T12:30:00+00:00' }] },
}

/** Where a link has led to, and the world that is selected there. */
function Elsewhere() {
  const [{ pathname, search }, { world }] = [useLocation(), useSelection()]
  return <p>{`${pathname}${search} in ${world?.name}`}</p>
}

function open(worlds: unknown[], changes: object = {}) {
  const page = (items: unknown[]) => ({ body: { items, next_cursor: null } })
  const calls = mockApi((call) => {
    if (call.path === '/ai/analyses/9') return { body: { ...ANALYSIS, ...changes } }
    if (call.path.startsWith('/jobs/4')) return { body: { id: 4, status: 'running', progress: 0.5, message: '' } }
    return call.path === '/worlds' ? page(worlds) : call.path === '/accounts' ? page([]) : undefined
  })
  const elsewhere = ['/trade', '/ai/analyst'].map((path) => ({ path, element: <SelectionProvider><Elsewhere /></SelectionProvider> }))
  renderRoutes([{ path: '/ai/analyst/:analysisId', element: <SelectionProvider><AnalysisPage /></SelectionProvider> }, ...elsewhere], { path: '/ai/analyst/9', preferences: { timeZone: 'UTC' }, session: { user: makeUser() } })
  return calls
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

it.each([
  { link: 'Open the order ticket for AAPL', leads: '/trade?symbol=AAPL' },
  { link: 'Analyze again', leads: '/ai/analyst?symbol=AAPL&horizon=position' },
])('opens "$link" in the world of the report', async ({ link, leads }) => {
  open([LIVE, REPLAY], { horizon: 'position', signal: { ...ANALYSIS.signal, plan: { action: 'buy', entry: 120 } } })
  await screen.findAllByText('(another one is selected above)')
  await userEvent.click(screen.getByRole('link', { name: link }))
  expect(await screen.findByText(`${leads} in Spring 2024`)).toBeInTheDocument()
})

it('does not cancel an analysis with the second click of the double click that started it', async () => {
  const calls = open([LIVE], { status: 'running', job_id: 4, signal: {} })
  const canceled = () => calls.some((call) => call.path === '/jobs/4/cancel')
  const cancel = await screen.findByRole('button', { name: 'Cancel' })
  await userEvent.click(cancel)
  expect(canceled()).toBe(false)
  await waitFor(() => expect(cancel).not.toHaveAttribute('aria-disabled'))
  await userEvent.click(cancel)
  await waitFor(() => expect(canceled()).toBe(true))
  // The job may take some seconds to stop.
  expect(await screen.findByText('Cancel requested')).toBeInTheDocument()
})

it('does not call a canceled analysis failed', async () => {
  open([LIVE], { status: 'canceled', error: 'The analysis was canceled.', signal: {} })
  expect(await screen.findByText('The analysis was canceled before a report was written.')).toBeInTheDocument()
  expect(screen.queryByText(/failed|Check the model provider/)).not.toBeInTheDocument()
})
