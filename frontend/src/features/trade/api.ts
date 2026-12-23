/** Queries and mutations of one paper account: detail, positions, orders, fills, ledger and round trips. */
import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/lib/api/client'
import { accountKeys, keepPreviousWithin } from '@/lib/query'

import type { AccountDetail, EquityCurve, EquityRange, Fill, Habits, LedgerEntry, Order, OrderDetail, OrderPreview, OrderReplace, OrderRequest, Page, Performance, Position, RoundTrip } from './types'
import { forgetOrder, isDecision, rememberOrder } from './unanswered'

/**
 * Everything about one account lives under `['accounts', 'of', id]`, so an `account` event (which
 * invalidates the `accounts` prefix) or an `order` / `fill` event refreshes exactly what is on screen.
 */
export const tradeKeys = {
  account: (accountId: number) => accountKeys.scope('of', accountId),
  detail: (accountId: number) => accountKeys.scope('of', accountId, 'detail'),
  positions: (accountId: number) => accountKeys.scope('of', accountId, 'positions'),
  orders: (accountId: number, params?: object) => (params ? accountKeys.scope('of', accountId, 'orders', params) : accountKeys.scope('of', accountId, 'orders')),
  order: (accountId: number, orderId: number) => accountKeys.scope('of', accountId, 'order', orderId),
  fills: (accountId: number, params?: object) => accountKeys.scope('of', accountId, 'fills', params ?? {}),
  ledger: (accountId: number, params?: object) => accountKeys.scope('of', accountId, 'ledger', params ?? {}),
  trades: (accountId: number, params?: object) => accountKeys.scope('of', accountId, 'trades', params ?? {}),
  preview: (accountId: number, ticket?: string) => (ticket === undefined ? accountKeys.scope('of', accountId, 'preview') : accountKeys.scope('of', accountId, 'preview', ticket)),
  equity: (accountId: number, range: EquityRange) => accountKeys.scope('of', accountId, 'equity', range),
  performance: (accountId: number) => accountKeys.scope('of', accountId, 'performance'),
  habits: (accountId: number) => accountKeys.scope('of', accountId, 'habits'),
}

export function invalidateAccount(queryClient: QueryClient, accountId: number): void {
  void queryClient.invalidateQueries({ queryKey: tradeKeys.account(accountId) })
  void queryClient.invalidateQueries({ queryKey: accountKeys.lists() })
}

export interface PageParams {
  cursor?: string
  limit?: number
}

const path = (accountId: number) => ({ account_id: accountId })

export function useAccountDetail(accountId: number | null) {
  return useQuery({
    queryKey: tradeKeys.detail(accountId ?? 0),
    queryFn: (): Promise<AccountDetail> => unwrap(api.GET('/api/v1/accounts/{account_id}', { params: { path: path(accountId as number) } })),
    enabled: accountId !== null,
  })
}

export function usePositions(accountId: number | null) {
  return useQuery({
    queryKey: tradeKeys.positions(accountId ?? 0),
    queryFn: (): Promise<Position[]> => unwrap(api.GET('/api/v1/accounts/{account_id}/positions', { params: { path: path(accountId as number) } })),
    enabled: accountId !== null,
  })
}

type OrderParams = PageParams & { status: 'open' | 'closed' | 'all' }

/** One page of an account's orders, also for `useQueries` over several accounts. */
export function ordersQuery(accountId: number, params: OrderParams) {
  return {
    queryKey: tradeKeys.orders(accountId, params),
    queryFn: (): Promise<Page<Order>> =>
      unwrap(api.GET('/api/v1/accounts/{account_id}/orders', { params: { path: path(accountId), query: { status: params.status, limit: params.limit ?? 50, cursor: params.cursor } } })),
  }
}

export function useOrders(accountId: number | null, params: OrderParams) {
  return useQuery({
    ...ordersQuery(accountId ?? 0, params),
    enabled: accountId !== null,
    placeholderData: keepPreviousWithin(tradeKeys.account(accountId ?? 0)),
  })
}

export function useOrderDetail(accountId: number | null, orderId: number | null) {
  return useQuery({
    queryKey: tradeKeys.order(accountId ?? 0, orderId ?? 0),
    queryFn: (): Promise<OrderDetail> =>
      unwrap(api.GET('/api/v1/accounts/{account_id}/orders/{order_id}', { params: { path: { account_id: accountId as number, order_id: orderId as number } } })),
    enabled: accountId !== null && orderId !== null,
  })
}

export function useFills(accountId: number | null, params: PageParams = {}) {
  return useQuery({
    queryKey: tradeKeys.fills(accountId ?? 0, params),
    queryFn: (): Promise<Page<Fill>> =>
      unwrap(api.GET('/api/v1/accounts/{account_id}/fills', { params: { path: path(accountId as number), query: { limit: params.limit ?? 50, cursor: params.cursor } } })),
    enabled: accountId !== null,
    placeholderData: keepPreviousWithin(tradeKeys.account(accountId ?? 0)),
  })
}

