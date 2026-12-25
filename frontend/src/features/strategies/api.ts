/** Queries and mutations of the strategy library, the templates, the reference and the validator. */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useMemo } from 'react'

import { api, unwrap } from '@/lib/api/client'
import { isApiError } from '@/lib/api/errors'
import { useDebounce } from '@/lib/hooks'
import { createKeys } from '@/lib/query'

import { specToText } from './spec'
import type { GalleryStrategy, Language, Paged, Reference, SavedStrategy, Strategy, StrategyPatch, StrategySpec, StrategyVersion, Template, Validation, Visibility } from './types'

export const strategyKeys = createKeys('strategies')
export const quantKeys = createKeys('quant')

type Body = Record<string, unknown>

/** What to say when a new strategy got no answer. */
export const MAYBE_CREATED = 'The strategy may have been created. Look at the list of your strategies before you create it again.'

/** How often an open editor asks whether its strategy was changed elsewhere (paused while the tab is hidden). */
const WATCH_INTERVAL_MS = 20_000

/** `GET /quant/reference`: the expression language, the spec schema and the limits. Rarely changes. */
export function useReference() {
  return useQuery({
    queryKey: quantKeys.scope('reference'),
    queryFn: (): Promise<Reference> => unwrap(api.GET('/api/v1/quant/reference')),
    staleTime: 60 * 60_000,
  })
}

export function languageOf(reference: Reference | undefined): Language | undefined {
  return reference ? (reference.language as unknown as Language) : undefined
}

export function useTemplates(enabled = true) {
  return useQuery({
    queryKey: quantKeys.scope('templates'),
    queryFn: async (): Promise<Template[]> => {
      const data = (await unwrap(api.GET('/api/v1/quant/templates'))) as Template[] | { items: Template[] }
      return Array.isArray(data) ? data : data.items
    },
    staleTime: 60 * 60_000,
    enabled,
  })
}

/**
 * Live validation: the spec is sent to `POST /quant/validate` shortly after the last edit. The result
 * belongs to the text it was computed for, so stale issues are never shown beside newer text.
 */
export function useValidation(spec: StrategySpec, enabled = true, delay = 450) {
  const text = specToText(spec)
  const debounced = useDebounce(text, delay)
  const query = useQuery({
    queryKey: quantKeys.scope('validate', debounced),
    queryFn: (): Promise<Validation> => unwrap(api.POST('/api/v1/quant/validate', { body: { spec: JSON.parse(debounced) as Body } })),
    enabled,
    staleTime: 5 * 60_000,
    gcTime: 60_000,
    placeholderData: keepPreviousData,
  })
  const current = enabled && debounced === text && !query.isPlaceholderData
  return {
    ...query,
    pending: enabled && (debounced !== text || query.isFetching),
    /** `spec` as the server would store it; null while that is not known, and when it has errors. */
    normalized: ((current && query.data?.normalized) || null) as StrategySpec | null,
  }
}

export interface StrategyListParams {
  q?: string
  tag?: string
  includeArchived?: boolean
  cursor?: string
  limit?: number
}

export function useStrategies(params: StrategyListParams = {}, enabled = true) {
  return useQuery({
    queryKey: strategyKeys.list(params),
    queryFn: (): Promise<Paged<Strategy>> =>
      unwrap(
        api.GET('/api/v1/strategies', {
          params: { query: { q: params.q || undefined, tag: params.tag || undefined, include_archived: params.includeArchived || undefined, limit: params.limit ?? 50, cursor: params.cursor } },
        }),
      ),
    placeholderData: keepPreviousData,
    enabled,
  })
}

export function useGallery(params: { q?: string; cursor?: string; limit?: number } = {}, enabled = true) {
  return useQuery({
    queryKey: strategyKeys.scope('public', params),
    queryFn: (): Promise<Paged<GalleryStrategy>> => unwrap(api.GET('/api/v1/strategies/public', { params: { query: { q: params.q || undefined, limit: params.limit ?? 50, cursor: params.cursor } } })),
    placeholderData: keepPreviousData,
    enabled,
  })
}

