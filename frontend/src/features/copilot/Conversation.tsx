/**
 * One copilot conversation: the stored history, the live turn, the context the model receives and the
 * composer. Used by the full page and by the docked panel. A conversation without a thread creates one
 * with the first message.
 */
import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { Link } from 'react-router'

import { useSelection } from '@/app/selection'
import { counted, formatNumber } from '@/lib/format'
import { errorMessage, isApiError } from '@/lib/api'
import { cn } from '@/lib/cn'
import { announce } from '@/lib/mutations'
import { Badge, Button, Callout, CloseIcon, Dialog, ErrorState, IconButton, RefreshFailed, SettingsIcon, SkeletonText, SparklesIcon, Spinner, Switch, Textarea, useToast } from '@/ui'

import { useProviders } from '../providers/api'
import { DEMO_LABEL, ProviderPicker, providerLabel, resolveDefaultProvider, type ProviderChoice } from '../providers/ProviderPicker'
import { createThread, threadKeys, useProposals, useThread, useThreadMutations, type Proposal, type ThreadContext, type TradePermission } from './api'
import { historyEntries, isTurnActive, stageLabel } from './stream'
import { TurnView } from './TurnView'
import { useCopilotTurn } from './useCopilotTurn'

export const MAX_MESSAGE_CHARS = 8000

export interface ConversationProps {
  threadId: number | null
  /** Called when the first message created the thread. */
  onThreadCreated: (threadId: number) => void
  /** What the page beside a docked panel is about. */
  page?: { name?: string; symbol?: string; strategyId?: number }
  compact?: boolean
  className?: string
}

interface Draft {
  choice: ProviderChoice
  permission: TradePermission
}

const NEW_DRAFT: Draft = { choice: { providerId: null, model: '' }, permission: 'propose' }

function Chip({ label, value, onRemove }: { label: string; value: string; onRemove?: () => void }) {
  return (
    <span className="inline-flex max-w-full items-center gap-1 rounded-full border border-line bg-surface-2 py-0.5 pr-1 pl-2 text-xs">
      <span className="text-muted">{label}</span>
      <span className="truncate font-medium">{value}</span>
      {onRemove ? (
        <button type="button" onClick={onRemove} aria-label={`Remove ${label.toLowerCase()} ${value} from the context`} className="rounded-full p-0.5 text-muted hover:bg-surface-3 hover:text-fg">
          <CloseIcon size={12} />
        </button>
      ) : (
        <span className="w-1" />
      )}
    </span>
  )
}