export function useLedger(accountId: number | null, params: PageParams = {}) {
  return useQuery({
    queryKey: tradeKeys.ledger(accountId ?? 0, params),
    queryFn: (): Promise<Page<LedgerEntry>> =>
      unwrap(api.GET('/api/v1/accounts/{account_id}/ledger', { params: { path: path(accountId as number), query: { limit: params.limit ?? 50, cursor: params.cursor } } })),
    enabled: accountId !== null,
    placeholderData: keepPreviousWithin(tradeKeys.account(accountId ?? 0)),
  })
}

export function useRoundTrips(accountId: number | null, params: PageParams = {}) {
  return useQuery({
    queryKey: tradeKeys.trades(accountId ?? 0, params),
    queryFn: (): Promise<Page<RoundTrip>> =>
      unwrap(api.GET('/api/v1/accounts/{account_id}/trades', { params: { path: path(accountId as number), query: { limit: params.limit ?? 50, cursor: params.cursor } } })),
    enabled: accountId !== null,
    placeholderData: keepPreviousWithin(tradeKeys.account(accountId ?? 0)),
  })
}

export function useEquityCurve(accountId: number | null, range: EquityRange) {
  return useQuery({
    queryKey: tradeKeys.equity(accountId ?? 0, range),
    queryFn: (): Promise<EquityCurve> => unwrap(api.GET('/api/v1/accounts/{account_id}/equity', { params: { path: path(accountId as number), query: { range } } })),
    enabled: accountId !== null,
    // The short ranges get a new point every five minutes while the market is open.
    refetchInterval: range === '1d' || range === '1w' ? 5 * 60_000 : false,
    placeholderData: keepPreviousWithin(tradeKeys.account(accountId ?? 0)),
  })
}

export function usePerformance(accountId: number | null) {
  return useQuery({
    queryKey: tradeKeys.performance(accountId ?? 0),
    queryFn: (): Promise<Performance> => unwrap(api.GET('/api/v1/accounts/{account_id}/performance', { params: { path: path(accountId as number) } })),
    enabled: accountId !== null,
    staleTime: 60_000,
  })
}

/** How the account trades. Only its owner gets it. */
export function useHabits(accountId: number | null) {
  return useQuery({
    queryKey: tradeKeys.habits(accountId ?? 0),
    queryFn: (): Promise<Habits> => unwrap(api.GET('/api/v1/accounts/{account_id}/habits', { params: { path: path(accountId as number) } })),
    enabled: accountId !== null,
    staleTime: 60_000,
  })
}

export function previewOrder(accountId: number, body: OrderRequest, signal?: AbortSignal): Promise<OrderPreview> {
  return unwrap(api.POST('/api/v1/accounts/{account_id}/orders/preview', { params: { path: path(accountId) }, body, signal }))
}

export interface Submission {
  order: Order
  /** An earlier submission of this ticket, which got no answer, had placed the order already. */
  repeated: boolean
}

/** Submit a ticket. While its outcome is unknown, submitting the same ticket again cannot place it twice (see `unanswered.ts`). */
export function useSubmitOrder() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async ({ accountId: account, request }: { accountId: number; request: OrderRequest }): Promise<Submission> => {
      const body = { ...request, client_order_id: rememberOrder(account, request) }
      try {
        const answer = await api.POST('/api/v1/accounts/{account_id}/orders', { params: { path: path(account) }, body })
        const order = await unwrap(Promise.resolve(answer))
        forgetOrder(account, request)
        return { order, repeated: answer.response.status === 200 }
      } catch (error) {
        if (isDecision(error)) forgetOrder(account, request)
        throw error
      }
    },
    // A rejected order is stored too, so the lists are refreshed on failure as well.
    // The account of the order, which need not be the one on screen by now.
    onSettled: (_answer, _error, { accountId }) => invalidateAccount(queryClient, accountId),
  })
}

export function useCancelOrder(accountId: number | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (orderId: number): Promise<Order> =>
      unwrap(api.DELETE('/api/v1/accounts/{account_id}/orders/{order_id}', { params: { path: { account_id: accountId as number, order_id: orderId } } })),
    onSettled: () => {
      if (accountId !== null) invalidateAccount(queryClient, accountId)
    },
  })
}

export function useCancelAllOrders(accountId: number | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (): Promise<{ canceled: number }> => unwrap(api.DELETE('/api/v1/accounts/{account_id}/orders', { params: { path: path(accountId as number) } })),
    onSettled: () => {
      if (accountId !== null) invalidateAccount(queryClient, accountId)
    },
  })
}

export function useReplaceOrder(accountId: number | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ orderId, body }: { orderId: number; body: OrderReplace }): Promise<Order> =>
      unwrap(api.PATCH('/api/v1/accounts/{account_id}/orders/{order_id}', { params: { path: { account_id: accountId as number, order_id: orderId } }, body })),
    onSettled: () => {
      if (accountId !== null) invalidateAccount(queryClient, accountId)
    },
  })
}

export function useClosePosition(accountId: number | null) {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (symbol: string): Promise<Order> =>
      unwrap(api.POST('/api/v1/accounts/{account_id}/positions/{symbol}/close', { params: { path: { account_id: accountId as number, symbol } }, body: { note: '' } })),
    onSettled: () => {
      if (accountId !== null) invalidateAccount(queryClient, accountId)
    },
  })
}