/** One strategy. `watch` also notices what is saved elsewhere (another tab, the copilot) while the page is open. */
export function useStrategy(strategyId: number | null, { watch = false }: { watch?: boolean } = {}) {
  return useQuery({
    queryKey: strategyKeys.detail(strategyId ?? 0),
    queryFn: (): Promise<Strategy> => unwrap(api.GET('/api/v1/strategies/{strategy_id}', { params: { path: { strategy_id: strategyId as number } } })),
    enabled: strategyId !== null,
    // A strategy that is not there does not come back.
    refetchInterval: ({ state }) => (watch && !(isApiError(state.error) && state.error.isNotFound) ? WATCH_INTERVAL_MS : false),
    refetchOnWindowFocus: watch ? 'always' : true,
  })
}

/**
 * The versions of a strategy, newest first, a page at a time. With `all`, the remaining pages follow by
 * themselves: what offers a choice of versions must offer every one.
 */
export function useVersions(strategyId: number | null, { enabled = true, all = false }: { enabled?: boolean; all?: boolean } = {}) {
  const query = useInfiniteQuery({
    queryKey: strategyKeys.detail(strategyId ?? 0, 'versions'),
    queryFn: ({ pageParam }): Promise<Paged<StrategyVersion>> =>
      unwrap(api.GET('/api/v1/strategies/{strategy_id}/versions', { params: { path: { strategy_id: strategyId as number }, query: { limit: 100, cursor: pageParam } } })),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    enabled: enabled && strategyId !== null,
  })
  const { fetchNextPage, hasNextPage, isFetching, isFetchNextPageError } = query
  const next = enabled && all && hasNextPage && !isFetching && !isFetchNextPageError
  useEffect(() => {
    if (next) void fetchNextPage()
  }, [next, fetchNextPage])
  const versions = useMemo(() => query.data?.pages.flatMap((page) => page.items) ?? [], [query.data])
  return { ...query, versions }
}

export interface CreateStrategyInput {
  spec?: StrategySpec
  template?: string
  name?: string
  description?: string
  tags?: string[]
  visibility?: Visibility
  note?: string
  /** `ai`: the document is an accepted draft of the AI builder. */
  source?: 'user' | 'ai'
}

export function useStrategyMutations() {
  const queryClient = useQueryClient()
  const refreshLists = () => {
    void queryClient.invalidateQueries({ queryKey: strategyKeys.lists() })
    void queryClient.invalidateQueries({ queryKey: strategyKeys.scope('public') })
  }
  const stored = (strategy: Strategy) => {
    queryClient.setQueryData(strategyKeys.detail(strategy.id), strategy)
    void queryClient.invalidateQueries({ queryKey: strategyKeys.detail(strategy.id, 'versions') })
    refreshLists()
  }
  const create = useMutation({
    mutationFn: (input: CreateStrategyInput): Promise<SavedStrategy> =>
      unwrap(api.POST('/api/v1/strategies', { body: { ...input, spec: input.spec as Body | undefined, tags: input.tags ?? [], visibility: input.visibility ?? 'private', note: input.note ?? '', source: input.source ?? 'user' } })),
    onSuccess: stored,
  })
  const update = useMutation({
    mutationFn: ({ id, changes }: { id: number; changes: Omit<StrategyPatch, 'note' | 'source'> & Pick<CreateStrategyInput, 'note' | 'source'> }): Promise<SavedStrategy> =>
      unwrap(api.PATCH('/api/v1/strategies/{strategy_id}', { params: { path: { strategy_id: id } }, body: { ...changes, note: changes.note ?? '', source: changes.source ?? 'user' } })),
    onSuccess: stored,
  })
  const fork = useMutation({
    mutationFn: ({ id, name }: { id: number; name?: string }): Promise<SavedStrategy> => unwrap(api.POST('/api/v1/strategies/{strategy_id}/fork', { params: { path: { strategy_id: id } }, body: { name: name || undefined } })),
    onSuccess: stored,
  })
  const remove = useMutation({
    mutationFn: async (id: number): Promise<void> => {
      await unwrap(api.DELETE('/api/v1/strategies/{strategy_id}', { params: { path: { strategy_id: id } } }))
    },
    onSuccess: (_data, id) => {
      queryClient.removeQueries({ queryKey: strategyKeys.detail(id) })
      refreshLists()
    },
  })
  return { create, update, fork, remove }
}
