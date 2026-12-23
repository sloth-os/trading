/** Markets: symbol search, market overview, the market clock and watchlists. */
import { useState } from 'react'
import { Link, useNavigate } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { formatPrice } from '@/lib/format'
import { Button, Card, Change, EmptyState, ErrorState, PageHeader, SearchIcon, Skeleton, SymbolInput } from '@/ui'

import type { Mover } from '../trade/types'
import { useOverview } from './api'
import { MarketClockCard } from './MarketClockCard'
import { WatchlistPanel } from './WatchlistPanel'

function MoverTile({ mover }: { mover: Mover }) {
  return (
    <Link to={`/markets/${encodeURIComponent(mover.symbol)}`} className="flex min-w-0 flex-col gap-0.5 rounded-lg border border-line bg-surface p-3 shadow-sm hover:bg-surface-2">
      <span className="truncate text-xs text-muted">{mover.name || mover.symbol}</span>
      <span className="flex flex-wrap items-baseline justify-between gap-x-2">
        <span className="tnum text-lg font-semibold text-fg">{formatPrice(mover.price)}</span>
        <Change value={mover.change_pct} kind="percent" className="text-xs" />
      </span>
      <span className="text-2xs text-subtle">{mover.symbol}</span>
    </Link>
  )
}

const TILE_GRID = 'grid grid-cols-2 gap-3 md:grid-cols-4'

function LoadingTiles({ count }: { count: number }) {
  return Array.from({ length: count }, (_, index) => <Skeleton key={index} className="h-20" />)
}

export function MarketsPage() {
  const { worldId, world, isReplay } = useSelection()
  const navigate = useNavigate()
  const [term, setTerm] = useState('')
  const overview = useOverview(worldId)
  useProvidePageContext({ page: 'Markets', worldId: worldId ?? undefined })

  const indices = overview.data?.indices ?? []
  const watched = overview.data?.watchlist ?? []
  const loading = overview.data?.loading ?? 0

  return (
    <>
      <PageHeader
        title="Markets"
        description={isReplay && world ? `Prices as of the simulated time of ${world.name}. Nothing after that moment is shown.` : 'Search instruments, follow watchlists and open a symbol to chart it.'}
        actions={
          <Button asChild>
            <Link to="/markets/screener">
              <SearchIcon size={14} />
              Screener
            </Link>
          </Button>
        }
      />
      <div className="mb-4 max-w-xl">
        <SymbolInput aria-label="Find a symbol" placeholder="Find a symbol or a company" controlSize="lg" value={term} onValueChange={setTerm} worldId={worldId} clearOnSelect onSelect={(hit) => navigate(`/markets/${encodeURIComponent(hit.symbol)}`)} />
      </div>
      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_20rem]">
        <div className="flex min-w-0 flex-col gap-4">
          <Card title="Market overview" description="Indices, broad funds and Bitcoin as of this world's clock.">
            {overview.isPending ? (
              <div className={TILE_GRID}>
                <LoadingTiles count={4} />
              </div>
            ) : overview.error ? (
              <ErrorState error={overview.error} title="Could not load the market overview" onRetry={() => void overview.refetch()} compact />
            ) : indices.length === 0 && watched.length === 0 && loading === 0 ? (
              <EmptyState compact title="No overview data yet" description="Index prices appear once the market data source has delivered them. Search for a symbol above to open its chart." />
            ) : (
              <div className="flex flex-col gap-4">
                {loading > 0 ? (
                  <p role="status" className="text-sm text-muted">
                    Prices are being loaded for the first time. {loading === 1 ? 'One is' : `${loading} are`} still to come.
                  </p>
                ) : null}
                {indices.length > 0 || loading > 0 ? (
                  <div className={TILE_GRID}>
                    {indices.map((mover) => (
                      <MoverTile key={mover.symbol} mover={mover} />
                    ))}
                    {/* A price that only lacks its change has a tile already. */}
                    {indices.length === 0 ? <LoadingTiles count={Math.min(loading, 8)} /> : null}
                  </div>
                ) : null}
                {watched.length > 0 ? (
                  <div>
                    <h3 className="mb-2 text-xs font-semibold text-muted">From your watchlists</h3>
                    <div className={TILE_GRID}>
                      {watched.slice(0, 8).map((mover) => (
                        <MoverTile key={mover.symbol} mover={mover} />
                      ))}
                    </div>
                  </div>
                ) : null}
              </div>
            )}
          </Card>
          <WatchlistPanel worldId={worldId} />
        </div>
        <MarketClockCard worldId={worldId} />
      </div>
    </>
  )
}
