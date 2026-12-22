import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { makeUser, renderRoutes } from '@/test/render'

import { apiError, mockApi, type MockCall, type MockReply } from '../trade/testing'
import type { MarketSource } from './api'
import { MarketDataPanel, sourceHealth } from './MarketDataPanel'

afterEach(() => vi.unstubAllGlobals())

function makeSource(overrides: Partial<MarketSource> = {}): MarketSource {
  return {
    name: 'cboe',
    enabled: true,
    capabilities: ['quotes', 'daily_bars'],
    ok_count: 1200,
    error_count: 0,
    last_ok_at: '2026-03-02T15:00:00Z',
    last_error_at: null,
    last_error: null,
    cooldown_until: null,
    requires_key: false,
    note: null,
    ...overrides,
  }
}

function renderPanel(handler: (call: MockCall) => MockReply) {
  const calls = mockApi(handler)
  renderRoutes([{ path: '/', element: <MarketDataPanel /> }], { session: { user: makeUser({ role: 'admin' }) } })
  return calls
}

describe('sourceHealth', () => {
  const now = Date.parse('2026-03-02T15:00:00Z')
  it('puts the most important state first', () => {
    expect(sourceHealth(makeSource({ enabled: false }), now).text).toBe('Disabled')
    expect(sourceHealth(makeSource({ cooldown_until: '2026-03-02T15:10:00Z' }), now).text).toBe('Paused')
    expect(sourceHealth(makeSource({ cooldown_until: '2026-03-02T14:00:00Z' }), now).text).toBe('Healthy')
    expect(sourceHealth(makeSource({ last_error_at: '2026-03-02T15:00:01Z' }), now).text).toBe('Last request failed')
    expect(sourceHealth(makeSource({ last_ok_at: null }), now).text).toBe('Not used yet')
  })
})

describe('market data page', () => {
  it('shows every source with its counts, last error and pause', async () => {
    renderPanel((call) =>
      call.path === '/admin/market/providers'
        ? {
            body: [
              makeSource(),
              makeSource({ name: 'nasdaq', error_count: 5, last_error_at: '2026-03-02T15:05:00Z', last_error: 'HTTP 429', cooldown_until: '2999-01-01T00:00:00Z' }),
              makeSource({ name: 'keyed', enabled: false, note: 'needs an API key' }),
            ],
          }
        : undefined,
    )
    const healthy = await screen.findByRole('region', { name: 'cboe' })
    expect(within(healthy).getByText('Healthy')).toBeInTheDocument()
    expect(within(healthy).getByText('Quotes, Daily bars')).toBeInTheDocument()
    expect(within(healthy).getByText('1,200')).toBeInTheDocument()

    const paused = screen.getByRole('region', { name: 'nasdaq' })
    expect(within(paused).getByText('Paused')).toBeInTheDocument()
    expect(within(paused).getByText('HTTP 429')).toBeInTheDocument()

    const disabled = screen.getByRole('region', { name: 'keyed' })
    expect(within(disabled).getByText('needs an API key')).toBeInTheDocument()
    expect(within(disabled).queryByRole('button')).not.toBeInTheDocument()
  })

  it('resets a source and loads the list again', async () => {
    let paused = true
    const calls = renderPanel((call) => {
      const source = makeSource({ cooldown_until: paused ? '2999-01-01T00:00:00Z' : null })
      if (call.method === 'POST' && call.path === '/admin/market/providers/cboe/reset') {
        paused = false
        return { body: makeSource() }
      }
      return call.path === '/admin/market/providers' ? { body: [source] } : undefined
    })
    await userEvent.click(await screen.findByRole('button', { name: 'Reset cboe' }))
    await waitFor(() => expect(screen.getByText('Healthy')).toBeInTheDocument())
    expect(calls.filter((call) => call.method === 'POST')).toHaveLength(1)
  })

  it('reports a server error instead of an empty list', async () => {
    renderPanel((call) => (call.path === '/admin/market/providers' ? apiError(404, 'not_found', 'No such route') : undefined))
    expect(await screen.findByText('No such route')).toBeInTheDocument()
  })
})
