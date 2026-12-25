/**
 * Markets > Screener: filter and rank a universe of symbols with the strategy language, as of the selected
 * world. The screen that ran last is the page address, so it survives a reload and can be shared.
 */
import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { Button, Callout, Card, ErrorState, InfoIcon, PageHeader, SkeletonText } from '@/ui'

import { languageOf, useReference } from '../strategies/api'
import { SuggestionsProvider } from '../strategies/ExpressionInput'
import { ReferenceDrawer } from '../strategies/ReferenceDrawer'
import { buildSuggestions } from '../strategies/spec'
import { useScreen, useWatchlists } from './api'
import { EMPTY_SCREEN, EXAMPLES, fromSearchParams, toRequest, toSearchParams, type Screen } from './screen'
import { ScreenForm } from './ScreenForm'
import { ScreenResults } from './ScreenResults'

export function ScreenerPage() {
  const { worldId, world, isReplay } = useSelection()
  const [searchParams, setSearchParams] = useSearchParams()
  const address = searchParams.toString()
  const applied = useMemo(() => fromSearchParams(new URLSearchParams(address)), [address])
  const [draft, setDraft] = useState<Screen>(applied ?? EMPTY_SCREEN)
  // Back, forward and a followed link show the screen they belong to.
  useEffect(() => {
    if (applied) setDraft(applied)
  }, [applied])

  const request = useMemo(() => (applied && worldId !== null ? toRequest(applied, worldId) : null), [applied, worldId])
  const query = useScreen(request)
  const result = query.data
  const watchlists = useWatchlists()
  const reference = useReference()
  const suggestions = useMemo(() => buildSuggestions(languageOf(reference.data), {}), [reference.data])
  const [showReference, setShowReference] = useState(false)
  useProvidePageContext({ page: 'Screener', worldId: worldId ?? undefined })

  const run = (screen: Screen) => {
    const next = toSearchParams(screen)
    if (next.toString() === address) void query.refetch()
    else setSearchParams(next)
  }
  const outdated = isReplay && result && world?.now_ts ? Date.parse(world.now_ts) > Date.parse(result.as_of_ts) : false

  return (
    <SuggestionsProvider value={suggestions}>
      <PageHeader
        title="Screener"
        eyebrow={
          <Link to="/markets" className="hover:underline">
            Markets
          </Link>
        }
        description={isReplay && world ? `Finds symbols as of the simulated time of ${world.name}. Nothing after that moment is used.` : 'Finds symbols by a condition and orders them, using daily bars.'}
        actions={
          <Button leftIcon={<InfoIcon size={14} />} onClick={() => setShowReference(true)}>
            Expression reference
          </Button>
        }
      />
      <div className="flex min-w-0 flex-col gap-4">
        <section aria-label="Examples" className="grid gap-3 sm:grid-cols-2 page-xl:grid-cols-4">
          {EXAMPLES.map((example) => (
            <button
              key={example.id}
              type="button"
              disabled={worldId === null}
              onClick={() => {
                const next = { ...draft, ...example.screen }
                setDraft(next)
                run(next)
              }}
              className="flex min-w-0 flex-col gap-1 rounded-lg border border-line bg-surface p-3 text-left shadow-sm hover:bg-surface-2 disabled:opacity-60"
            >
              <span className="text-sm font-medium text-fg">{example.title}</span>
              <span className="text-xs text-muted">{example.description}</span>
            </button>
          ))}
        </section>
        <ScreenForm
          screen={draft}
          onChange={setDraft}
          onRun={() => run(draft)}
          running={query.isFetching && !result?.loading}
          disabled={worldId === null}
          watchlists={watchlists.data ?? []}
          synthetic={world?.data_mode === 'synthetic'}
          reports={result?.expressions ?? []}
        />
        {outdated ? (
          <Callout tone="warning" title="The simulated clock has moved on since this screen ran">
            <span className="flex flex-wrap items-center gap-3">
              The result below belongs to an earlier moment.
              <Button size="sm" loading={query.isFetching} onClick={() => void query.refetch()}>
                Run again
              </Button>
            </span>
          </Callout>
        ) : null}
        {request === null ? (
          <p className="text-sm text-muted">Pick an example above, or write a filter or a rank and run the screen.</p>
        ) : result ? (
          <>
            {query.error ? <ErrorState compact error={query.error} title="Could not refresh the result" onRetry={() => void query.refetch()} /> : null}
            <ScreenResults result={result} refreshing={query.isFetching && result.loading === 0} />
          </>
        ) : query.error ? (
          <ErrorState error={query.error} title="Could not run the screen" onRetry={() => void query.refetch()} />
        ) : (
          <Card title="Result">
            <div role="status" aria-label="Running the screen">
              <SkeletonText lines={6} />
            </div>
          </Card>
        )}
      </div>
      <ReferenceDrawer open={showReference} onOpenChange={setShowReference} />
    </SuggestionsProvider>
  )
}
