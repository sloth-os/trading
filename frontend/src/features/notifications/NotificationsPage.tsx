import { useLayoutEffect } from 'react'
import { Link } from 'react-router'

import type { Notification } from '@/lib/api/types'
import { useKept } from '@/lib/kept'
import { announce } from '@/lib/mutations'
import { Badge, Button, Card, DataTable, EmptyState, InboxIcon, PageHeader, SegmentedControl, Time, useCursorPagination, useToast, type Column } from '@/ui'

import { useKeptFocus } from '../auth/focus'
import { useMarkNotificationsRead, useNotifications, useUnreadNotifications } from './api'
import { subjectPath } from './subject'

type Filter = 'all' | 'unread'

const columns = (onFollow: (row: Notification) => void): Column<Notification>[] => [
  {
    id: 'state',
    header: 'State',
    width: '6rem',
    cell: (row) => (row.read_at ? <span className="text-muted">Read</span> : <Badge tone="accent">Unread</Badge>),
  },
  {
    id: 'title',
    header: 'Notification',
    cell: (row) => {
      const path = subjectPath(row)
      return (
        <div className="min-w-0">
          <p className="font-medium text-fg">
            {path ? (
              <Link to={path} onClick={() => onFollow(row)} className="rounded-xs text-accent-text underline-offset-2 hover:underline">
                {row.title}
              </Link>
            ) : (
              row.title
            )}
          </p>
          {row.body ? <p className="text-xs whitespace-pre-line text-muted">{row.body}</p> : null}
        </div>
      )
    },
  },
  { id: 'kind', header: 'Kind', hideBelow: 'md', nowrap: true, cell: (row) => <span className="text-muted">{row.kind.replaceAll('_', ' ').replaceAll('.', ' · ')}</span> },
  { id: 'created', header: 'Received', nowrap: true, times: true, align: 'right', cell: (row) => <Time value={row.created_at} /> },
]

export function NotificationsPage() {
  const [filter, setFilter] = useKept<Filter>('notifications: filter', 'all')
  const pager = useCursorPagination('notifications', 50)
  const toast = useToast()
  const query = useNotifications({ cursor: pager.cursor, limit: pager.limit, unread: filter === 'unread' })
  const unread = useUnreadNotifications()
  const markRead = useMarkNotificationsRead()
  const onError = (error: unknown) => toast.error('Could not mark notifications as read', error)
  const list = useKeptFocus<HTMLDivElement>()
  const none = (unread.data?.count ?? 0) === 0

  const { cursor, reset } = pager
  const empty = query.data?.items.length === 0
  // Everything on a later page was read: what is still unread stands on the pages before it.
  const emptied = empty && !query.isPlaceholderData && cursor !== undefined
  useLayoutEffect(() => {
    if (emptied) reset()
  }, [emptied, reset])
  // The empty list of another page or filter says nothing about the one that is on its way.
  const waiting = emptied || (empty && query.isPlaceholderData)

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        title="Notifications"
        description="Messages about your orders, jobs, bots and agents."
        actions={
          // Not `disabled`, which would drop the focus of whoever has just pressed it.
          <Button aria-disabled={none || undefined} loading={markRead.isPending && markRead.variables === undefined} onClick={none ? undefined : () => announce(markRead.mutateAsync(undefined), { onError })}>
            Mark all as read
          </Button>
        }
      />
      <Card flush>
        <div className="flex items-center justify-between gap-3 border-b border-line px-3 py-2">
          <SegmentedControl
            aria-label="Filter notifications"
            size="sm"
            value={filter}
            onValueChange={(next) => {
              setFilter(next)
              pager.reset()
            }}
            options={[
              { value: 'all', label: 'All' },
              { value: 'unread', label: 'Unread' },
            ]}
          />
        </div>
        <div ref={list}>
          <DataTable
            caption="Notifications"
            columns={columns((row) => {
              if (!row.read_at) markRead.mutate([row.id])
            })}
            rows={waiting ? undefined : query.data?.items}
            rowKey={(row) => row.id}
            loading={query.isPending || waiting}
            refreshing={query.isFetching && !query.isPending}
            error={query.error}
            onRetry={() => void query.refetch()}
            rowLabel={(row) => row.title}
            rowActions={(row) => (row.read_at ? [] : [{ label: 'Mark as read', onSelect: () => announce(markRead.mutateAsync([row.id]), { onError }) }])}
            pagination={pager.bind(query.data, query.isFetching)}
            empty={
              <EmptyState
                icon={<InboxIcon size={28} />}
                title={filter === 'unread' ? 'You are all caught up' : 'No notifications yet'}
                description={filter === 'unread' ? 'There are no unread notifications.' : 'Margin calls, forced liquidations and paused bots or agents will show up here.'}
              />
            }
          />
        </div>
      </Card>
    </div>
  )
}
