/**
 * One copilot conversation: the stored history, the live turn, the context the model receives and the
 * composer. Used by the full page and by the docked panel. A conversation without a thread creates one
 * with the first message.
 */
import { useQueryClient } from '@tanstack/react-query'
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { Link } from 'react-router'

import { useSelection } from '@/app/selection'
import { SelectionError } from '@/app/SelectionError'
import { counted, formatNumber } from '@/lib/format'
import { errorMessage, isApiError } from '@/lib/api'
import { NO_ANSWER } from '@/lib/api/errors'
import { cn } from '@/lib/cn'
import { useUser } from '@/lib/hooks'
import { announce } from '@/lib/mutations'
import { readAgain } from '@/lib/query'
import { Badge, Button, Callout, CloseIcon, Dialog, ErrorState, IconButton, RefreshFailed, SettingsIcon, SkeletonText, SparklesIcon, Spinner, Switch, Textarea, keepPlace, useToast } from '@/ui'

import { answeringProvider } from '../providers/answering'
import { AnswerNotice } from '../providers/AnswerNotice'
import { providerKeys, useProviders } from '../providers/api'
import { DEMO_LABEL, ProviderPicker, providerLabel } from '../providers/ProviderPicker'
import { createThread, threadKeys, useProposals, useThread, useThreadMutations, type Proposal, type ThreadContext } from './api'
import { draftKey, moveDraft, putBack, readDraft, settingsOf, useDraft, writeDraft, type ConversationSettings } from './drafts'
import { useSteady } from './steady'
import { historyEntries, isTurnActive, stageLabel } from './stream'
import { TurnView } from './TurnView'
import { useCopilotTurn } from './useCopilotTurn'

const MAYBE_SENT = 'The message may have arrived all the same. Look at the conversation before you send it again.'

export const MAX_MESSAGE_CHARS = 8000

export interface ConversationProps {
  threadId: number | null
  /** Called when the server has the first message of a new conversation. */
  onThreadCreated: (threadId: number) => void
  /** Called to go on in a new conversation, because this one was deleted. */
  onThreadGone: () => void
  /** What the page beside a docked panel is about. */
  page?: { name?: string; symbol?: string; strategyId?: number }
  compact?: boolean
  className?: string
}

function Chip({ label, value, onRemove }: { label: string; value: string; onRemove?: () => void }) {
  return (
    <span className="inline-flex max-w-full items-center gap-1 rounded-full border border-line bg-surface-2 py-0.5 pr-1 pl-2 text-xs">
      <span className="text-muted">{label}</span>
      <span className="truncate font-medium">{value}</span>
      {onRemove ? (
        <button ref={keepPlace} type="button" onClick={onRemove} aria-label={`Remove ${label.toLowerCase()} ${value} from the context`} className="rounded-full p-0.5 text-muted hover:bg-surface-3 hover:text-fg">
          <CloseIcon size={12} />
        </button>
      ) : (
        <span className="w-1" />
      )}
    </span>
  )
}

