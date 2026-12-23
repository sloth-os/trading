import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { StaticSelectionProvider } from '@/app/selection'
import { renderRoutes } from '@/test/render'

import { makeAccount, mockApi } from '../trade/testing'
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
