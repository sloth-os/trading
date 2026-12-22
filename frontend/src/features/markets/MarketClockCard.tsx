/** Session state of the selected world's market: open or closed, and when that changes. */
import { Badge, Card, ErrorState, KeyValueList, RefreshFailed, SkeletonText, Time, type Tone } from '@/ui'

import type { MarketClock } from '../trade/types'
import { useMarketClock } from './api'

const STATES: Record<MarketClock['state'], { label: string; tone: Tone }> = {
  regular: { label: 'Open', tone: 'success' },
  pre: { label: 'Pre-market', tone: 'info' },
  post: { label: 'After hours', tone: 'info' },
  closed: { label: 'Closed', tone: 'neutral' },
}

export function MarketClockCard({ worldId, className }: { worldId: number | null; className?: string }) {
  const clock = useMarketClock(worldId)
  const data = clock.data
  const replay = data?.kind === 'replay'
  return (
    <Card title="Market clock" className={className} actions={data ? <Badge tone={STATES[data.state].tone}>{STATES[data.state].label}</Badge> : undefined}>
      {clock.isPending ? <SkeletonText lines={3} /> : null}
      {clock.error && !data ? <ErrorState error={clock.error} title="Could not load the market clock" onRetry={() => void clock.refetch()} compact /> : null}
      <RefreshFailed queries={[clock]} />
      {data ? (
        <KeyValueList
          items={[
            { label: replay ? 'Simulated time' : 'Now', value: <Time value={data.now_ts} world={replay} /> },
            { label: 'Last session', value: data.last_session ? <Time value={data.last_session} format="date" /> : '—' },
            { label: 'Next open', value: <Time value={data.next_open_ts} world={replay} /> },
            { label: 'Next close', value: <Time value={data.next_close_ts} world={replay} /> },
            { label: 'Calendar', value: data.calendar === 'XNYS' ? 'New York Stock Exchange' : data.calendar },
          ]}
        />
      ) : null}
    </Card>
  )
}
