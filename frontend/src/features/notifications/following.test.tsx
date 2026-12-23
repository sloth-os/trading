/** A notice leads from the page of one run straight to another one: nothing of the first may reach the second. */
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { StaticSelectionProvider } from '@/app/selection'
import { renderRoutes } from '@/test/render'

import { AnalysisPage } from '../analyst/AnalysisPage'
import { BacktestPage } from '../backtests/BacktestPage'
import { OptimizationPage } from '../optimizations/OptimizationPage'
import { mockApi, type MockReply } from '../trade/testing'

afterEach(() => vi.unstubAllGlobals())

const run = (id: number) => ({ id, name: `Run ${id}`, strategy_id: null, strategy_version: null, job_id: null, status: 'failed', progress: 1, config: {}, error: 'No data.', spec: {}, summary: {}, tries: null, created_at: '2026-03-02T10:00:00Z', finished_at: '2026-03-02T10:01:00Z' })
const analysis = (id: number) => ({ ...run(id), symbol: `RUN${id}`, horizon: 'swing', world_id: 1, status: 'done', model: 'm', provider_id: 1, provider_name: 'P', as_of: '2026-03-01T21:00:00Z', report_md: '', usage: {}, outcomes: [], signal: {}, data_pack: {} })

it.each([
  { page: 'backtest', path: '/backtests', element: <BacktestPage />, api: '/backtests', make: run, title: /Run 2/, menu: 'Delete backtest', confirm: 'Delete backtest' },
  { page: 'optimization', path: '/backtests/optimizations', element: <OptimizationPage />, api: '/optimizations', make: run, title: /Run 2/, menu: 'Delete optimization', confirm: 'Delete optimization' },
  { page: 'analysis', path: '/ai/analyst', element: <AnalysisPage />, api: '/ai/analyses', make: analysis, title: /RUN2/, menu: null, confirm: 'Delete analysis' },
])('stays on the page of the other $page when the first one is gone', async ({ path, element, api, make, title, menu, confirm }) => {
  let answer: (reply: MockReply) => void = () => {}
  mockApi((call) => {
    if (call.method === 'DELETE') return new Promise<MockReply>((resolve) => { answer = resolve })
    const id = Number(call.path.startsWith(`${api}/`) ? call.path.slice(api.length + 1) : Number.NaN)
    return Number.isInteger(id) ? { body: make(id) } : { body: { items: [], next_cursor: null } }
  })
  const { router } = renderRoutes(
    [
      { path, element: <p>The list</p> },
      { path: `${path}/:${api.endsWith('analyses') ? 'analysisId' : api === '/backtests' ? 'backtestId' : 'optimizationId'}`, element: <StaticSelectionProvider value={{ available: true, worldId: 1, accountId: null }}>{element}</StaticSelectionProvider> },
    ],
    { path: `${path}/1` },
  )
  const user = userEvent.setup()
  if (menu) {
    await user.click(await screen.findByRole('button', { name: 'More actions' }))
    await user.click(await screen.findByRole('menuitem', { name: menu }))
  } else await user.click(await screen.findByRole('button', { name: /^Delete/ }))
  await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: confirm }))
  await act(() => router.navigate(`${path}/2`))
  expect(await screen.findByRole('heading', { level: 1, name: title })).toBeInTheDocument()
  answer({ body: {} })
  expect(await screen.findByText(/deleted$/)).toBeInTheDocument()
  await waitFor(() => expect(screen.getByRole('heading', { level: 1, name: title })).toBeInTheDocument())
  expect(router.state.location.pathname).toBe(`${path}/2`)
})
