/** Model providers: the user's own endpoints, the shared system providers and the usage ledger. */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/lib/api/client'
import type { components } from '@/lib/api/schema'
import { createKeys } from '@/lib/query'

type Schemas = components['schemas']
export type Provider = Schemas['ProviderOut']
export type Preset = Schemas['PresetOut']
export type ConnectionResult = Schemas['ConnectionOut']
export type CapabilityReport = Schemas['CapabilityProbeOut']
export type Usage = Schemas['UsageOut']
export type UsageBucket = Schemas['UsageBucketOut']
export type ProviderCreate = Schemas['ProviderIn'] & { shared?: boolean }
export type ProviderChanges = Schemas['ProviderPatch'] & { shared?: boolean | null }
export type ProbeRequest = Schemas['ProbeIn']
export type Protocol = 'openai' | 'anthropic'

/** `user`: the signed-in user's own providers. `system`: the shared providers an administrator manages. */
export type ProviderScope = 'user' | 'system'

export const providerKeys = createKeys('llm-providers')
export const usageKeys = createKeys('llm-usage')

export function usePresets(enabled = true) {
  return useQuery({ queryKey: providerKeys.scope('presets'), queryFn: (): Promise<Preset[]> => unwrap(api.GET('/api/v1/llm/presets')), staleTime: Infinity, enabled })
}

/** The providers the user can use: their own, the shared ones and the demo model. */
export function useProviders(scope: ProviderScope = 'user') {
  return useQuery({
    queryKey: providerKeys.list({ scope }),
    queryFn: (): Promise<Provider[]> => (scope === 'system' ? unwrap(api.GET('/api/v1/admin/llm/providers')) : unwrap(api.GET('/api/v1/llm/providers'))),
    // The pages name the provider that gets what is written: a change in another tab shows as soon as this one is looked at.
    staleTime: 0,
  })
}

export type UsageRange = '7d' | '30d' | '90d'

export function useUsage(range: UsageRange) {
  return useQuery({ queryKey: usageKeys.list({ range }), queryFn: (): Promise<Usage> => unwrap(api.GET('/api/v1/llm/usage', { params: { query: { range } } })) })
}

export function useProviderMutations(scope: ProviderScope = 'user') {
  const queryClient = useQueryClient()
  const refresh = () => void queryClient.invalidateQueries({ queryKey: providerKeys.all })
  const create = useMutation({
    mutationFn: (body: ProviderCreate): Promise<Provider> => (scope === 'system' ? unwrap(api.POST('/api/v1/admin/llm/providers', { body: { ...body, shared: body.shared ?? true } })) : unwrap(api.POST('/api/v1/llm/providers', { body }))),
    onSuccess: refresh,
  })
  const update = useMutation({
    mutationFn: ({ id, changes }: { id: number; changes: ProviderChanges }): Promise<Provider> =>
      scope === 'system'
        ? unwrap(api.PATCH('/api/v1/admin/llm/providers/{provider_id}', { params: { path: { provider_id: id } }, body: changes }))
        : unwrap(api.PATCH('/api/v1/llm/providers/{provider_id}', { params: { path: { provider_id: id } }, body: changes })),
    onSuccess: refresh,
  })
  const remove = useMutation({
    mutationFn: async (id: number): Promise<void> => {
      if (scope === 'system') await unwrap(api.DELETE('/api/v1/admin/llm/providers/{provider_id}', { params: { path: { provider_id: id } } }))
      else await unwrap(api.DELETE('/api/v1/llm/providers/{provider_id}', { params: { path: { provider_id: id } } }))
    },
    onSuccess: refresh,
  })
  /** Test a saved provider through the production code path. */
  const test = useMutation({
    mutationFn: (id: number): Promise<ConnectionResult> =>
      scope === 'system'
        ? unwrap(api.POST('/api/v1/admin/llm/providers/{provider_id}/test', { params: { path: { provider_id: id } } }))
        : unwrap(api.POST('/api/v1/llm/providers/{provider_id}/test', { params: { path: { provider_id: id } } })),
    onSettled: refresh,
  })
  /** Test a protocol, URL and key before anything is saved. */
  const probe = useMutation({ mutationFn: (body: ProbeRequest): Promise<ConnectionResult> => unwrap(api.POST('/api/v1/llm/providers/probe', { body })) })
  const capabilities = useMutation({
    mutationFn: (id: number): Promise<CapabilityReport> => unwrap(api.POST('/api/v1/llm/providers/{provider_id}/capabilities', { params: { path: { provider_id: id } } })),
    onSettled: refresh,
  })
  return { create, update, remove, test, probe, capabilities }
}
