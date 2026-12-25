/** Administration: users, invites, runtime settings, jobs, the audit log and server statistics. */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, http, unwrap } from '@/lib/api/client'
import type { components } from '@/lib/api/schema'
import { createKeys, metaKeys } from '@/lib/query'

type Schemas = components['schemas']
export type AdminUser = Schemas['AdminUserOut']
export type PasswordReset = Schemas['PasswordResetOut']
export type Invite = Schemas['InviteOut']
export type CreatedInvite = Schemas['InviteCreated']
export type InviteUse = Schemas['InviteUseOut']
export type RuntimeSettings = Schemas['RuntimeSettingsOut']
export type RuntimeSettingsChanges = Schemas['RuntimeSettingsUpdate']
export type AdminJob = Schemas['AdminJobOut']
export type AuditEntry = Schemas['AuditEntryOut']
export type Stats = Schemas['StatsOut']
export type SharedUsage = Schemas['SharedUsageOut']
export type SharedUsageRow = Schemas['SharedUsageRowOut']
export type MarketSource = Schemas['MarketSourceOut']
export type MarketPrices = Schemas['MarketPricesOut']
export type RegistrationMode = RuntimeSettings['registration_mode']
export type JobStatus = AdminJob['status']

export interface Paged<T> {
  items: T[]
  next_cursor?: string | null
}

export const adminKeys = createKeys('admin')

export function useStats() {
  return useQuery({ queryKey: adminKeys.scope('stats'), queryFn: (): Promise<Stats> => unwrap(api.GET('/api/v1/admin/stats')), refetchInterval: 30_000 })
}

export function useAdminUsers(params: { q?: string; cursor?: string; limit?: number }) {
  return useQuery({
    queryKey: adminKeys.scope('users', params),
    queryFn: (): Promise<Paged<AdminUser>> => unwrap(api.GET('/api/v1/admin/users', { params: { query: { q: params.q || undefined, cursor: params.cursor, limit: params.limit ?? 50 } } })),
    placeholderData: keepPreviousData,
  })
}

export interface UserChanges {
  role?: 'admin' | 'user'
  status?: 'active' | 'disabled'
  /** A number sets the user's own allowance, 0 keeps the user off the shared providers; `null` returns the user to the server default. */
  llm_daily_token_limit?: number | null
  /** The administrator's own password; needed with `role: 'admin'`. */
  current_password?: string
}

export function useUserMutations() {
  const queryClient = useQueryClient()
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: adminKeys.scope('users') })
    void queryClient.invalidateQueries({ queryKey: adminKeys.scope('stats') })
  }
  const update = useMutation({
    // Sent untyped: the generated type cannot tell "leave the limit" from "clear the limit" (null).
    mutationFn: ({ id, changes }: { id: number; changes: UserChanges }): Promise<AdminUser> => http.patch<AdminUser>(`/admin/users/${id}`, changes),
    onSuccess: refresh,
    gcTime: 0, // may hold the administrator's password
  })
  const revokeSessions = useMutation({
    mutationFn: (id: number): Promise<Schemas['RevokedSessions']> => unwrap(api.POST('/api/v1/admin/users/{user_id}/revoke-sessions', { params: { path: { user_id: id } } })),
  })
  const resetPassword = useMutation({
    mutationFn: ({ id, password }: { id: number; password: string }): Promise<PasswordReset> =>
      unwrap(api.POST('/api/v1/admin/users/{user_id}/reset-password', { params: { path: { user_id: id } }, body: { current_password: password } })),
    onSuccess: refresh,
    gcTime: 0, // the request and the answer hold passwords
  })
  return { update, revokeSessions, resetPassword }
}

export function useInvites(params: { cursor?: string; limit?: number }) {
  return useQuery({
    queryKey: adminKeys.scope('invites', params),
    queryFn: (): Promise<Paged<Invite>> => unwrap(api.GET('/api/v1/admin/invites', { params: { query: { cursor: params.cursor, limit: params.limit ?? 50 } } })),
    placeholderData: keepPreviousData,
  })
}

/** The accounts made with an invitation, newest first. */
export function useInviteUses(inviteId: number, params: { cursor?: string; limit?: number }) {
  return useQuery({
    queryKey: adminKeys.scope('invites', 'uses', inviteId, params),
    queryFn: (): Promise<Paged<InviteUse>> => unwrap(api.GET('/api/v1/admin/invites/{invite_id}/uses', { params: { path: { invite_id: inviteId }, query: { cursor: params.cursor, limit: params.limit ?? 50 } } })),
    placeholderData: keepPreviousData,
  })
}

