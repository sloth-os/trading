/** Competitions: the list, one competition with its standings, and everything a member or the organizer can do. */
import { useMutation, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'

import { isApiError } from '@/lib/api'
import { api, unwrap } from '@/lib/api/client'
import { accountKeys, competitionKeys, keepPreviousWithin, worldKeys } from '@/lib/query'

import type { Competition, CompetitionCreate, CompetitionStandings, CompetitionUpdate, Page } from '../trade/types'
import { useWorld, whenUnanswered } from './api'

/** While a competition's clock plays, or its result is being made, the page asks again after this time. */
const BUSY_INTERVAL = 3_000
/** In the live market the result can wait for the closing prices, for about 20 minutes. */
const LIVE_RESULT_INTERVAL = 10_000
const LIVE_INTERVAL = 30_000

export function useCompetitions(params: { mine: boolean; cursor: string | undefined; limit: number }) {
  return useQuery({
    queryKey: competitionKeys.list(params),
    queryFn: (): Promise<Page<Competition>> => unwrap(api.GET('/api/v1/competitions', { params: { query: params } })) as Promise<Page<Competition>>,
    placeholderData: keepPreviousWithin(competitionKeys.lists()),
  })
}

/** The events of a competition go to its members and its organizer. Whoever else has its page open has to ask. */
const looksOn = (competition: Competition): boolean => !competition.is_member && !competition.is_organizer

/** `playing`: the clock of its world is running, which moves it on without a notice to this page. */
function pollEvery(competition: Competition | undefined, playing: boolean): number | false {
  if (!competition || competition.state === 'finished') return false
  const live = competition.market === 'live'
  if (competition.state === 'settling') return live ? LIVE_RESULT_INTERVAL : BUSY_INTERVAL
  if (playing) return BUSY_INTERVAL
  return live || looksOn(competition) ? LIVE_INTERVAL : false
}

/** Members, the organizer and administrators see the standings and the clock; others are refused. */
export const seesStandings = (competition: Competition): boolean => competition.is_member || competition.can_manage

/** The world of a competition that has a clock of its own. */
export function useCompetitionWorld(competition: Competition) {
  return useWorld(competition.market !== 'live' && seesStandings(competition) ? competition.world_id : null, (world) => looksOn(competition) && pollEvery(competition, world?.status === 'running'))
}

export function useCompetition(competitionId: number, playing = false) {
  return useQuery({
    queryKey: competitionKeys.detail(competitionId),
    queryFn: (): Promise<Competition> => unwrap(api.GET('/api/v1/competitions/{competition_id}', { params: { path: { competition_id: competitionId } } })),
    refetchInterval: (query) => pollEvery(query.state.data, playing),
  })
}

export function useCompetitionStandings(competition: Competition | undefined, playing: boolean) {
  const id = competition?.id ?? 0
  return useQuery({
    queryKey: competitionKeys.detail(id, 'standings'),
    queryFn: (): Promise<CompetitionStandings> => unwrap(api.GET('/api/v1/competitions/{competition_id}/standings', { params: { path: { competition_id: id } } })),
    enabled: competition !== undefined && seesStandings(competition),
    // The competition can be over while the standings at hand are still those from before the end.
    refetchInterval: (query) => (competition?.state === 'finished' && query.state.data?.final === false ? BUSY_INTERVAL : pollEvery(competition, playing)),
  })
}

/** Joining and leaving open and close an account and the view of a world. */
function membershipChanged(queryClient: QueryClient): void {
  void queryClient.invalidateQueries({ queryKey: competitionKeys.all })
  void queryClient.invalidateQueries({ queryKey: worldKeys.all })
  void queryClient.invalidateQueries({ queryKey: accountKeys.all })
}

export function useCompetitionMutations() {
  const queryClient = useQueryClient()
  const onSuccess = () => membershipChanged(queryClient)
  const onError = whenUnanswered(onSuccess)
  const path = (competitionId: number) => ({ params: { path: { competition_id: competitionId } } })
  const create = useMutation({
    mutationFn: (body: CompetitionCreate) => unwrap(api.POST('/api/v1/competitions', { body })),
    onSuccess,
    onError,
    // The answer holds the join code: it is shown once and must not stay in memory.
    gcTime: 0,
  })
  const update = useMutation({
    mutationFn: ({ competitionId, body }: { competitionId: number; body: CompetitionUpdate }): Promise<Competition> => unwrap(api.PATCH('/api/v1/competitions/{competition_id}', { ...path(competitionId), body })),
    onSuccess,
  })
  const join = useMutation({
    mutationFn: (competitionId: number): Promise<Competition> => unwrap(api.POST('/api/v1/competitions/{competition_id}/join', path(competitionId))),
    onSuccess,
    onError,
  })
  const findWithCode = useMutation({
    mutationFn: (code: string): Promise<Competition> => unwrap(api.POST('/api/v1/competitions/find', { body: { code } })),
    gcTime: 0,
  })
  const joinWithCode = useMutation({
    mutationFn: (code: string): Promise<Competition> =>
      unwrap(api.POST('/api/v1/competitions/join', { body: { code } })).catch((error: unknown) => {
        // An earlier request joined, and its answer was lost.
        if (isApiError(error) && error.code === 'already_member') return unwrap(api.POST('/api/v1/competitions/find', { body: { code } }))
        throw error
      }),
    onSuccess,
    onError,
    gcTime: 0,
  })
  const leave = useMutation({
    mutationFn: (competitionId: number) => unwrap(api.POST('/api/v1/competitions/{competition_id}/leave', path(competitionId))),
    onSuccess,
    onError,
  })
  const remove = useMutation({
    mutationFn: (competitionId: number) => unwrap(api.DELETE('/api/v1/competitions/{competition_id}', path(competitionId))),
    onSuccess,
  })
  const renewCode = useMutation({
    mutationFn: (competitionId: number) => unwrap(api.POST('/api/v1/competitions/{competition_id}/join-code', path(competitionId))),
    gcTime: 0,
  })
  return { create, update, join, findWithCode, joinWithCode, leave, remove, renewCode }
}
