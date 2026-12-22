import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, unwrap } from '@/lib/api/client'
import type { CreateTokenRequest } from '@/lib/api/types'
import { authKeys } from '@/lib/query'

export const sessionsKey = authKeys.scope('sessions')
export const tokensKey = authKeys.scope('tokens')

export function useSessions() {
  return useQuery({ queryKey: sessionsKey, queryFn: () => unwrap(api.GET('/api/v1/auth/sessions')) })
}

export function useRevokeSession() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (sessionId: number) => {
      await api.DELETE('/api/v1/auth/sessions/{session_id}', { params: { path: { session_id: sessionId } } })
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: sessionsKey }),
  })
}

export function useTokens() {
  return useQuery({ queryKey: tokensKey, queryFn: () => unwrap(api.GET('/api/v1/auth/tokens')) })
}

export function useCreateToken() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: (body: CreateTokenRequest) => unwrap(api.POST('/api/v1/auth/tokens', { body })),
    gcTime: 0, // the request holds the password, the answer the token
    onSettled: () => queryClient.invalidateQueries({ queryKey: tokensKey }),
  })
}

export function useRevokeToken() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: async (tokenId: number) => {
      await api.DELETE('/api/v1/auth/tokens/{token_id}', { params: { path: { token_id: tokenId } } })
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: tokensKey }),
  })
}
