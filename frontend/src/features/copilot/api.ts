/** Copilot threads and trade proposals. */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/lib/api/client'
import type { components } from '@/lib/api/schema'
import { accountKeys, createKeys } from '@/lib/query'
import { eventStream } from '@/lib/stream/eventStream'

import { LIVE_WORLD_ID } from '../trade/types'

type Schemas = components['schemas']
export type Thread = Schemas['ThreadOut']
export type ThreadDetail = Schemas['ThreadDetailOut']
export type ChatMessage = Schemas['ChatMessageOut']
export type ThreadContext = Schemas['ThreadContext']
export type TradePermission = 'none' | 'propose'
export type Proposal = Schemas['ProposalOut']
export type ProposalStatus = Proposal['status']

export interface Paged<T> {
  items: T[]
  next_cursor?: string | null
}

export const threadKeys = createKeys('chat-threads')
export const proposalKeys = createKeys('proposals')

let registered = false

const someWait = (client: QueryClient) => client.getQueriesData<Paged<Proposal>>({ queryKey: proposalKeys.lists() }).some(([, page]) => page?.items.some((proposal) => proposal.status === 'pending'))

/**
 * A proposal that is created, decided or expired anywhere (another tab, an agent run) refreshes the lists. So does the
 * clock of a replay world while proposals wait: a step ends the ones made before it, and the server says so when it is asked.
 */
export function registerCopilotStreamRules(): void {
  if (registered) return
  registered = true
  eventStream.invalidateOn('proposal', () => [proposalKeys.all])
  eventStream.invalidateOn('world', (event, client) => (event.world_id !== LIVE_WORLD_ID && someWait(client) ? [proposalKeys.all] : []))
}

/** The newest conversations; `fetchNextPage` adds the 100 before them. */
export function useThreads(archived: boolean, enabled = true) {
  return useInfiniteQuery({
    queryKey: threadKeys.list({ archived }),
    queryFn: ({ pageParam }): Promise<Paged<Thread>> => unwrap(api.GET('/api/v1/chat/threads', { params: { query: { archived, limit: 100, cursor: pageParam } } })),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    select: ({ pages }) => ({ items: pages.flatMap((page) => page.items) }),
    placeholderData: keepPreviousData,
    enabled,
  })
}

export function useThread(threadId: number | null) {
  return useQuery({
    queryKey: threadKeys.detail(threadId ?? 0),
    queryFn: (): Promise<ThreadDetail> => unwrap(api.GET('/api/v1/chat/threads/{thread_id}', { params: { path: { thread_id: threadId as number } } })),
    enabled: threadId !== null,
  })
}

export interface ThreadInput {
  title?: string
  context: ThreadContext
  provider_id: number | null
  model: string
  trade_permission: TradePermission
}

export interface ThreadChanges {
  title?: string
  archived?: boolean
  trade_permission?: TradePermission
  /** `null` with `default_provider` switches the thread back to the default provider. */
  provider_id?: number | null
  model?: string
  default_provider?: boolean
}

export function createThread(input: ThreadInput): Promise<Thread> {
  return unwrap(
    api.POST('/api/v1/chat/threads', {
      body: { title: input.title ?? '', context: { world_id: input.context.world_id ?? 1, account_id: input.context.account_id ?? null, symbol: input.context.symbol ?? null, strategy_id: input.context.strategy_id ?? null }, provider_id: input.provider_id, model: input.model || null, trade_permission: input.trade_permission },
    }),
  )
}

export function useThreadMutations() {
  const queryClient = useQueryClient()
  const refresh = () => void queryClient.invalidateQueries({ queryKey: threadKeys.lists() })
  const update = useMutation({
    mutationFn: ({ id, changes }: { id: number; changes: ThreadChanges }): Promise<Thread> =>
      unwrap(api.PATCH('/api/v1/chat/threads/{thread_id}', { params: { path: { thread_id: id } }, body: { ...changes, default_provider: changes.default_provider ?? false } })),
    onSuccess: (thread) => {
      refresh()
      void queryClient.invalidateQueries({ queryKey: threadKeys.detail(thread.id) })
    },
  })
  const remove = useMutation({
    mutationFn: async (id: number): Promise<void> => {
      await unwrap(api.DELETE('/api/v1/chat/threads/{thread_id}', { params: { path: { thread_id: id } } }))
    },
    onSuccess: (_data, id) => {
      queryClient.removeQueries({ queryKey: threadKeys.detail(id) })
      refresh()
    },
  })
  return { update, remove }
}

export function useProposals(params: { status: ProposalStatus | 'all'; accountId?: number | null; cursor?: string; limit?: number }, enabled = true) {
  return useQuery({
    queryKey: proposalKeys.list(params),
    queryFn: (): Promise<Paged<Proposal>> => unwrap(api.GET('/api/v1/proposals', { params: { query: { status: params.status, account_id: params.accountId ?? undefined, cursor: params.cursor, limit: params.limit ?? 50 } } })),
    placeholderData: keepPreviousData,
    enabled,
  })
}

export function useProposalDecision() {
  const queryClient = useQueryClient()
  const settle = (proposal: Proposal) => {
    void queryClient.invalidateQueries({ queryKey: proposalKeys.all })
    // An approved proposal placed orders: the account, its orders and positions changed.
    if (proposal.status === 'executed' || proposal.status === 'failed') {
      void queryClient.invalidateQueries({ queryKey: accountKeys.all })
    }
  }
  const approve = useMutation({
    mutationFn: (id: number): Promise<Proposal> => unwrap(api.POST('/api/v1/proposals/{proposal_id}/approve', { params: { path: { proposal_id: id } } })),
    onSuccess: settle,
    onError: () => void queryClient.invalidateQueries({ queryKey: proposalKeys.all }),
  })
  const reject = useMutation({
    mutationFn: (id: number): Promise<Proposal> => unwrap(api.POST('/api/v1/proposals/{proposal_id}/reject', { params: { path: { proposal_id: id } } })),
    onSuccess: settle,
    onError: () => void queryClient.invalidateQueries({ queryKey: proposalKeys.all }),
  })
  return { approve, reject }
}
