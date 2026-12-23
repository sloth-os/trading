import { screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { eventStream } from '@/lib/stream/eventStream'
import { createTestQueryClient, renderRoutes } from '@/test/render'

import { WatchlistPanel } from '../markets/WatchlistPanel'
import { CompetitionPage } from '../simulator/CompetitionPage'
import { WorldClockControls } from '../simulator/WorldClockControls'
import { FillsTable } from './ActivityTables'
import { PositionsTable } from './PositionsTable'
import { registerSimulatorStreamRules } from './stream'
import { makeCompetition, makeFill, makePosition, makeQuote, makeWorld, mockApi } from './testing'

class FakeEventSource {
  readyState = 1
  onopen: ((event: Event) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  addEventListener(): void {}
  close(): void {}
}

const queryClient = createTestQueryClient()

beforeEach(() => {
  vi.stubGlobal('EventSource', FakeEventSource)
  registerSimulatorStreamRules()
  // The application providers register these two; the test stands in for them.
  eventStream.invalidateOn('world', () => [['worlds']])
  eventStream.invalidateOn('account', () => [['accounts']])
  eventStream.start(queryClient)
})

afterEach(() => {
  eventStream.stop()
  queryClient.clear()
  vi.unstubAllGlobals()
})

describe('event-stream-driven updates', () => {
  it('follows a competition whose clock was stepped, and one that was changed or ended', async () => {
    let members = 2
    mockApi((call) => {
      if (call.path === '/competitions/5') return { body: makeCompetition({ state: 'scheduled', members }) }
      if (call.path === '/worlds/2') return { body: makeWorld({ can_control: false, competition_id: 5 }) }
      return undefined
    })
    renderRoutes([{ path: '/simulator/competitions/:competitionId', element: <CompetitionPage /> }], { path: '/simulator/competitions/5', queryClient })
    const shows = (count: number) => waitFor(() => expect(screen.getByText('Members').closest('div')).toHaveTextContent(`${count} of`))
    await screen.findByText('Members')
    await shows(2)
    members = 3
    eventStream.dispatch('world', { world_id: 2, cursor_ts: '2024-01-04T21:00:00Z', status: 'paused' })
    await shows(3)
    members = 4
    eventStream.dispatch('notification', { id: 1, kind: 'competition_finished', title: 'Over', ref_type: 'competition', ref_id: '5' })
    await shows(4)
  })

  it('shows a new position and fill when a fill event arrives', async () => {
    let filled = false
    mockApi((call) => {
      if (call.path === '/accounts/12/positions') return { body: filled ? [makePosition({ symbol: 'NVDA' })] : [] }
      if (call.path === '/accounts/12/fills') return { body: { items: filled ? [makeFill({ symbol: 'NVDA' })] : [], next_cursor: null } }
      return undefined
    })
    renderRoutes(
      [
        {
          path: '/',
          element: (
            <>
              <PositionsTable accountId={12} />
              <FillsTable accountId={12} />
            </>
          ),
        },
      ],
      { queryClient },
    )
    expect(await screen.findByText('No open positions')).toBeInTheDocument()
    expect(await screen.findByText('No fills yet')).toBeInTheDocument()

    filled = true
    // An event of another account changes nothing here.
    eventStream.dispatch('fill', { account_id: 99, order_id: 1, fill_id: 1, symbol: 'NVDA', side: 'buy', qty: '10', price: '187.40' })
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(screen.getByText('No open positions')).toBeInTheDocument()

    eventStream.dispatch('fill', { account_id: 12, order_id: 345, fill_id: 1, symbol: 'NVDA', side: 'buy', qty: '10', price: '187.40' })
    expect(await within(screen.getByRole('table', { name: 'Positions' })).findByRole('link', { name: 'NVDA' })).toBeInTheDocument()
    expect(await within(screen.getByRole('table', { name: 'Fills' })).findByRole('link', { name: 'NVDA' })).toBeInTheDocument()
  })

  it('refreshes orders and positions on order and account events', async () => {
    let version = 1
    const calls = mockApi((call) => (call.path === '/accounts/12/positions' ? { body: [makePosition({ qty: String(version * 10) })] } : undefined))
    renderRoutes([{ path: '/', element: <PositionsTable accountId={12} /> }], { queryClient })
    const row = (await screen.findByRole('link', { name: 'AAPL' })).closest('tr') as HTMLElement
    expect(within(row).getAllByRole('cell')[1]).toHaveTextContent('10')
    version = 2
    eventStream.dispatch('order', { account_id: 12, order_id: 345, status: 'filled', symbol: 'AAPL' })
    await waitFor(() => expect(within(row).getAllByRole('cell')[1]).toHaveTextContent('20'))
    version = 3
    eventStream.dispatch('account', { account_id: 12 })
    await waitFor(() => expect(within(row).getAllByRole('cell')[1]).toHaveTextContent('30'))
    expect(calls.filter((call) => call.path === '/accounts/12/positions').length).toBeGreaterThanOrEqual(3)
  })

  it('patches quotes in place from quote events of the same world', async () => {
    const calls = mockApi((call) => {
      if (call.path === '/watchlists') return { body: { items: [{ id: 1, name: 'Tech', position: 0, created_at: '2026-03-01T10:00:00Z', items: [{ symbol: 'AAPL', name: 'Apple', asset_class: 'equity', position: 0, added_at: '2026-03-01T10:00:00Z' }] }], next_cursor: null } }
      if (call.path === '/market/quotes') return { body: { world_id: 1, quotes: [makeQuote()], missing: [] } }
      if (call.path === '/market/search') return { body: [] }
      return undefined
    })
    renderRoutes([{ path: '/', element: <WatchlistPanel worldId={1} /> }], { queryClient })
    const row = (await screen.findByRole('link', { name: 'AAPL' })).closest('tr') as HTMLElement
    await waitFor(() => expect(row).toHaveTextContent('189.12'))
    expect(row).toHaveTextContent('+1.00%')

    eventStream.dispatch('quote', { symbol: 'AAPL', price: 185.5, change_pct: -0.0093, ts: '2026-03-02T15:01:00Z', world_id: 2 })
    expect(row).toHaveTextContent('189.12')
    eventStream.dispatch('quote', { symbol: 'AAPL', price: 185.5, change_pct: -0.0093, ts: '2026-03-02T15:01:00Z', world_id: 1 })
    await waitFor(() => expect(row).toHaveTextContent('185.50'))
    expect(row).toHaveTextContent('\u25BC')
    expect(row).toHaveTextContent('\u22120.93%')
    // Patched from the event: no second request for quotes.
    expect(calls.filter((call) => call.path === '/market/quotes')).toHaveLength(1)
  })

  it('moves the world clock when a world event arrives', async () => {
    let world = makeWorld()
    mockApi((call) => (call.path === '/worlds/2' ? { body: world } : undefined))
    renderRoutes([{ path: '/', element: <WorldClockControls worldId={2} /> }], { queryClient })
    const region = await screen.findByRole('region', { name: 'Clock of Time machine' })
    expect(region).toHaveTextContent('Jan 3, 2024')
    world = makeWorld({ now_ts: '2024-02-01T21:00:00Z', last_session: '2024-02-01', status: 'running' })
    eventStream.dispatch('world', { world_id: 2, cursor_ts: '2024-02-01T21:00:00Z', status: 'running' })
    await waitFor(() => expect(region).toHaveTextContent('Feb 1, 2024'))
    expect(region).toHaveTextContent('Playing')
  })
})
