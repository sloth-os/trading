import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { makeAccount, makeWorld, mockApi } from '@/features/trade/testing'
import { renderRoutes } from '@/test/render'

import { DeployDialog } from './DeployDialog'

afterEach(() => vi.unstubAllGlobals())

it('sends only the parameters of the strategy that is deployed', async () => {
  const strategy = (id: number, name: string, param: string) => ({ id, name, description: '', archived: false, current_version: 1, tags: [], created_at: '2026-03-01T09:00:00Z', updated_at: '2026-03-01T09:00:00Z', spec: { name, universe: ['AAPL'], params: { [param]: { value: 10, type: 'int' } } } })
  const strategies = [strategy(1, 'Trend', 'fast'), strategy(2, 'Reversion', 'lookback')]
  const calls = mockApi((call) => {
    if (call.path === '/accounts') return { body: [makeAccount()] }
    if (call.path === '/worlds') return { body: [] }
    if (call.path === '/strategies') return { body: { items: strategies, next_cursor: null } }
    const id = Number(/^\/strategies\/(\d+)/.exec(call.path)?.[1])
    if (id && call.path.endsWith('/versions')) return { body: { items: [], next_cursor: null } }
    if (id) return { body: strategies[id - 1] }
    if (call.path === '/deployments') return { status: 201, body: { id: 9 } }
    return undefined
  })
  const onDeployed = vi.fn()
  renderRoutes([{ path: '/', element: <DeployDialog open onOpenChange={() => {}} initial={{ strategyId: 1, version: null }} accountId={12} onDeployed={onDeployed} /> }])
  const user = userEvent.setup()
  await user.type(await screen.findByLabelText('fast'), '7')
  await user.selectOptions(screen.getByLabelText(/^Strategy/), '2')
  await user.type(await screen.findByLabelText('lookback'), '20')
  expect(screen.queryByLabelText('fast')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Deploy bot' }))
  await waitFor(() => expect(onDeployed).toHaveBeenCalled())
  const sent = calls.filter((call) => call.method === 'POST' && call.path === '/deployments').map((call) => call.body as { strategy_id: number; params: object })
  expect(sent).toHaveLength(1)
  expect(sent[0]?.strategy_id).toBe(2)
  expect(sent[0]?.params).toEqual({ lookback: 20 })
})

it('keeps what was typed when Escape is pressed', async () => {
  mockApi(() => ({ body: { items: [], next_cursor: null } }))
  const onOpenChange = vi.fn()
  renderRoutes([{ path: '/', element: <DeployDialog open onOpenChange={onOpenChange} accountId={12} onDeployed={vi.fn()} /> }])
  const user = userEvent.setup()
  await user.type(await screen.findByLabelText(/^Symbols/), 'AAPL')
  await user.keyboard('{Escape}')
  expect(onOpenChange).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(onOpenChange).toHaveBeenCalledWith(false)
})

it('shows a refusal that would appear below the part in view, and names instruments of a generated market', async () => {
  const strategy = { id: 1, name: 'Trend', description: '', archived: false, current_version: 1, tags: [], created_at: '2026-03-01T09:00:00Z', updated_at: '2026-03-01T09:00:00Z', spec: { name: 'Trend', universe: ['AAPL'] } }
  mockApi((call) => {
    if (call.path === '/accounts') return { body: { items: [makeAccount({ world_id: 2, world_kind: 'replay' })], next_cursor: null } }
    if (call.path === '/worlds') return { body: { items: [makeWorld()], next_cursor: null } }
    if (call.path === '/strategies') return { body: { items: [strategy], next_cursor: null } }
    if (call.path === '/strategies/1') return { body: strategy }
    if (call.path === '/deployments') return { status: 422, body: { error: { code: 'unknown_symbol', message: "This account's world has no data for: AAPL" } } }
    return { body: { items: [], next_cursor: null } }
  })
  const reveal = vi.spyOn(Element.prototype, 'scrollIntoView')
  renderRoutes([{ path: '/', element: <DeployDialog open onOpenChange={() => {}} initial={{ strategyId: 1, version: null }} accountId={12} onDeployed={vi.fn()} /> }])
  const user = userEvent.setup()
  const deploy = screen.getByRole('button', { name: 'Deploy bot' })
  await waitFor(() => expect(deploy).toBeEnabled())
  await user.click(deploy)
  expect(await screen.findByText(/has no data for: AAPL/)).toBeVisible()
  expect(screen.getByText(/instruments of its own, such as SYN-ALFA/)).toBeVisible()
  expect(reveal.mock.contexts).toContain(screen.getByRole('alert'))
})