/** Mounted only while open, so it always starts from the current settings. */
function SettingsDialog({ onOpenChange, settings, onSave, saving }: { onOpenChange: (open: boolean) => void; settings: ConversationSettings; onSave: (settings: ConversationSettings) => void; saving: boolean }) {
  const [value, setValue] = useState(settings)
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

export function Conversation({ threadId: openThreadId, onThreadCreated, onThreadGone, page, compact = false, className }: ConversationProps) {
  /**
   * The thread this component created for the first message. The parent learns about it through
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
  const user = useUser()
  const selection = useSelection()
  const thread = useThread(threadId)
  const providers = useProviders()
  const { update, remove } = useThreadMutations()
  const turn = useCopilotTurn()
  const proposals = useProposals({ status: 'all', source: `thread:${threadId}`, limit: 100 }, threadId !== null)
  const key = draftKey(user.id, threadId)
  const draft = useDraft(key)
  const { text } = draft
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [creating, setCreating] = useState(false)
  /** The message that was not sent last, by the conversation it is in. `unsure`: nobody knows whether it arrived. */
  const [refused, setRefused] = useState<{ key: string; reason: string; unsure?: boolean } | null>(null)
  /** The last stored message when the live turn started: the history is shown up to here until it catches up. */
  const [baseSeq, setBaseSeq] = useState<number | null>(null)
  const [dismissed, setDismissed] = useState<{ symbol?: string; strategyId?: number }>({})
  const scroller = useRef<HTMLDivElement | null>(null)
  const content = useRef<HTMLDivElement | null>(null)
  const field = useRef<HTMLTextAreaElement | null>(null)
  /** Whether the end stays in view, and where the reader was last: only a reader scrolls up. */
  const stick = useRef(true)
  const lastTop = useRef(0)
  /** The conversation that was started here last. */
  const started = useRef<number | null>(null)
  /** What is open now, for a message on its way: undefined when the page was left. */
  const open = useRef<number | null | undefined>(undefined)
  useEffect(() => {
    open.current = openThreadId
    return () => {
      open.current = undefined
    }
  }, [openThreadId])

  const active = isTurnActive(turn.state)
  const liveHere = turn.pending !== null && turn.pending.threadId === threadId

  // Another conversation was opened: its live turn (if any) belongs to the previous one.
  const { reset } = turn
  const pendingThread = turn.pending?.threadId ?? null
  useEffect(() => {
    if (pendingThread !== null && pendingThread !== threadId) reset()
  }, [threadId, pendingThread, reset])
  // What was taken out of the context stays out for the whole conversation, also when its first message stored it.
  useEffect(() => {
    if (openThreadId === null || openThreadId !== started.current) setDismissed({})
  }, [openThreadId])
  // It opens at its end, wherever the reader was in the one before.
  useLayoutEffect(() => {
    stick.current = true
    if (scroller.current) scroller.current.scrollTop = scroller.current.scrollHeight
  }, [threadId])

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

  /** Null while a stored conversation is loading: who answers in it is not known yet. */
  const settings: ConversationSettings | null = detail ? settingsOf(detail) : openThreadId === null ? draft.settings : null
  /** Who gets the next message. Null as long as that is not known: then nothing is sent. */
  const answer = settings && providers.data ? answeringProvider(providers.data, settings.choice) : null
  const live = showLive ? turn.state.provider : null
  const answering = live ?? (answer?.provider ? { name: providerLabel(answer.provider), demo: answer.provider.demo } : null)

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
  const notFound = isApiError(thread.error) && thread.error.status === 404
  const tooLong = text.length > MAX_MESSAGE_CHARS
  const steady = useSteady(refused)
  // Until the selection is known, a message would go to the live market without an account. A refused message is
  // back in the field at once: the second click of a double click must not send it again.
  const ready = !active && !creating && !selection.loading && !selection.error && !archived && !notFound && steady && Boolean(answer?.provider)
  const canSend = ready && text.trim().length > 0 && !tooLong

  // What started a new conversation may be gone or disabled now: the keyboard goes on in the field.
  const shownThread = useRef(threadId)
  useEffect(() => {
    if (shownThread.current === threadId) return
    shownThread.current = threadId
    const focused = document.activeElement
    if (threadId === null && (focused === document.body || focused?.matches(':disabled'))) field.current?.focus()
  }, [threadId])

  /** The conversation goes on without the button that was pressed: the keyboard goes to the field. */
  const focusField = (event: { detail: number }) => {
    if (event.detail === 0) field.current?.focus()
  }

  /** The conversation that was made for its first message has it. */
  const taken = (created: number | null) => {
    if (created === null) return
    void queryClient.invalidateQueries({ queryKey: threadKeys.lists() })
    onThreadCreated(created)
  }

  const send = async (message: string) => {
    const provider = answer?.provider
    if (!message.trim() || !ready || !provider || !settings) return
    setRefused(null)
    let id = threadId
    if (id === null) {
      setCreating(true)
      try {
        // A choice that does not count is not stored: the page has said who answers instead.
        const choice = answer?.missed ? { providerId: null, model: '' } : settings.choice
        id = (await createThread({ context, provider_id: choice.providerId, model: choice.model, trade_permission: settings.permission })).id
      } catch (error) {
        await readAgain(queryClient, error)
        setRefused({ key, reason: errorMessage(error, 'The conversation could not be started.', 'An empty conversation may have been created.') })
        return
      } finally {
        setCreating(false)
      }
      if (open.current !== null) {
        // The page was left, or another conversation opened: the message stays in the field.
        remove.mutate(id)
        return
      }
      started.current = id
      setAdopted(id)
    }
    const created = threadId === null ? id : null
    const target = draftKey(user.id, id)
    // What was typed while the conversation was being created belongs to the next message.
    const written = readDraft(key).text
    const fromField = written.startsWith(message)
    const left = fromField ? written.slice(message.length) : written
    if (created !== null) moveDraft(key, target, left, settings)
    else writeDraft(key, { text: left })
    const before = created !== null ? 0 : lastSeq
    setBaseSeq(before)
    stick.current = true
    const refusal = await turn.send(id, message.trim(), {
      context,
      expectedProviderId: provider.id,
      lastSeq: before,
      onTaken: () => taken(created),
    })
    if (!refusal) return
    // Nobody got the message: it goes back into the field, in front of what was typed since. When the conversation is
    // gone, or was made only for this message, that is the field of a new one. When nobody knows, the conversation stays,
    // because it will tell.
    const gone = refusal.code === 'thread_not_found'
    const unsure = refusal.maybeDone
    const home = gone || (created !== null && !unsure) ? draftKey(user.id, null) : target
    const typedSince = readDraft(target).text
    const back = fromField ? putBack(message, typedSince) : typedSince
    if (home === target) writeDraft(home, { text: back })
    else moveDraft(target, home, back, settings)
    setRefused({ key: home, unsure, reason: unsure ? MAYBE_SENT : gone ? 'The conversation was deleted in the meantime. Your message is in the field of a new one.' : refusal.message })
    if (created !== null && unsure) taken(created)
    else if (created !== null) {
      setAdopted(null)
      remove.mutate(created)
    } else {
      void queryClient.invalidateQueries({ queryKey: threadKeys.all })
      if (gone && open.current === threadId) onThreadGone()
    }
    void queryClient.invalidateQueries({ queryKey: providerKeys.all })
  }
  /** Leave a conversation that was deleted; what was written in it goes along. */
  const startNew = () => {
    moveDraft(key, draftKey(user.id, null), text, settings)
    onThreadGone()
  }

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    if (canSend) void send(text)
  }
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault()
      if (canSend && !event.repeat) void send(text)
    }
  }

  const saveSettings = (next: ConversationSettings) => {
    if (threadId === null) {
      writeDraft(key, { settings: next })
      setSettingsOpen(false)
      return
    }
    const changes = { trade_permission: next.permission, provider_id: next.choice.providerId, model: next.choice.model, default_provider: next.choice.providerId === null }
    announce(update.mutateAsync({ id: threadId, changes }, { onSuccess: () => setSettingsOpen(false) }), { onError: (error) => toast.error('The settings could not be saved', error) })
  }

  const suggestions = [`What is the price of ${context.symbol ?? 'AAPL'}?`, 'How is my account doing?', `Buy 10 ${context.symbol ?? 'AAPL'}`]
  const empty = entries.length === 0 && !showLive

  return (
    <section aria-label="Copilot conversation" className={cn('flex min-h-0 flex-1 flex-col', className)}>
      <div className={cn('flex flex-wrap items-center gap-2 border-b border-line', compact ? 'px-3 py-2' : 'px-4 py-2')}>
        <Badge tone="info" icon={<SparklesIcon size={12} />}>
          AI-generated
        </Badge>
        {answering?.demo ? <Badge tone="warning">Demo output</Badge> : null}
        <span className="min-w-0 truncate text-xs text-muted">{answering ? (answering.demo ? DEMO_LABEL : `Answers come from ${answering.name}${turn.state.servedModel && showLive ? ` (served by ${turn.state.servedModel})` : ''}`) : answer ? 'No model provider answers' : ''}</span>
        <IconButton label="Conversation settings" icon={<SettingsIcon size={16} />} size="sm" variant="ghost" className="ml-auto" disabled={settings === null} onClick={() => setSettingsOpen(true)} />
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
        // Whoever opens a tool call wants to read it: the view does not jump to the end below it.
        onClickCapture={(event) => {
          if ((event.target as Element).closest('summary')) stick.current = false
        }}
        className={cn('flex min-h-32 flex-1 flex-col overflow-y-auto', compact ? 'p-3' : 'p-4')}
      >
        <div ref={content} className="flex shrink-0 grow flex-col gap-4">
          {threadId !== null && thread.isPending && !showLive ? (
            <SkeletonText lines={4} />
          ) : thread.error && (!detail || notFound) && !showLive ? (
            notFound ? (
              <Callout tone="warning" title="This conversation does not exist">
                <p>It may have been deleted.</p>
                <Button size="sm" className="mt-2" onClick={startNew}>
                  Start a new one
                </Button>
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
                  <Button
                    key={suggestion}
                    size="sm"
                    onClick={(event) => {
                      focusField(event)
                      void send(suggestion)
                    }}
                    disabled={!ready}
                  >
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
        {refused?.key === key ? (
          <Callout tone="danger" title={refused.unsure ? NO_ANSWER.title : 'The message was not sent'}>
            {refused.reason}
          </Callout>
        ) : null}
        {archived ? <Callout tone="info">This conversation is archived. Restore it to continue.</Callout> : null}
        {archived ? null : (
          <AnswerNotice
            providers={providers}
            answer={answer}
            choose={(label) => (
              <Button variant="link" className="font-normal" onClick={() => setSettingsOpen(true)}>
                {label}
              </Button>
            )}
          />
        )}
        <div className="flex flex-wrap items-center gap-1.5" aria-label="Context sent with your message">
          <span className="text-xs text-muted">Context:</span>
          {selection.world ? <Chip label={selection.isReplay ? 'Replay world' : 'World'} value={selection.world.name} /> : null}
          {selection.account ? (
            <Chip label="Account" value={selection.account.name} />
          ) : selection.error ? (
            <SelectionError />
          ) : (
            <span className="text-xs text-muted">{selection.loading ? 'loading the account…' : 'no account selected'}</span>
          )}
          {context.symbol ? <Chip label="Symbol" value={context.symbol} onRemove={() => setDismissed((current) => ({ ...current, symbol: context.symbol ?? undefined }))} /> : null}
          {context.strategy_id ? <Chip label="Strategy" value={`#${context.strategy_id}`} onRemove={() => setDismissed((current) => ({ ...current, strategyId: context.strategy_id ?? undefined }))} /> : null}
          {settings ? <Chip label="Trades" value={settings.permission === 'propose' ? 'proposals only' : 'off'} /> : null}
        </div>
        <div className="flex items-end gap-2">
          <Textarea
            ref={field}
            aria-label="Message to the copilot"
            aria-invalid={tooLong || undefined}
            rows={compact ? 2 : 3}
            value={text}
            onChange={(event) => writeDraft(key, { text: event.target.value })}
            onKeyDown={onKeyDown}
            placeholder="Ask a question. Enter sends, Shift+Enter starts a new line."
            disabled={archived || notFound}
            className="min-h-0 flex-1 resize-none"
          />
          {/* Side by side: no button turns into the other one while somebody is about to press it. */}
          {active ? (
            <Button
              variant="danger"
              onClick={(event) => {
                focusField(event)
                turn.stop()
              }}
            >
              Stop
            </Button>
          ) : null}
          <Button type="submit" variant="primary" disabled={!canSend} loading={creating} onClick={focusField}>
            Send
          </Button>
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
      {settingsOpen && settings ? <SettingsDialog onOpenChange={setSettingsOpen} settings={settings} onSave={saveSettings} saving={update.isPending} /> : null}
    </section>
  )
}
