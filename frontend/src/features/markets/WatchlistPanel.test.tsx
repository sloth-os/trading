import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { mockApi, type MockReply } from '../trade/testing'
import { WatchlistPanel } from './WatchlistPanel'

afterEach(() => vi.unstubAllGlobals())

const list = (id: number, name: string) => ({ id, name, position: id, created_at: '2024-01-01T00:00:00Z', items: [] })

it('adds nothing to a list for which it was not typed', async () => {
  let answer: (reply: MockReply) => void = () => undefined
  const calls = mockApi((call) => {
    if (call.path === '/watchlists') return { body: { items: [list(1, 'Food'), list(2, 'Energy')], next_cursor: null } }
    if (call.path === '/market/search') return new Promise((resolve) => (answer = resolve))
    return undefined
  })
  renderRoutes([{ path: '/', element: <WatchlistPanel worldId={null} /> }])
  const user = userEvent.setup()
  await user.type(await screen.findByRole('combobox', { name: 'Add a symbol to Food' }), 'foodbridge{Enter}')
  await waitFor(() => expect(calls.some((call) => call.path === '/market/search')).toBe(true))
  await user.selectOptions(screen.getByRole('combobox', { name: 'Watchlist' }), 'Energy')
  await act(async () => answer({ body: [{ symbol: 'SYN-FOOD', name: 'Foodbridge', exchange: 'SYN', asset_class: 'equity', currency: 'USD' }] }))
  // What was typed is still there, for whoever wants it in this list.
  expect(await screen.findByRole('combobox', { name: 'Add a symbol to Energy' })).toHaveValue('foodbridge')
  expect(calls.filter((call) => call.method !== 'GET')).toEqual([])
})
