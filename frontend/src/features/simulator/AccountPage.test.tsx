import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { apiError, makeAccount, makeCompetition, makeFill, makeOrder, makeOrderDetail, makePosition, makeWorld, mockApi } from '../trade/testing'
import type { AccountDetail } from '../trade/types'
import { AccountPage } from './AccountPage'
import { AccountsPage } from './AccountsPage'
import { CompetitionPage } from './CompetitionPage'

afterEach(() => vi.unstubAllGlobals())

const ROUTES = [
  { path: '/simulator/accounts', element: <AccountsPage /> },
  { path: '/simulator/accounts/:accountId', element: <AccountPage /> },
  { path: '/simulator/competitions/:competitionId', element: <CompetitionPage /> },
]

const CLOSED = makeAccount({ status: 'closed', name: 'Spring cup', world_id: 2, world_kind: 'replay', competition_id: 5 })

function server(account: AccountDetail = CLOSED) {
  const page = (items: unknown[]) => ({ body: { items, next_cursor: null } })
  return mockApi((call) => {
    if (call.path === '/accounts') return page(call.query.get('include_closed') === 'true' ? [account] : [])
    if (call.path === '/worlds') return page([makeWorld()])
    if (call.path === '/worlds/2') return { body: makeWorld({ status: 'finished', can_control: false, competition_id: 5 }) }
    if (call.path === '/accounts/12') return { body: account }
    if (call.path === '/accounts/12/positions') return { body: [makePosition()] }
    // A working order cannot be left in a closed account; if one is, nothing may be offered for it either.
    if (call.path === '/accounts/12/orders') return page([makeOrder()])
    if (call.path === '/accounts/12/orders/345') return { body: makeOrderDetail() }
    if (call.path === '/accounts/12/fills') return page([makeFill()])
    if (call.path === '/competitions/5') return { body: makeCompetition({ state: 'finished' }) }
    if (call.path.startsWith('/accounts/')) return apiError(404, 'not_found', 'No such account.')
    return undefined
  })
}

it('shows what a closed account did and offers nothing the server refuses', async () => {
  server()
  renderRoutes(ROUTES, { path: '/simulator/accounts/12' })
  const user = userEvent.setup()
  expect(await screen.findByRole('heading', { name: 'Spring cup' })).toBeInTheDocument()
  expect(screen.getByText(/takes no more orders/)).toBeInTheDocument()
  expect(await screen.findByRole('link', { name: 'AAPL' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /Close AAPL|Trade/ })).not.toBeInTheDocument()
  expect(screen.queryByText('Buying power')).not.toBeInTheDocument()

  await user.click(screen.getByRole('tab', { name: 'Orders' }))
  const orders = await screen.findByRole('table', { name: 'Orders' })
  expect(await within(orders).findByText('Working')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Cancel all' })).not.toBeInTheDocument()
  await user.click(within(orders).getByRole('button', { name: /Actions/ }))
  expect((await screen.findAllByRole('menuitem')).map((item) => item.textContent)).toEqual(['Details and timeline'])
  await user.click(screen.getByRole('menuitem'))
  const drawer = await screen.findByRole('dialog', { name: 'Order #345' })
  expect(await within(drawer).findByText('Status timeline')).toBeInTheDocument()
  expect(within(drawer).queryByRole('button', { name: /Replace|Cancel/ })).not.toBeInTheDocument()
})

it('is reached from the list of closed accounts and from the page of a competition that is over', async () => {
  server()
  const list = renderRoutes(ROUTES, { path: '/simulator/accounts' })
  const user = userEvent.setup()
  await user.click(await screen.findByRole('checkbox', { name: 'Show closed' }))
  expect(await screen.findByRole('link', { name: 'Spring cup' })).toHaveAttribute('href', '/simulator/accounts/12')
  list.unmount()

  renderRoutes(ROUTES, { path: '/simulator/competitions/5' })
  await user.click(await screen.findByRole('link', { name: 'Your orders and performance' }))
  expect(await screen.findByText(/This account is closed/)).toBeInTheDocument()
})

it('leads to trading while the account is open', async () => {
  server(makeAccount())
  renderRoutes(ROUTES, { path: '/simulator/accounts/12' })
  expect(await screen.findByRole('button', { name: 'Trade' })).toBeInTheDocument()
  expect(screen.queryByText(/This account is closed/)).not.toBeInTheDocument()
})

it('says so when the account is gone', async () => {
  server()
  renderRoutes(ROUTES, { path: '/simulator/accounts/99' })
  expect(await screen.findByText('This account does not exist')).toBeInTheDocument()
})
