/** The header's bell: unread count, the latest notifications in a popover and a link to the full list. */
import { Popover } from 'radix-ui'
import { useState } from 'react'
import { Link, useNavigate } from 'react-router'

import { useEventStream } from '@/lib/hooks/useEventStream'
import { announce } from '@/lib/mutations'
import { BellIcon, Button, EmptyState, ErrorState, IconButton, SkeletonText, Time, useToast } from '@/ui'

import { useMarkNotificationsRead, useNotifications, useUnreadNotifications } from './api'
import { subjectPath } from './subject'

export function unreadLabel(count: number, more: boolean): string {
  if (count === 0) return 'Notifications'
  return `Notifications, ${more ? `more than ${count}` : count} unread`
}

export function NotificationBell() {
  const [open, setOpen] = useState(false)
  const navigate = useNavigate()
  const toast = useToast()
  const unread = useUnreadNotifications()
  const latest = useNotifications({ limit: 8 }, open)
  const markRead = useMarkNotificationsRead()
  const count = unread.data?.count ?? 0
  const more = unread.data?.more ?? false

  // The stream invalidates the queries (see providers); the toast makes the arrival visible.
  useEventStream('notification', (event) => {
    const path = subjectPath(event)
    toast.toast({
      title: event.title,
      action: path
        ? {
            label: 'Open',
            onClick: () => {
              markRead.mutate([event.id])
              void navigate(path)
            },
          }
        : undefined,
    })
  })

  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <span className="relative inline-flex">
        <Popover.Trigger asChild>
          <IconButton label={unreadLabel(count, more)} icon={<BellIcon size={18} />} />
        </Popover.Trigger>
        {count > 0 ? (
          <span aria-hidden="true" className="tnum pointer-events-none absolute -top-0.5 -right-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-danger-solid px-1 text-[10px] leading-none font-semibold text-white">
            {more || count > 99 ? '99+' : count}
          </span>
        ) : null}
      </span>
      <Popover.Portal>
        <Popover.Content align="end" sideOffset={6} collisionPadding={8} aria-label="Notifications" className="z-50 flex max-h-[min(32rem,calc(100dvh-5rem))] w-[min(24rem,calc(100vw-1rem))] animate-pop-in flex-col rounded-lg border border-line bg-surface shadow-md">
          <div className="flex items-center justify-between gap-2 border-b border-line px-3 py-2">
            <h2 className="text-sm font-semibold">Notifications</h2>
            {/* Not `disabled`, which would drop the focus of whoever has just pressed it. */}
            <Button
              size="sm"
              variant="ghost"
              aria-disabled={count === 0 || undefined}
              loading={markRead.isPending}
              onClick={count === 0 ? undefined : () => announce(markRead.mutateAsync(undefined), { onError: (error) => toast.error('Could not mark notifications as read', error) })}
            >
              Mark all as read
            </Button>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto">
            {latest.isError ? (
              <ErrorState error={latest.error} onRetry={() => void latest.refetch()} title="Could not load notifications" compact />
            ) : latest.isPending ? (
              <div className="p-3">
                <SkeletonText lines={4} />
              </div>
            ) : latest.data.items.length === 0 ? (
              <EmptyState compact title="No notifications yet" description="Margin calls, forced liquidations and paused bots or agents will show up here." />
            ) : (
              <ul>
                {latest.data.items.map((item) => {
                  const path = subjectPath(item)
                  return (
                    <li key={item.id} className="flex gap-2 border-b border-line px-3 py-2 last:border-b-0">
                      <span aria-hidden="true" className={item.read_at ? 'mt-1.5 h-2 w-2 shrink-0' : 'mt-1.5 h-2 w-2 shrink-0 rounded-full bg-accent'} />
                      <div className="min-w-0 flex-1">
                        <p className="text-sm font-medium break-words text-fg">
                          {item.read_at ? null : <span className="sr-only">Unread: </span>}
                          {path ? (
                            <Link
                              to={path}
                              onClick={() => {
                                setOpen(false)
                                if (!item.read_at) markRead.mutate([item.id])
                              }}
                              className="rounded-xs text-accent-text underline-offset-2 hover:underline"
                            >
                              {item.title}
                            </Link>
                          ) : (
                            item.title
                          )}
                        </p>
                        {item.body ? <p className="line-clamp-2 text-xs break-words text-muted">{item.body}</p> : null}
                        <p className="mt-0.5 text-xs text-subtle">
                          <Time value={item.created_at} format="relative" />
                        </p>
                      </div>
                    </li>
                  )
                })}
              </ul>
            )}
          </div>
          <div className="border-t border-line px-3 py-2 text-right">
            <Link to="/notifications" onClick={() => setOpen(false)} className="rounded-xs text-sm text-accent-text underline-offset-2 hover:underline">
              See all notifications
            </Link>
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  )
}
