import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { StaticSelectionProvider, type SelectionValue } from '@/app/selection'
import { renderRoutes } from '@/test/render'

import { apiError, mockApi, type MockReply } from '../trade/testing'
import { AnalystPage } from './AnalystPage'

afterEach(() => vi.unstubAllGlobals())

const DEMO = { id: 1, name: 'Demo', demo: true, system: true, enabled: true, is_default: false, default_model: 'demo', models: [] }
const WORK = { id: 3, name: 'Work endpoint', demo: false, system: false, enabled: true, is_default: false, default_model: 'large', models: [] }
const report = (id: number) => ({ id, job_id: null, symbol: 'AAPL', horizon: 'swing', world_id: 1, status: 'done', model: 'm', provider_id: 1, as_of: '2026-03-02T09:00:00Z', created_at: '2026-03-02T09:00:00Z', finished_at: null, error: '', report_md: '', usage: {}, signal: {}, data_pack: {} })

function open({ providers = () => [DEMO, WORK] as object[], create = (): MockReply | Promise<MockReply> => ({ status: 202, body: report(9) }), reports = [] as number[], path = '/ai/analyst?symbol=AAPL', selection = {} as Partial<SelectionValue> } = {}) {
  const left = [...reports]
  const calls = mockApi((call) => {
    if (call.path === '/llm/providers') return { body: providers() }
    if (call.path === '/ai/analyses' && call.method === 'POST') return create()
    if (call.method === 'DELETE') {
      left.splice(left.indexOf(Number(call.path.split('/').at(-1))), 1)
      return { body: null }
    }
    if (call.path === '/ai/analyses') {
      const items = left.filter((id) => id < Number(call.query.get('cursor') ?? Infinity)).slice(0, 2)
      const last = items.at(-1)
      return { body: { items: items.map(report), next_cursor: last !== undefined && left.some((id) => id < last) ? String(last) : null } }
    }
    return undefined
  })
  renderRoutes([{ path: '/ai/analyst', element: <StaticSelectionProvider value={selection}><AnalystPage /></StaticSelectionProvider> }, { path: '/ai/analyst/:analysisId', element: <p>The report</p> }], { path })
  return { requests: () => calls.filter((call) => call.method === 'POST').map((call) => call.body) }
}

const analyze = () => screen.getByRole('button', { name: 'Analyze' })
const model = () => screen.getByText(/^Model\b/, { selector: 'summary' })

it('names the provider that gets the data before anything is sent, and asks no other one', async () => {
  const { requests } = open()
  await waitFor(() => expect(model()).toHaveTextContent('Model: Demo model (not an LLM)'))
  await userEvent.click(analyze())
  expect(await screen.findByText('The report')).toBeInTheDocument()
  expect(requests()).toEqual([{ symbol: 'AAPL', horizon: 'swing', world_id: 1, provider_id: 1, model: null }])
})

it('asks the chosen provider for the chosen model', async () => {
  const { requests } = open()
  await waitFor(() => expect(analyze()).toBeEnabled())
  await userEvent.click(model())
  await userEvent.selectOptions(screen.getByLabelText('Model provider'), 'Work endpoint')
  await userEvent.type(screen.getByLabelText('Model'), 'small')
  expect(model()).toHaveTextContent('Model: Work endpoint, small')
  await userEvent.click(analyze())
  await screen.findByText('The report')
  expect(requests()).toEqual([expect.objectContaining({ provider_id: 3, model: 'small' })])
})

it('leads to the choice when nobody answers by default', async () => {
  open({ providers: () => [WORK] })
  await userEvent.click(await screen.findByRole('button', { name: 'Choose one' }))
  expect(analyze()).toBeDisabled()
  const choice = screen.getByLabelText('Model provider')
  expect(choice).toHaveFocus()
  expect(choice.closest('details')).toHaveAttribute('open')
  await userEvent.selectOptions(choice, 'Work endpoint')
  expect(analyze()).toBeEnabled()
  expect(screen.queryByRole('button', { name: 'Choose one' })).not.toBeInTheDocument()
})

it('says who answers now when the provider it named was disabled in the meantime', async () => {
  let providers = [DEMO, { ...WORK, is_default: true }]
  open({ providers: () => providers, create: () => apiError(404, 'provider_not_found', 'This model provider does not exist or is disabled.') })
  await waitFor(() => expect(model()).toHaveTextContent('Work endpoint'))
  providers = [DEMO, { ...WORK, is_default: true, enabled: false }]
  await userEvent.click(analyze())
  expect(await screen.findByText('This model provider does not exist or is disabled.')).toBeInTheDocument()
  await waitFor(() => expect(model()).toHaveTextContent('Demo model (not an LLM)'))
})

it('leads to the list when nobody knows whether the analysis was started', async () => {
  open({ create: () => Promise.reject(new TypeError('Failed to fetch')) })
  await waitFor(() => expect(model()).toHaveTextContent('Model: Demo model (not an LLM)'))
  await userEvent.click(analyze())
  expect(await screen.findByText('No answer from the server. The analysis of AAPL may have been started. Look at the list of analyses before you start it again.')).toBeVisible()
})

it('takes the horizon of the report that is to be repeated, and leads to a missing symbol', async () => {
  const { requests } = open({ path: '/ai/analyst?horizon=position' })
  expect(screen.getByRole('radio', { name: /^Position/ })).toBeChecked()
  await waitFor(() => expect(analyze()).toBeEnabled())
  await userEvent.click(analyze())
  expect(await screen.findByText('Choose a symbol to analyze.')).toBeInTheDocument()
  expect(screen.getByLabelText(/^Symbol/)).toHaveFocus()
  expect(requests()).toHaveLength(0)
})

it('says when a report was requested in the cell of its symbol, as small screens have no column for it', async () => {
  open({ reports: [1] })
  const symbol = (await screen.findByRole('link', { name: 'AAPL' })).closest('td') as HTMLElement
  expect(within(symbol).getByText(/ ago$/)).toBeInTheDocument()
})

it('goes back a page of the history when the last report of a later one is deleted', async () => {
  open({ reports: [3, 2, 1] })
  const history = within(await screen.findByRole('table', { name: 'Analyses' }))
  await waitFor(() => expect(history.getAllByRole('link', { name: 'AAPL' })).toHaveLength(2))
  await userEvent.click(screen.getByRole('button', { name: 'Next' }))
  await waitFor(() => expect(history.getAllByRole('link', { name: 'AAPL' })).toHaveLength(1))
  await userEvent.click(history.getByRole('button', { name: /actions/i }))
  await userEvent.click(await screen.findByRole('menuitem', { name: 'Delete' }))
  await userEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Delete analysis' }))
  await waitFor(() => expect(history.getAllByRole('link', { name: 'AAPL' })).toHaveLength(2))
  expect(screen.queryByText('No analyses yet')).not.toBeInTheDocument()
})

it('asks for no report on the live market while the selected world is not known', async () => {
  const retry = vi.fn()
  const { requests } = open({ selection: { available: false, worldId: null, error: new Error('offline'), retry } })
  await waitFor(() => expect(model()).toHaveTextContent('Model: Demo model (not an LLM)'))
  expect(screen.getByText('Your worlds could not be loaded.')).toBeInTheDocument()
  expect(analyze()).toBeDisabled()
  await userEvent.type(screen.getByLabelText(/^Symbol/), '{Enter}{Enter}')
  expect(requests()).toEqual([])
  await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(retry).toHaveBeenCalledTimes(1)
})
