/** A form that is left before the server refuses still tells about the refusal, once, as a notice. */
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent, { type UserEvent } from '@testing-library/user-event'
import type { ReactElement } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { AnalystPage } from './analyst/AnalystPage'
import { NewBacktestPage } from './backtests/NewBacktestPage'
import { WatchlistPanel } from './markets/WatchlistPanel'
import { NewOptimizationPage } from './optimizations/NewOptimizationPage'
import { WorldsPage } from './simulator/WorldsPage'
import { apiError, makeWorld, mockApi, type MockReply } from './trade/testing'

afterEach(() => vi.unstubAllGlobals())

const SPEC = { name: 'Trend', universe: ['AAPL'], params: { fast: { value: 10, type: 'int', min: 5, max: 15, step: 5 } } }
const STRATEGY = { id: 1, name: 'Trend', description: '', archived: false, version: 1, tags: [], created_at: '2026-03-01T09:00:00Z', updated_at: '2026-03-01T09:00:00Z', spec: SPEC }
const WATCHLIST = { id: 5, name: 'Mine', position: 0, created_at: '2024-01-01T00:00:00Z', items: [] }

const pageOf = (items: unknown[]) => ({ body: { items, next_cursor: null } })
const READS: Record<string, MockReply> = {
  '/watchlists': pageOf([WATCHLIST]),
  '/worlds': pageOf([makeWorld()]),
  '/accounts': pageOf([]),
  '/ai/analyses': pageOf([]),
  '/llm/providers': { body: [{ id: 1, name: 'Demo', demo: true, system: true, enabled: true, is_default: false, default_model: 'demo', models: [] }] },
  '/strategies': pageOf([STRATEGY]),
  '/strategies/1': { body: STRATEGY },
  '/strategies/1/versions': pageOf([]),
}

interface Case {
  form: string
  element: ReactElement
  query?: string
  request: string
  send: (user: UserEvent) => Promise<void>
  notice: string
}

const rename = (open: (user: UserEvent) => Promise<void>) => async (user: UserEvent) => {
  await open(user)
  const dialog = await screen.findByRole('dialog')
  await user.type(within(dialog).getByRole('textbox'), ' 2')
  await user.click(within(dialog).getByRole('button', { name: 'Save name' }))
}

const CASES: Case[] = [
  {
    form: 'the new name of a watchlist',
    element: <WatchlistPanel worldId={null} />,
    request: 'PATCH /watchlists/5',
    send: rename(async (user) => {
      await screen.findByText('Mine')
      await user.click(screen.getByRole('button', { name: 'Watchlist actions' }))
      await user.click(await screen.findByRole('menuitem', { name: 'Rename' }))
    }),
    notice: 'The watchlist was not renamed',
  },
  {
    form: 'the new name of a world',
    element: <WorldsPage />,
    request: 'PATCH /worlds/2',
    send: rename(async (user) => {
      await user.click(await screen.findByRole('button', { name: /^Actions/ }))
      await user.click(await screen.findByRole('menuitem', { name: 'Rename' }))
    }),
    notice: 'The world was not renamed',
  },
  {
    form: 'the start of a backtest',
    element: <NewBacktestPage />,
    query: '?strategy=1',
    request: 'POST /backtests',
    send: async (user) => {
      const start = screen.getByRole('button', { name: 'Run backtest' })
      await screen.findByRole('button', { name: 'Remove AAPL' })
      await user.click(start)
    },
    notice: 'The backtest could not be started',
  },
  {
    form: 'the start of an optimization',
    element: <NewOptimizationPage />,
    query: '?strategy=1',
    request: 'POST /optimizations',
    send: async (user) => {
      await screen.findByLabelText('Minimum of fast')
      await user.click(screen.getByRole('button', { name: 'Run optimization' }))
    },
    notice: 'The optimization could not be started',
  },
  {
    form: 'the start of an analysis',
    element: <AnalystPage />,
    query: '?symbol=AAPL',
    request: 'POST /ai/analyses',
    send: async (user) => {
      const analyze = await screen.findByRole('button', { name: 'Analyze' })
      await waitFor(() => expect(analyze).toBeEnabled()) // from when it is known who answers
      await user.click(analyze)
    },
    notice: 'The analysis of AAPL could not be started',
  },
]

it.each(CASES)('$form', async ({ element, query = '', request, send, notice }) => {
  let refuse = () => {}
  const refused = new Promise<MockReply>((resolve) => (refuse = () => resolve(apiError(503, 'unavailable', 'The server is busy.'))))
  const calls = mockApi((call) => (`${call.method} ${call.path}` === request ? refused : call.method === 'GET' ? READS[call.path] : undefined))
  const { router } = renderRoutes([{ path: '/form', element }, { path: '/elsewhere', element: <p>Another page</p> }], { path: `/form${query}` })
  await send(userEvent.setup())
  await waitFor(() => expect(calls.map((call) => `${call.method} ${call.path}`)).toContain(request))
  await act(() => router.navigate('/elsewhere'))
  expect(await screen.findByText('Another page')).toBeInTheDocument()
  refuse()
  expect(await screen.findByText(notice)).toBeInTheDocument()
  expect(screen.getByText(/The server is busy\./)).toBeInTheDocument()
})
