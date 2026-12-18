/** Administration: users, invites, runtime settings, jobs, the audit log and server statistics. */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, http, unwrap } from '@/lib/api/client'
import type { components } from '@/lib/api/schema'
import { createKeys, metaKeys } from '@/lib/query'

type Schemas = components['schemas']
export type AdminUser = Schemas['AdminUserOut']
export type Invite = Schemas['InviteOut']
export type CreatedInvite = Schemas['InviteCreated']
export type RuntimeSettings = Schemas['RuntimeSettingsOut']
export type RuntimeSettingsChanges = Schemas['RuntimeSettingsUpdate']
export type AdminJob = Schemas['AdminJobOut']
export type AuditEntry = Schemas['AuditEntryOut']
export type Stats = Schemas['StatsOut']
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
  /** A number sets the user's own allowance; `null` returns the user to the server default. */
  llm_daily_token_limit?: number | null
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
  })
  const revokeSessions = useMutation({
    mutationFn: (id: number): Promise<Schemas['RevokedSessions']> => unwrap(api.POST('/api/v1/admin/users/{user_id}/revoke-sessions', { params: { path: { user_id: id } } })),
  })
  return { update, revokeSessions }
}

export function useInvites(params: { cursor?: string; limit?: number }) {
  return useQuery({
    queryKey: adminKeys.scope('invites', params),
    queryFn: (): Promise<Paged<Invite>> => unwrap(api.GET('/api/v1/admin/invites', { params: { query: { cursor: params.cursor, limit: params.limit ?? 50 } } })),
    placeholderData: keepPreviousData,
  })
}

export function useInviteMutations() {
  const queryClient = useQueryClient()
  const refresh = () => void queryClient.invalidateQueries({ queryKey: adminKeys.scope('invites') })
  const create = useMutation({
    mutationFn: (input: { note: string; expires_in_hours: number }): Promise<CreatedInvite> => unwrap(api.POST('/api/v1/admin/invites', { body: input })),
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

export interface MarketSource {
  name: string
  fields: Record<string, unknown>
}

/**
 * Health of the market-data sources (`GET /admin/market/providers` of the API design). Servers that do not
 * expose the route answer 404: the result is then `null` and the page shows the data mode only.
 */
export function useMarketSources() {
  return useQuery({
    queryKey: adminKeys.scope('market-sources'),
    queryFn: async (): Promise<MarketSource[] | null> => {
      try {
        const body = await http.get<unknown>('/admin/market/providers')
        const rows = Array.isArray(body) ? body : Array.isArray((body as { items?: unknown }).items) ? (body as { items: unknown[] }).items : []
        return rows.map((row, index) => {
          const fields = (typeof row === 'object' && row !== null ? row : {}) as Record<string, unknown>
          return { name: typeof fields.name === 'string' ? fields.name : `Source ${index + 1}`, fields }
        })
      } catch (error) {
        if (error instanceof Error && 'status' in error && (error as { status: number }).status === 404) return null
        throw error
      }
    },
    retry: false,
    refetchInterval: 60_000,
  })
}

export function resetMarketSource(name: string): Promise<unknown> {
  return http.post(`/admin/market/providers/${encodeURIComponent(name)}/reset`)
}
