/** The copilot: the list of conversations and the open conversation. */
import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { cn } from '@/lib/cn'
import { usePageTitle } from '@/lib/hooks'
import { announce } from '@/lib/mutations'
import { Button, Dialog, DropdownMenu, EmptyState, ErrorState, Field, IconButton, Input, MoreIcon, PlusIcon, RefreshFailed, SegmentedControl, SkeletonText, Time, useConfirm, useToast } from '@/ui'

import { useKeptFocus } from '../auth/focus'
import { AiPage } from './AiNav'
import { useThread, useThreadMutations, useThreads, type Thread } from './api'
import { Conversation } from './Conversation'

function threadTitle(thread: Pick<Thread, 'title'>): string {
  return thread.title.trim() || 'New conversation'
}

function RenameDialog({ thread, onClose }: { thread: Thread; onClose: () => void }) {
  const { update } = useThreadMutations()
  const toast = useToast()
  const [title, setTitle] = useState(thread.title)
  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      title="Rename conversation"
      size="sm"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" form="rename-thread" variant="primary" loading={update.isPending} disabled={!title.trim()}>
            Rename
          </Button>
        </>
      }
    >
      <form
        id="rename-thread"
        onSubmit={(event) => {
          event.preventDefault()
          if (!title.trim()) return
          announce(update.mutateAsync({ id: thread.id, changes: { title: title.trim() } }, { onSuccess: onClose }), { onError: (error) => toast.error('Could not rename the conversation', error) })
        }}
      >
        <Field label="Title">
          <Input value={title} maxLength={120} autoFocus onChange={(event) => setTitle(event.target.value)} />
        </Field>
      </form>
    </Dialog>
  )
}

export function ThreadList({ activeId, onNavigate }: { activeId: number | null; onNavigate?: () => void }) {
  const navigate = useNavigate()
  const confirm = useConfirm()
  const toast = useToast()
  const [archived, setArchived] = useState(false)
  const threads = useThreads(archived)
  const { update, remove } = useThreadMutations()
  const [renaming, setRenaming] = useState<Thread | null>(null)
  const area = useKeptFocus<HTMLDivElement>()

  const onDelete = async (thread: Thread) => {
    const ok = await confirm({ title: `Delete “${threadTitle(thread)}”?`, description: 'The conversation and its messages are deleted. Trade proposals it created stay in the proposals list.', confirmLabel: 'Delete conversation', tone: 'danger' })
    if (!ok) return
    announce(remove.mutateAsync(thread.id, { onSuccess: () => void (thread.id === activeId && navigate('/ai/copilot')) }), {
      onSuccess: () => toast.success('Conversation deleted'),
      onError: (error) => toast.error('Could not delete the conversation', error),
    })
  }
  const setArchivedState = (thread: Thread, value: boolean) => announce(update.mutateAsync({ id: thread.id, changes: { archived: value } }), { onSuccess: () => toast.success(value ? 'Conversation archived' : 'Conversation restored'), onError: (error) => toast.error('Could not change the conversation', error) })

  return (
    <div ref={area} className="flex min-h-0 flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Button variant="primary" size="sm" leftIcon={<PlusIcon size={14} />} asChild>
          <Link to="/ai/copilot" onClick={onNavigate}>
            New conversation
          </Link>
        </Button>
        <SegmentedControl<'active' | 'archived'> aria-label="Which conversations to list" size="sm" value={archived ? 'archived' : 'active'} onValueChange={(value) => setArchived(value === 'archived')} options={[{ value: 'active', label: 'Active' }, { value: 'archived', label: 'Archived' }]} />
      </div>
      {threads.isPending ? (
        <SkeletonText lines={5} />
      ) : !threads.data ? (
        <ErrorState error={threads.error} onRetry={() => void threads.refetch()} compact />
      ) : threads.data.items.length === 0 ? (
        <EmptyState compact title={archived ? 'No archived conversations' : 'No conversations yet'} description={archived ? undefined : 'Send a message to start one.'} />
      ) : (
        <ul aria-label={archived ? 'Archived conversations' : 'Conversations'} className="flex min-h-0 flex-col gap-0.5 overflow-y-auto">
          {threads.data.items.map((thread) => (
            <li key={thread.id} className={cn('group flex items-center gap-1 rounded-md', thread.id === activeId ? 'bg-accent-soft' : 'hover:bg-surface-2')}>
              <Link to={`/ai/copilot/${thread.id}`} onClick={onNavigate} aria-current={thread.id === activeId ? 'page' : undefined} className="min-w-0 flex-1 rounded-md px-2 py-1.5 outline-offset-[-2px]">
                <span className={cn('block truncate text-sm', thread.id === activeId && 'font-medium')}>{threadTitle(thread)}</span>
                <span className="block text-xs text-muted">
                  <Time value={thread.updated_at} format="relative" />
                </span>
              </Link>
              <DropdownMenu
                align="end"
                trigger={<IconButton label={`Actions for ${threadTitle(thread)}`} icon={<MoreIcon size={16} />} size="sm" variant="ghost" />}
                items={[
                  { label: 'Rename', onSelect: () => setRenaming(thread) },
                  { label: thread.archived ? 'Restore' : 'Archive', onSelect: () => setArchivedState(thread, !thread.archived) },
                  { label: 'Delete', tone: 'danger', onSelect: () => void onDelete(thread) },
                ]}
              />
            </li>
          ))}
          {threads.hasNextPage ? (
            <li className="p-1">
              <Button size="sm" className="w-full" loading={threads.isFetchingNextPage} onClick={() => void threads.fetchNextPage()}>
                Show older ones
              </Button>
            </li>
          ) : null}
        </ul>
      )}
      <RefreshFailed queries={[threads]} />
      {renaming ? <RenameDialog thread={renaming} onClose={() => setRenaming(null)} /> : null}
    </div>
  )
}

export function CopilotPage() {
  const params = useParams()
  const navigate = useNavigate()
  const parsed = Number(params.threadId)
  const threadId = params.threadId !== undefined && Number.isInteger(parsed) && parsed > 0 ? parsed : null
  useProvidePageContext({ page: 'Copilot' })
  usePageTitle('page', 'Copilot')
  usePageTitle('detail', useThread(threadId).data?.title)

  return (
    <AiPage fill>
      <h1 className="sr-only">Copilot</h1>
      <div className="grid min-h-0 flex-1 gap-4 lg:grid-cols-[17rem_minmax(0,1fr)]">
        <aside aria-label="Conversations" className="flex max-h-56 min-h-0 flex-col rounded-lg border border-line bg-surface p-3 lg:h-[calc(100dvh-15rem)] lg:max-h-none lg:min-h-[26rem]">
          <ThreadList activeId={threadId} />
        </aside>
        <div className="flex h-[calc(100dvh-15rem)] min-h-[26rem] flex-col overflow-hidden rounded-lg border border-line bg-surface">
          <Conversation threadId={threadId} onThreadCreated={(id) => void navigate(`/ai/copilot/${id}`, { replace: true })} onThreadGone={() => void navigate('/ai/copilot', { replace: true })} />
        </div>
      </div>
    </AiPage>
  )
}