/** Mounted only while open, so it always starts from the current settings. */
function SettingsDialog({ onOpenChange, draft, onSave, saving }: { onOpenChange: (open: boolean) => void; draft: Draft; onSave: (draft: Draft) => void; saving: boolean }) {
  const [value, setValue] = useState(draft)
  return (
    <Dialog
      open
      onOpenChange={onOpenChange}
      title="Conversation settings"
      description="Which model answers in this conversation and whether it may propose trades."
      footer={
        <>
          <Button onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button variant="primary" loading={saving} onClick={() => onSave(value)}>
            Save
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <ProviderPicker compact value={value.choice} onChange={(choice) => setValue({ ...value, choice })} />
        <Switch
          label="Allow trade proposals"
          description="The copilot can prepare orders as proposals. Nothing is traded until you approve a proposal; it can never place an order by itself."
          checked={value.permission === 'propose'}
          onCheckedChange={(checked) => setValue({ ...value, permission: checked ? 'propose' : 'none' })}
        />
      </div>
    </Dialog>
  )
}

export function Conversation({ threadId: openThreadId, onThreadCreated, page, compact = false, className }: ConversationProps) {
  /**
   * The thread this component created with the first message. The parent learns about it through
   * `onThreadCreated` and passes it back as `threadId` a little later (a navigation); until then the
   * conversation already belongs to it, so the turn that is starting is not mistaken for another thread's.
   */
  const [adopted, setAdopted] = useState<number | null>(null)
  const threadId = openThreadId ?? adopted
  useEffect(() => {
    if (openThreadId !== null && adopted !== null) setAdopted(null)
  }, [openThreadId, adopted])
  const queryClient = useQueryClient()
  const toast = useToast()
  const selection = useSelection()
  const thread = useThread(threadId)
  const providers = useProviders()
  const { update } = useThreadMutations()
  const turn = useCopilotTurn()
  const proposals = useProposals({ status: 'all', limit: 100 }, threadId !== null)
  const [text, setText] = useState('')
  const [draft, setDraft] = useState<Draft>(NEW_DRAFT)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  /** The last stored message when the live turn started: the history is shown up to here until it catches up. */
  const [baseSeq, setBaseSeq] = useState<number | null>(null)
  const [dismissed, setDismissed] = useState<{ symbol?: string; strategyId?: number }>({})
  const scroller = useRef<HTMLDivElement | null>(null)
  const content = useRef<HTMLDivElement | null>(null)
  /** Whether the end stays in view, and where the reader was last: only a reader scrolls up. */
  const stick = useRef(true)
  const lastTop = useRef(0)

  const active = isTurnActive(turn.state)
  const liveHere = turn.pending !== null && turn.pending.threadId === threadId

  // Another conversation was opened: its live turn (if any) belongs to the previous one.
  const { reset } = turn
  const pendingThread = turn.pending?.threadId ?? null
  useEffect(() => {
    if (pendingThread !== null && pendingThread !== threadId) reset()
    setFailure(null)
    setDismissed({})
  }, [threadId, pendingThread, reset])

  const detail = thread.data
  const messages = detail?.messages
  const lastSeq = useMemo(() => (messages ?? []).reduce((max, message) => Math.max(max, message.seq), 0), [messages])
  // The history replaces the live turn only when it was reloaded after the end and holds an answer: a history
  // with just the user's message (loaded mid-turn, or a turn that failed early) must not hide the live turn.
  const caughtUp = !liveHere || (!active && turn.settled && baseSeq !== null && (messages ?? []).some((message) => message.role !== 'user' && message.seq > baseSeq))
  const entries = useMemo(() => historyEntries((messages ?? []).filter((message) => caughtUp || baseSeq === null || message.seq <= baseSeq)), [messages, caughtUp, baseSeq])
  const showLive = liveHere && !caughtUp

  const proposalMap = useMemo(() => {
    const map = new Map<number, Proposal>()
    for (const proposal of proposals.data?.items ?? []) map.set(proposal.id, proposal)
    return map
  }, [proposals.data])

  const stored: Draft = detail ? { choice: { providerId: detail.provider_id, model: detail.model }, permission: detail.trade_permission } : draft
  const providerList = providers.data ?? []
  const answering = turn.state.provider && showLive ? turn.state.provider : (() => {
    const chosen = stored.choice.providerId === null ? resolveDefaultProvider(providerList) : providerList.find((provider) => provider.id === stored.choice.providerId)
    return chosen ? { id: chosen.id, name: providerLabel(chosen), demo: chosen.demo } : null
  })()

  const symbol = page?.symbol ?? detail?.context.symbol ?? undefined
  const strategyId = page?.strategyId ?? detail?.context.strategy_id ?? undefined
  // World and account come from one source: an account of the thread's earlier world is not the user's current one.
  const place = selection.available && !selection.loading ? { world_id: selection.worldId, account_id: selection.accountId } : detail?.context
  const context: ThreadContext = {
    world_id: place?.world_id ?? 1,
    account_id: place?.account_id ?? null,
    symbol: symbol && dismissed.symbol !== symbol ? symbol : null,
    strategy_id: strategyId !== undefined && dismissed.strategyId !== strategyId ? strategyId : null,
  }

  // Whatever changes the height: an answer, a trade proposal that is loaded after it, another size of the window.
  useEffect(() => {
    const [outer, inner] = [scroller.current, content.current]
    if (!outer || !inner) return
    const observer = new ResizeObserver(() => {
      if (stick.current) outer.scrollTop = outer.scrollHeight
    })
    observer.observe(outer)
    observer.observe(inner)
    return () => observer.disconnect()
  }, [])

  const archived = detail?.archived === true
  const tooLong = text.length > MAX_MESSAGE_CHARS
  // Until the selection is known, a message would go to the live market without an account.
  const busy = active || creating || selection.loading
  const canSend = text.trim().length > 0 && !tooLong && !busy && !archived

  const send = async (message: string) => {
    const body = message.trim()
    if (!body || busy) return
    setFailure(null)
    let id = threadId
    if (id === null) {
      setCreating(true)
      try {
        const created = await createThread({ context, provider_id: draft.choice.providerId, model: draft.choice.model, trade_permission: draft.permission })
        id = created.id
        setAdopted(created.id)
        void queryClient.invalidateQueries({ queryKey: threadKeys.lists() })
        onThreadCreated(created.id)
      } catch (error) {
        setFailure(errorMessage(error, 'The conversation could not be started.'))
        return
      } finally {
        setCreating(false)
      }
    }
    // What was typed while the conversation was being created belongs to the next message.
    setText((current) => (current.startsWith(message) ? current.slice(message.length) : current))
    setBaseSeq(threadId === null ? 0 : lastSeq)
    stick.current = true
    await turn.send(id, body, context)
  }

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    if (canSend) void send(text)
  }
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      if (canSend) void send(text)
    }
  }

  const saveSettings = (next: Draft) => {
    if (threadId === null) {
      setDraft(next)
      setSettingsOpen(false)
      return
    }
    const changes = { trade_permission: next.permission, provider_id: next.choice.providerId, model: next.choice.model, default_provider: next.choice.providerId === null }
    announce(update.mutateAsync({ id: threadId, changes }, { onSuccess: () => setSettingsOpen(false) }), { onError: (error) => toast.error('The settings could not be saved', error) })
  }

  const suggestions = [`What is the price of ${context.symbol ?? 'AAPL'}?`, 'How is my account doing?', `Buy 10 ${context.symbol ?? 'AAPL'}`]
  const empty = entries.length === 0 && !showLive
  const notFound = isApiError(thread.error) && thread.error.status === 404

  return (
    <section aria-label="Copilot conversation" className={cn('flex min-h-0 flex-1 flex-col', className)}>
      <div className={cn('flex flex-wrap items-center gap-2 border-b border-line', compact ? 'px-3 py-2' : 'px-4 py-2')}>
        <Badge tone="info" icon={<SparklesIcon size={12} />}>
          AI-generated
        </Badge>
        {answering?.demo ? <Badge tone="warning">Demo output</Badge> : null}
        <span className="min-w-0 truncate text-xs text-muted">{answering ? (answering.demo ? DEMO_LABEL : `Answers come from ${answering.name}${turn.state.servedModel && showLive ? ` (served by ${turn.state.servedModel})` : ''}`) : 'No model provider is configured'}</span>
        <IconButton label="Conversation settings" icon={<SettingsIcon size={16} />} size="sm" variant="ghost" className="ml-auto" onClick={() => setSettingsOpen(true)} />
      </div>

      <div
        ref={scroller}
        tabIndex={0}
        role="log"
        aria-label="Messages"
        aria-live="off"
        onScroll={(event) => {
          const { scrollHeight, scrollTop, clientHeight } = event.currentTarget
          if (scrollHeight - scrollTop - clientHeight < 48) stick.current = true
          else if (scrollTop < lastTop.current) stick.current = false
          lastTop.current = scrollTop
        }}
        className={cn('flex min-h-32 flex-1 flex-col overflow-y-auto', compact ? 'p-3' : 'p-4')}
      >
        <div ref={content} className="flex shrink-0 grow flex-col gap-4">
          {threadId !== null && thread.isPending && !showLive ? (
            <SkeletonText lines={4} />
          ) : thread.error && (!detail || notFound) && !showLive ? (
            notFound ? (
              <Callout tone="warning" title="This conversation does not exist">
                It may have been deleted. Start a new one.
              </Callout>
            ) : (
              <ErrorState error={thread.error} onRetry={() => void thread.refetch()} compact />
            )
          ) : empty ? (
            <div className="m-auto flex max-w-md flex-col items-center gap-3 text-center">
              <SparklesIcon size={24} className="text-muted" />
              <p className="text-sm font-medium">Ask about the market, your account or a strategy</p>
              <p className="text-xs text-muted">The copilot looks things up with the platform’s tools, which you can inspect, and can prepare trades as proposals for you to approve. It is not investment advice.</p>
              <div className="flex flex-wrap justify-center gap-2">
                {suggestions.map((suggestion) => (
                  <Button key={suggestion} size="sm" onClick={() => void send(suggestion)} disabled={busy}>
                    {suggestion}
                  </Button>
                ))}
              </div>
            </div>
          ) : (
            <>
              <RefreshFailed queries={[thread]} />
              {detail?.compacted ? <p className="text-center text-xs text-muted">Earlier messages were summarized for the model to stay within its context. They are still shown here.</p> : null}
              {entries.map((entry) =>
                entry.role === 'user' ? (
                  <div key={`user-${entry.id}`} className="flex justify-end">
                    <p className="max-w-[85%] rounded-lg bg-accent-soft px-3 py-2 text-sm break-words whitespace-pre-wrap">
                      <span className="sr-only">You: </span>
                      {entry.text}
                    </p>
                  </div>
                ) : (
                  <div key={`assistant-${entry.id}`} className="flex min-w-0 flex-col gap-1">
                    <span className="sr-only">Copilot: </span>
                    <TurnView items={entry.items} proposals={proposalMap} stopReason={entry.stopReason} error={entry.error || null} />
                  </div>
                ),
              )}
              {showLive && turn.pending ? (
                <>
                  <div className="flex justify-end">
                    <p className="max-w-[85%] rounded-lg bg-accent-soft px-3 py-2 text-sm break-words whitespace-pre-wrap">
                      <span className="sr-only">You: </span>
                      {turn.pending.text}
                    </p>
                  </div>
                  <div className="flex min-w-0 flex-col gap-2" data-testid="live-turn">
                    <span className="sr-only">Copilot: </span>
                    <TurnView items={turn.state.items} proposals={proposalMap} stopReason={turn.state.stopReason} error={turn.state.error ? `${turn.state.error.message} (${turn.state.error.code})` : null} streaming={active && turn.state.items.at(-1)?.kind === 'text'} />
                    {active && turn.state.items.at(-1)?.kind !== 'text' ? (
                      <p className="flex items-center gap-2 text-xs text-muted">
                        <Spinner size={14} /> {stageLabel(turn.state.stage)}…
                      </p>
                    ) : null}
                  </div>
                </>
              ) : null}
            </>
          )}
        </div>
      </div>
      <p className="sr-only" role="status">
        {active ? 'The copilot is answering.' : showLive && turn.state.status === 'done' ? 'The answer is complete.' : ''}
      </p>

      <form onSubmit={onSubmit} className={cn('flex flex-col gap-2 border-t border-line', compact ? 'p-3' : 'p-4')}>
        {failure ? <Callout tone="danger">{failure}</Callout> : null}
        {archived ? <Callout tone="info">This conversation is archived. Restore it to continue.</Callout> : null}
        <div className="flex flex-wrap items-center gap-1.5" aria-label="Context sent with your message">
          <span className="text-xs text-muted">Context:</span>
          {selection.world ? <Chip label={selection.isReplay ? 'Replay world' : 'World'} value={selection.world.name} /> : null}
          {selection.account ? <Chip label="Account" value={selection.account.name} /> : <span className="text-xs text-muted">no account selected</span>}
          {context.symbol ? <Chip label="Symbol" value={context.symbol} onRemove={() => setDismissed((current) => ({ ...current, symbol: context.symbol ?? undefined }))} /> : null}
          {context.strategy_id ? <Chip label="Strategy" value={`#${context.strategy_id}`} onRemove={() => setDismissed((current) => ({ ...current, strategyId: context.strategy_id ?? undefined }))} /> : null}
          <Chip label="Trades" value={stored.permission === 'propose' ? 'proposals only' : 'off'} />
        </div>
        <div className="flex items-end gap-2">
          <Textarea
            aria-label="Message to the copilot"
            aria-invalid={tooLong || undefined}
            rows={compact ? 2 : 3}
            value={text}
            onChange={(event) => setText(event.target.value)}
            onKeyDown={onKeyDown}
            placeholder="Ask a question. Enter sends, Shift+Enter starts a new line."
            disabled={archived}
            className="min-h-0 flex-1 resize-none"
          />
          {active ? (
            <Button type="button" variant="danger" onClick={turn.stop}>
              Stop
            </Button>
          ) : (
            <Button type="submit" variant="primary" disabled={!canSend} loading={creating}>
              Send
            </Button>
          )}
        </div>
        {tooLong ? (
          <p className="text-xs text-danger" role="alert">
            A message can have at most {counted(MAX_MESSAGE_CHARS, 'character')} ({formatNumber(text.length, { decimals: 0 })} now).
          </p>
        ) : null}
        {answering?.demo ? (
          <p className="text-xs text-muted">
            The demo answers a few phrases with scripted text and real tool calls.{' '}
            <Link to="/settings/providers" className="text-accent-text hover:underline">
              Connect your own model
            </Link>{' '}
            for real answers.
          </p>
        ) : null}
      </form>
      {settingsOpen ? <SettingsDialog onOpenChange={setSettingsOpen} draft={stored} onSave={saveSettings} saving={update.isPending} /> : null}
    </section>
  )
}
