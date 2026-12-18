import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/lib/api/client'
import type { NotificationPage } from '@/lib/api/types'
import { notificationKeys } from '@/lib/query'

export interface NotificationListParams {
  cursor?: string
  limit?: number
  unread?: boolean
}

export function fetchNotifications(params: NotificationListParams = {}): Promise<NotificationPage> {
  return unwrap(api.GET('/api/v1/notifications', { params: { query: { limit: params.limit ?? 50, cursor: params.cursor, unread: params.unread ?? false } } }))
}

export function useNotifications(params: NotificationListParams = {}, enabled = true) {
  return useQuery({
    queryKey: notificationKeys.list(params),
    queryFn: () => fetchNotifications(params),
    placeholderData: keepPreviousData,
    enabled,
  })
}

const UNREAD_PROBE = 100

/** How many notifications are unread (counted up to 100; `more` says there are more than that). */
export function useUnreadNotifications(enabled = true) {
  return useQuery({
    queryKey: notificationKeys.scope('unread'),
    queryFn: async () => {
      const page = await fetchNotifications({ unread: true, limit: UNREAD_PROBE })
      return { count: page.items.length, more: Boolean(page.next_cursor) }
    },
    enabled,
    staleTime: 30_000,
  })
}

/** Mark the given notifications as read, or all of them when no ids are passed. */
export function useMarkNotificationsRead() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (ids?: number[]) => unwrap(api.POST('/api/v1/notifications/read', { body: { ids: ids ?? null } })),
    onSuccess: (result) => {
      queryClient.setQueryData(notificationKeys.scope('unread'), { count: Math.min(result.unread, UNREAD_PROBE), more: result.unread > UNREAD_PROBE })
      void queryClient.invalidateQueries({ queryKey: notificationKeys.lists() })
    },
  })
}
