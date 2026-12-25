/**
 * The copilot docked beside a page. It receives what the page is about (symbol, strategy) and keeps its
 * own conversation while the user moves between pages.
 */
import { useEffect } from 'react'
import { Link } from 'react-router'

import type { SidePanelProps } from '@/app/feature'
import { usePageContext } from '@/app/pageContext'
import { isApiError } from '@/lib/api'
import { useLocalSetting, useUser } from '@/lib/hooks'
import { Button, ExternalLinkIcon, PlusIcon, Select } from '@/ui'

import { useThread, useThreads } from './api'
import { Conversation } from './Conversation'
import { draftKey, moveDraft, readDraft, settingsOf } from './drafts'

const OLDER = 'older'

export function CopilotPanel(_props: SidePanelProps) {
  const user = useUser()
  const page = usePageContext()
  const [threadId, setThreadId] = useLocalSetting<number | null>('copilot.panelThread', null, { userId: user.id, validate: (value): value is number => typeof value === 'number' && Number.isInteger(value) && value > 0 })
  const threads = useThreads(false)
  const items = threads.data?.items ?? []
  const thread = useThread(threadId)
  // Where the stored conversation was deleted a new one starts, with what was written and not sent.
  const gone = isApiError(thread.error) && thread.error.status === 404
  const settings = thread.data ? settingsOf(thread.data) : null
  useEffect(() => {
    if (!gone) return
    const written = draftKey(user.id, threadId)
    moveDraft(written, draftKey(user.id, null), readDraft(written).text, settings)
    setThreadId(null)
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- once, when it is known
  }, [gone])
  const current = gone ? null : threadId
  const listed = items.some((item) => item.id === current)
  const named = (item: { id: number; title: string }) => ({ value: String(item.id), label: item.title.trim() || `Conversation ${item.id}` })

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-2 border-b border-line px-3 py-2">
        <Select
          aria-label="Conversation"
          controlSize="sm"
          className="min-w-0 flex-1"
          value={current === null ? '' : String(current)}
          onValueChange={(value) => (value === OLDER ? void threads.fetchNextPage() : setThreadId(value === '' ? null : Number(value)))}
          options={[
            { value: '', label: 'New conversation' },
            // An older conversation than the listed ones, or an archived one.
            ...(current !== null && !listed ? [named(thread.data ?? { id: current, title: '' })] : []),
            ...items.map(named),
            ...(threads.hasNextPage ? [{ value: OLDER, label: threads.isFetchingNextPage ? 'Loading…' : 'Show older ones', disabled: threads.isFetchingNextPage }] : []),
          ]}
        />
        <Button size="sm" variant="ghost" aria-label="New conversation" onClick={() => setThreadId(null)} disabled={current === null}>
          <PlusIcon size={14} />
        </Button>
        <Button size="sm" variant="ghost" asChild>
          <Link to={current === null ? '/ai/copilot' : `/ai/copilot/${current}`} aria-label="Open the copilot page">
            <ExternalLinkIcon size={14} />
          </Link>
        </Button>
      </div>
      <Conversation compact threadId={current} onThreadCreated={setThreadId} onThreadGone={() => setThreadId(null)} page={{ name: page.page, symbol: page.symbol, strategyId: page.strategyId }} />
    </div>
  )
}
