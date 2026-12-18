/**
 * The signed-in user. `GET /auth/me` is the bootstrap: it returns the profile, the preferences and the CSRF
 * token (kept in memory only). The session cookie itself is HttpOnly and never visible to scripts.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { createContext, useCallback, useContext, useEffect, useMemo, type ReactNode } from 'react'

import { api, http, setCsrfToken, setUnauthorizedHandler, unwrap } from './api/client'
import { ApiError } from './api/errors'
import type { LoginRequest, Me, Preferences, RegisterRequest, UpdateMeRequest, User } from './api/types'
import { authKeys } from './query'
import { eventStream } from './stream/eventStream'

export type SessionStatus = 'loading' | 'authenticated' | 'anonymous' | 'unreachable'

export interface SessionValue {
  status: SessionStatus
  user: User | null
  isAdmin: boolean
  /** Set when the bootstrap request failed for a reason other than "not signed in". */
  error: ApiError | null
  /** Ask the server again (after an `unreachable` state, or to pick up profile changes). */
  refresh: () => Promise<void>
  signIn: (credentials: LoginRequest) => Promise<User>
  register: (input: RegisterRequest) => Promise<User>
  signOut: () => Promise<void>
  updateProfile: (patch: UpdateMeRequest) => Promise<User>
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>
  deleteAccount: (password: string) => Promise<void>
}

const SessionContext = createContext<SessionValue | null>(null)
export const ME_KEY = authKeys.scope('me')

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/**
 * Accept the documented shape (`{user, csrf_token}`) and a flat profile with the token beside it, and
 * preferences under either `preferences` or `settings`, so a small server-side naming difference does not
 * lock people out of the client.
 */
export function normalizeMe(raw: unknown): Me | null {
  if (!isRecord(raw)) return null
  const source = isRecord(raw.user) ? raw.user : raw
  if (typeof source.id !== 'number' || typeof source.username !== 'string') return null
  const prefsSource = isRecord(source.preferences) ? source.preferences : isRecord(source.settings) ? source.settings : {}
  const preferences: Preferences = {}
  if (prefsSource.theme === 'light' || prefsSource.theme === 'dark' || prefsSource.theme === 'system') preferences.theme = prefsSource.theme
  if (prefsSource.color_convention === 'green_up' || prefsSource.color_convention === 'red_up') {
    preferences.color_convention = prefsSource.color_convention
  }
  if (typeof prefsSource.timezone === 'string' || prefsSource.timezone === null) preferences.timezone = prefsSource.timezone
  const csrf = typeof raw.csrf_token === 'string' ? raw.csrf_token : typeof source.csrf_token === 'string' ? source.csrf_token : ''
  const user: User = {
    id: source.id,
    username: source.username,
    email: typeof source.email === 'string' ? source.email : null,
    display_name: typeof source.display_name === 'string' ? source.display_name : '',
    role: source.role === 'admin' ? 'admin' : 'user',
    status: source.status === 'disabled' ? 'disabled' : 'active',
    locale: typeof source.locale === 'string' ? source.locale : 'en',
    preferences,
    created_at: typeof source.created_at === 'string' ? source.created_at : '',
    last_login_at: typeof source.last_login_at === 'string' ? source.last_login_at : null,
  }
  return { user, csrf_token: csrf }
}

