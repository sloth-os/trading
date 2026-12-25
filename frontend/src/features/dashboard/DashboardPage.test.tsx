import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { StaticSelectionProvider, type SelectionValue } from '@/app/selection'
import { createTestQueryClient, renderRoutes } from '@/test/render'

import { makeAccount, makeOrder, makePosition, mockApi } from '../trade/testing'
import type { EquityPoint } from '../trade/types'
import { DashboardPage, dayChange } from './DashboardPage'

const close = (day: string, equity: number, netFlow = 0): EquityPoint => ({ ts: `${day}T21:00:00Z`, kind: 'eod', equity, cash: equity, long_value: 0, short_value: 0, net_flow: netFlow })
const curve = [close('2026-03-02', 100_000), close('2026-03-03', 100_400)]

describe('dayChange', () => {
  it('measures the current equity against the previous close during the day', () => {
    const account = makeAccount({ equity: '100150.00', world_now_ts: '2026-03-04T15:00:00Z' })
    const change = dayChange(account, curve)
    expect(change?.amount).toBeCloseTo(-250)
    expect(change?.ratio).toBeCloseTo(-250 / 100_400)
  })

  it('measures against the close before once the day itself has closed', () => {
    const account = makeAccount({ equity: '100400.00', world_now_ts: '2026-03-03T22:00:00Z' })
    expect(dayChange(account, curve)?.amount).toBeCloseTo(400)
  })

  it('keeps the change of the day until the day ends at the exchange, not in UTC', () => {
    // 20:00 in New York; the date in UTC is already the next one.
    const evening = makeAccount({ equity: '100400.00', world_now_ts: '2026-03-04T01:00:00Z' })
    expect(dayChange(evening, curve)?.amount).toBeCloseTo(400)
    const nextMorning = makeAccount({ equity: '100400.00', world_now_ts: '2026-03-04T13:00:00Z' })
    expect(dayChange(nextMorning, curve)?.amount).toBeCloseTo(0)
  })

  it('does not count cash paid in or out as a gain or loss', () => {
    // 50,000 paid in after the last close, another 1,000 on an earlier day.
    const flows = [close('2026-03-02', 100_000), close('2026-03-03', 101_400, 1_000)]
    const during = makeAccount({ equity: '151500.00', starting_cash: '100000.00', net_deposits: '151000.00', world_now_ts: '2026-03-04T15:00:00Z' })
    expect(dayChange(during, flows)?.amount).toBeCloseTo(100)
    const after = makeAccount({ equity: '151400.00', starting_cash: '100000.00', net_deposits: '151000.00', world_now_ts: '2026-03-03T22:00:00Z' })
    expect(dayChange(after, flows)?.amount).toBeCloseTo(400)
  })

  it('has nothing to compare with before the first close', () => {
    expect(dayChange(makeAccount(), [])).toBeNull()
    expect(dayChange(undefined, curve)).toBeNull()
  })
})

describe('range of the equity curve', () => {
  afterEach(() => vi.unstubAllGlobals())

  function show(closes: number, isReplay = false) {
    const asked: (string | null)[] = []
    mockApi((call) => {
      if (call.path !== '/accounts/12/equity') return undefined
      const range = call.query.get('range')
      asked.push(range)
      return { body: { account_id: 12, range, points: Array.from({ length: closes }, (_, day) => close(`2026-03-0${day + 1}`, 100_000)) } }
    })
    renderRoutes([
      {
        path: '/',
        element: (
          <StaticSelectionProvider value={{ available: true, worldId: 1, accountId: 12, isReplay }}>
            <DashboardPage />
          </StaticSelectionProvider>
        ),
      },
    ])
    return asked
  }

  it.each([
    { of: 'a new account: the week, with its points of today', closes: 1, isReplay: false, range: '1w' },
    { of: 'an account with a history', closes: 5, isReplay: false, range: '3m' },
    { of: 'a replay, which has closes only', closes: 1, isReplay: true, range: '3m' },
  ])('fits $of', async ({ closes, isReplay, range }) => {
    const asked = show(closes, isReplay)
    await waitFor(() => expect(asked).toEqual(['all', range]))
  })

  it('is what the user chooses', async () => {
    const asked = show(1)
    await waitFor(() => expect(asked).toEqual(['all', '1w']))
    await userEvent.click(screen.getByRole('radio', { name: /1Y|1 year/ }))
    await waitFor(() => expect(asked).toEqual(['all', '1w', '1y']))
  })
})

