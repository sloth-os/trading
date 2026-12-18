/**
 * The copilot docked beside a page. It receives what the page is about (symbol, strategy) and keeps its
 * own conversation while the user moves between pages.
 */
import { Link } from 'react-router'

import type { SidePanelProps } from '@/app/feature'
import { usePageContext } from '@/app/pageContext'
import { useLocalSetting, useUser } from '@/lib/hooks'
import { Button, ExternalLinkIcon, PlusIcon, Select } from '@/ui'

import { useThreads } from './api'
import { Conversation } from './Conversation'

export function CopilotPanel(_props: SidePanelProps) {
  const user = useUser()
  const page = usePageContext()
  const [threadId, setThreadId] = useLocalSetting<number | null>('copilot.panelThread', null, { userId: user?.id, validate: (value): value is number => typeof value === 'number' && Number.isInteger(value) && value > 0 })
  const threads = useThreads(false)
  const items = threads.data?.items ?? []
  // A stored id of a conversation that no longer exists starts a new one.
  const known = threadId !== null && (threads.isPending || items.some((thread) => thread.id === threadId))
  const current = known ? threadId : null

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-2 border-b border-line px-3 py-2">
        <Select
          aria-label="Conversation"
          controlSize="sm"
          className="min-w-0 flex-1"
          value={current === null ? '' : String(current)}
          onValueChange={(value) => setThreadId(value === '' ? null : Number(value))}
          options={[{ value: '', label: 'New conversation' }, ...items.map((thread) => ({ value: String(thread.id), label: thread.title.trim() || `Conversation ${thread.id}` }))]}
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
      <Conversation compact threadId={current} onThreadCreated={setThreadId} page={{ name: page.page, symbol: page.symbol, strategyId: page.strategyId }} />
    </div>
  )
}