export function useInviteMutations() {
  const queryClient = useQueryClient()
  const refresh = () => void queryClient.invalidateQueries({ queryKey: adminKeys.scope('invites') })
  const create = useMutation({
    mutationFn: (input: { note: string; expires_in_hours: number; max_uses: number }): Promise<CreatedInvite> => unwrap(api.POST('/api/v1/admin/invites', { body: input })),
    onSuccess: refresh,
  })
  const revoke = useMutation({
    mutationFn: async (id: number): Promise<void> => {
      await unwrap(api.DELETE('/api/v1/admin/invites/{invite_id}', { params: { path: { invite_id: id } } }))
    },
    onSuccess: refresh,
  })
  return { create, revoke }
}

export function useRuntimeSettings() {
  return useQuery({ queryKey: adminKeys.scope('settings'), queryFn: (): Promise<RuntimeSettings> => unwrap(api.GET('/api/v1/admin/settings')) })
}

export function useUpdateRuntimeSettings() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (changes: RuntimeSettingsChanges): Promise<RuntimeSettings> => unwrap(api.PATCH('/api/v1/admin/settings', { body: changes })),
    onSuccess: (settings) => {
      queryClient.setQueryData(adminKeys.scope('settings'), settings)
      // The registration mode and the demo flag are part of the public description of the server.
      void queryClient.invalidateQueries({ queryKey: metaKeys.all })
    },
  })
}

export function useAdminJobs(params: { status?: JobStatus | ''; kind?: string; cursor?: string; limit?: number }) {
  return useQuery({
    queryKey: adminKeys.scope('jobs', params),
    queryFn: (): Promise<Paged<AdminJob>> => unwrap(api.GET('/api/v1/admin/jobs', { params: { query: { status: params.status || undefined, kind: params.kind || undefined, cursor: params.cursor, limit: params.limit ?? 50 } } })),
    placeholderData: keepPreviousData,
    refetchInterval: (query) => (query.state.data?.items.some((job) => job.status === 'queued' || job.status === 'running') ? 3000 : 30_000),
  })
}

export function useAudit(params: { action?: string; cursor?: string; limit?: number }) {
  return useQuery({
    queryKey: adminKeys.scope('audit', params),
    queryFn: (): Promise<Paged<AuditEntry>> => unwrap(api.GET('/api/v1/admin/audit', { params: { query: { action: params.action || undefined, cursor: params.cursor, limit: params.limit ?? 50 } } })),
    placeholderData: keepPreviousData,
  })
}

/** Who used the shared model providers in the last `days` days, most tokens first. */
export function useSharedUsage(params: { days: number; cursor?: string; limit?: number }) {
  return useQuery({
    queryKey: adminKeys.scope('shared-usage', params),
    queryFn: (): Promise<SharedUsage> => unwrap(api.GET('/api/v1/admin/llm/usage', { params: { query: { days: params.days, cursor: params.cursor, limit: params.limit ?? 50 } } })),
    placeholderData: keepPreviousData,
  })
}

/** Health of the market data sources, in the order they are asked. */
export function useMarketSources() {
  return useQuery({
    queryKey: adminKeys.scope('market-sources'),
    queryFn: (): Promise<MarketSource[]> => unwrap(api.GET('/api/v1/admin/market/providers')),
    refetchInterval: 60_000,
  })
}

/** Ends a source's cool-down: it is asked again at once. */
export function useResetMarketSource() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (name: string): Promise<MarketSource> => unwrap(api.POST('/api/v1/admin/market/providers/{name}/reset', { params: { path: { name } } })),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: adminKeys.scope('market-sources') }),
  })
}

/** Whether the server runs on real or generated prices, why, and what a change would mean. */
export function useMarketPrices() {
  return useQuery({
    queryKey: adminKeys.scope('market-prices'),
    queryFn: (): Promise<MarketPrices> => unwrap(api.GET('/api/v1/admin/market/prices')),
    refetchInterval: 60_000,
  })
}

/** Changes from generated to real prices for good. */
export function useRealPrices() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (): Promise<MarketPrices> => unwrap(api.POST('/api/v1/admin/market/real-prices')),
    // Every price and valuation is another one now.
    onSettled: () => void queryClient.invalidateQueries(),
  })
}
