import { describe, expect, it } from 'vitest'

import { makeAccount } from '../trade/testing'
import type { EquityPoint } from '../trade/types'
import { dayChange } from './DashboardPage'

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
