import { useState } from 'react'
import { Link } from 'react-router'

import type { Notification } from '@/lib/api/types'
import { announce } from '@/lib/mutations'
import { Badge, Button, Card, DataTable, EmptyState, InboxIcon, PageHeader, SegmentedControl, Time, useCursorPagination, useToast, type Column } from '@/ui'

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
          <p className="font-medium break-words text-fg">
            {path ? (
              <Link to={path} onClick={() => onFollow(row)} className="rounded-xs text-accent-text underline-offset-2 hover:underline">
                {row.title}
              </Link>
            ) : (
              row.title
            )}
          </p>
          {row.body ? <p className="text-xs break-words whitespace-pre-line text-muted">{row.body}</p> : null}
        </div>
      )
    },
  },
  { id: 'kind', header: 'Kind', hideBelow: 'md', nowrap: true, cell: (row) => <span className="text-muted">{row.kind.replaceAll('_', ' ').replaceAll('.', ' · ')}</span> },
  { id: 'created', header: 'Received', nowrap: true, times: true, align: 'right', cell: (row) => <Time value={row.created_at} /> },
]

export function NotificationsPage() {
  const [filter, setFilter] = useState<Filter>('all')
  const pager = useCursorPagination(50)
  const toast = useToast()
  const query = useNotifications({ cursor: pager.cursor, limit: pager.limit, unread: filter === 'unread' })
  const unread = useUnreadNotifications()
  const markRead = useMarkNotificationsRead()
  const onError = (error: unknown) => toast.error('Could not mark notifications as read', error)

  return (
    <div className="flex flex-col gap-4">
      <PageHeader
        title="Notifications"
        description="Messages about your orders, jobs, bots and agents."
        actions={
          <Button disabled={(unread.data?.count ?? 0) === 0} loading={markRead.isPending && markRead.variables === undefined} onClick={() => announce(markRead.mutateAsync(undefined), { onError })}>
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
        <DataTable
          caption="Notifications"
          columns={columns((row) => {
            if (!row.read_at) markRead.mutate([row.id])
          })}
          rows={query.data?.items}
          rowKey={(row) => row.id}
          loading={query.isPending}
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
      </Card>
    </div>
  )
}