async function fetchMe(): Promise<Me | null> {
  try {
    const me = normalizeMe(await unwrap(api.GET('/auth/me')))
    setCsrfToken(me?.csrf_token || null)
    return me
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      setCsrfToken(null)
      return null
    }
    throw error
  }
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient()
  const query = useQuery({
    queryKey: ME_KEY,
    queryFn: fetchMe,
    staleTime: Infinity,
    gcTime: Infinity,
    refetchOnWindowFocus: false,
    retry: (count, error) => !(error instanceof ApiError && error.status >= 400 && error.status < 500) && count < 2,
  })
  const me = query.data ?? null
  const userId = me?.user.id ?? null

  const applyMe = useCallback(
    (raw: unknown): Me | null => {
      const next = normalizeMe(raw)
      if (next) {
        setCsrfToken(next.csrf_token || null)
        queryClient.setQueryData(ME_KEY, next)
      }
      return next
    },
    [queryClient],
  )

  const forget = useCallback(() => {
    setCsrfToken(null)
    eventStream.stop()
    // Drop everything that belonged to the previous user, then record "signed out".
    queryClient.removeQueries({ predicate: (q) => q.queryKey[0] !== 'meta' && q.queryKey !== ME_KEY })
    queryClient.setQueryData(ME_KEY, null)
  }, [queryClient])

  // A 401 on any request means the session ended elsewhere (expired, revoked): sign out locally.
  useEffect(
    () =>
      setUnauthorizedHandler(() => {
        if (queryClient.getQueryData(ME_KEY)) forget()
      }),
    [queryClient, forget],
  )

  // One event stream per tab while signed in.
  useEffect(() => {
    if (userId === null) return
    eventStream.start(queryClient)
    return () => eventStream.stop()
  }, [userId, queryClient])

  const refetchMe = query.refetch
  const value = useMemo<SessionValue>(() => {
    const loadAfterAuth = async (raw: unknown): Promise<User> => {
      // The token in the answer is used when present; `GET /auth/me` stays the single source for the rest.
      const direct = applyMe(raw)
      if (direct?.csrf_token) return direct.user
      const fresh = await queryClient.fetchQuery({ queryKey: ME_KEY, queryFn: fetchMe, staleTime: 0 })
      if (!fresh) throw new ApiError({ status: 401, code: 'not_authenticated', message: 'Sign-in did not start a session. Check that cookies are allowed for this site.' })
      return fresh.user
    }
    const error = query.error instanceof ApiError ? query.error : query.error ? new ApiError({ status: 0, code: 'network_error', message: 'Could not reach the server.' }) : null
    const status: SessionStatus = me ? 'authenticated' : query.isPending ? 'loading' : query.isError ? 'unreachable' : 'anonymous'
    return {
      status,
      user: me?.user ?? null,
      isAdmin: me?.user.role === 'admin',
      error: me ? null : error,
      refresh: async () => {
        await refetchMe()
      },
      signIn: async (credentials) => loadAfterAuth(await unwrap(api.POST('/auth/login', { body: credentials }))),
      register: async (input) => loadAfterAuth(await unwrap(api.POST('/auth/register', { body: input }))),
      signOut: async () => {
        try {
          await api.POST('/auth/logout')
        } catch (error) {
          // Already signed out server-side is fine; anything else still ends the local session.
          if (!(error instanceof ApiError)) throw error
        } finally {
          forget()
        }
      },
      updateProfile: async (patch) => {
        const raw = await unwrap(api.PATCH('/auth/me', { body: patch }))
        const next = normalizeMe(raw)
        if (next) {
          // Keep the current token when the answer does not repeat it.
          const current = queryClient.getQueryData<Me | null>(ME_KEY)
          const merged: Me = { user: next.user, csrf_token: next.csrf_token || current?.csrf_token || '' }
          queryClient.setQueryData(ME_KEY, merged)
          return merged.user
        }
        const fresh = await queryClient.fetchQuery({ queryKey: ME_KEY, queryFn: fetchMe, staleTime: 0 })
        if (!fresh) throw new ApiError({ status: 401, code: 'not_authenticated', message: 'You are not signed in.' })
        return fresh.user
      },
      changePassword: async (currentPassword, newPassword) => {
        await api.POST('/auth/password', { body: { current_password: currentPassword, new_password: newPassword } })
      },
      deleteAccount: async (password) => {
        await http.delete('/auth/me', { body: { password } })
        forget()
      },
    }
  }, [me, query.isPending, query.isError, query.error, refetchMe, applyMe, forget, queryClient])

  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>
}

export function useSession(): SessionValue {
  const value = useContext(SessionContext)
  if (!value) throw new Error('useSession must be used inside <SessionProvider>')
  return value
}

/** The signed-in user; throws when used outside a signed-in route (use it below `RequireAuth`). */
export function useUser(): User {
  const { user } = useSession()
  if (!user) throw new Error('useUser must be used on a signed-in route')
  return user
}

/** Test and story helper: provide a fixed session without a server. */
export function StaticSessionProvider({ value, children }: { value: Partial<SessionValue>; children: ReactNode }) {
  const noop = async () => {
    throw new Error('not available in a static session')
  }
  const full: SessionValue = {
    status: value.user ? 'authenticated' : 'anonymous',
    user: null,
    isAdmin: value.user?.role === 'admin',
    error: null,
    refresh: async () => {},
    signIn: noop,
    register: noop,
    signOut: async () => {},
    updateProfile: noop,
    changePassword: async () => {},
    deleteAccount: async () => {},
    ...value,
  }
  return <SessionContext.Provider value={full}>{children}</SessionContext.Provider>
}