describe('without an account', () => {
  afterEach(() => vi.unstubAllGlobals())

  function show(selection: Partial<SelectionValue>) {
    const calls = mockApi(() => undefined)
    renderRoutes([
      {
        path: '/',
        element: (
          <StaticSelectionProvider value={{ available: true, ...selection }}>
            <DashboardPage />
          </StaticSelectionProvider>
        ),
      },
    ])
    return calls
  }

  it('says that the accounts could not be loaded instead of "create one", and asks again on request', async () => {
    const retry = vi.fn()
    show({ error: new Error('The server is busy.'), retry })
    expect((await screen.findByText('Could not load your accounts')).closest('[role=alert]')).toHaveTextContent('The server is busy.')
    expect(screen.queryByText('Welcome to SlothQuant')).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Create an account' })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(retry).toHaveBeenCalledOnce()
  })

  it('shows placeholders, not empty lists, while the accounts are on their way', async () => {
    const calls = show({ loading: true })
    for (const name of ['Positions', 'Open orders', 'Recent fills']) expect(within(await screen.findByRole('table', { name })).getAllByTestId('skeleton-row').length).toBeGreaterThan(0)
    expect(screen.queryByText(/^(No open positions|No working orders|No fills yet|No equity history yet|Welcome to SlothQuant)$/)).not.toBeInTheDocument()
    expect(calls.filter((call) => /^\/accounts\/\d/.test(call.path))).toEqual([])
  })

  it('leads a new user to the first one', async () => {
    show({ worldId: 1 })
    expect(await screen.findByText('Welcome to SlothQuant')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Create an account' })).toHaveAttribute('href', '/simulator/accounts')
  })
})

describe('the positions and open orders', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('can be closed and canceled while the account takes orders, not while it stands still', async () => {
    let still = true
    mockApi((call) => {
      if (call.path === '/accounts/12/positions') return { body: [makePosition()] }
      if (call.path === '/accounts/12/orders') return { body: { items: [makeOrder()], next_cursor: null } }
      if (call.path === '/accounts/12') return { body: makeAccount({ standstill: still ? { kind: 'real', current: 'generated', as_of_ts: null, message: 'The account trades at real prices.' } : null }) }
      return undefined
    })
    const queryClient = createTestQueryClient()
    const page = (
      <StaticSelectionProvider value={{ available: true, worldId: 1, accountId: 12 }}>
        <DashboardPage />
      </StaticSelectionProvider>
    )
    renderRoutes([{ path: '/', element: page }], { queryClient })
    const user = userEvent.setup()
    const orders = within(await screen.findByRole('table', { name: 'Open orders' }))
    /** What the menu of the order offers. */
    const offered = async () => {
      await user.click(await orders.findByRole('button', { name: /^Actions: order 345/ }))
      const items = (await screen.findAllByRole('menuitem')).map((item) => item.textContent)
      await user.keyboard('{Escape}')
      return items
    }
    expect(await screen.findByText('The account trades at real prices.')).toBeInTheDocument()
    expect(await offered()).toEqual(['Details and timeline'])
    expect(screen.queryByRole('button', { name: 'Close AAPL position' })).not.toBeInTheDocument()
    still = false
    await queryClient.invalidateQueries()
    expect(await screen.findByRole('button', { name: 'Close AAPL position' })).toBeInTheDocument()
    expect(await offered()).toEqual(['Details and timeline', 'Replace', 'Cancel order'])
  })
})

describe('the card of agents and bots', () => {
  afterEach(() => vi.unstubAllGlobals())

  async function card(automation: { kind: string; ref_id: string } | null, named: Record<string, string> = {}) {
    mockApi((call) => {
      if (call.path === '/accounts/12') return { body: makeAccount({ automation }) }
      return named[call.path] ? { body: { name: named[call.path], status: 'active' } } : undefined
    })
    renderRoutes([
      {
        path: '/',
        element: (
          <StaticSelectionProvider value={{ available: true, worldId: 1, accountId: 12 }}>
            <DashboardPage />
          </StaticSelectionProvider>
        ),
      },
    ])
    const heading = await screen.findByRole('heading', { name: 'Agents and bots' })
    return heading.closest('section') as HTMLElement
  }

  it.each([
    { kind: 'bot', path: '/deployments/3', page: '/bots/3' },
    { kind: 'agent', path: '/agents/3', page: '/ai/agents/3' },
  ])('names the $kind that trades the account, and leads to its page', async ({ kind, path, page }) => {
    const section = await card({ kind, ref_id: '3' }, { [path]: 'Night owl' })
    expect(await within(section).findByRole('link', { name: 'Night owl' })).toHaveAttribute('href', page)
    expect(section).toHaveTextContent(`This account is traded by the ${kind} Night owl.`)
  })

  it('leads to the page of a bot whose name cannot be read', async () => {
    const section = await card({ kind: 'bot', ref_id: '3' })
    expect(await within(section).findByRole('link', { name: 'bot 3' })).toHaveAttribute('href', '/bots/3')
  })

  it('promises no list of orders that it does not have', async () => {
    const section = await card(null)
    expect(section).toHaveTextContent('No agent or bot trades this account.')
    expect(section).not.toHaveTextContent(/listed here/)
  })
})
