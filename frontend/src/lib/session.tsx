/**
 * The signed-in user. `GET /auth/me` is the bootstrap: it returns the profile, the preferences and the CSRF
 * token (kept in memory only). The session cookie itself is HttpOnly and never visible to scripts.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { createContext, Fragment, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import { api, http, setCsrfToken, setStaleTokenHandler, setUnauthorizedHandler, unwrap } from './api/client'
import { ApiError } from './api/errors'
import type { LoginRequest, Me, PasswordChangeResult, Preferences, ProfileUpdate, RegisterRequest, User } from './api/types'
import { authKeys, readAgain } from './query'
import { eventStream } from './stream/eventStream'

export type SessionStatus = 'loading' | 'authenticated' | 'anonymous' | 'unreachable'

/** The session that ended in this page: the user it belonged to, and whether they signed out themselves. */
export interface EndedSession {
  userId: number
  signedOut: boolean
}

/** A finished sign-in. */
export interface SignedIn {
  user: User
  /** Attempts that failed since the previous sign-in. The server tells this once. */
  failedSignIns: number
}

export interface SessionValue {
  status: SessionStatus
  user: User | null
  isAdmin: boolean
  /** Set while nobody is signed in, when somebody was before in this page. */
  ended: EndedSession | null
  /** Set when the bootstrap request failed for a reason other than "not signed in". */
  error: ApiError | null
  /** Ask the server again (after an `unreachable` state, or to pick up profile changes). */
  refresh: () => Promise<void>
  signIn: (credentials: LoginRequest) => Promise<SignedIn>
  register: (input: RegisterRequest) => Promise<User>
  signOut: () => Promise<void>
  /** The changes of one user are sent one after the other, so that the answer to an older one never replaces a newer one. */
  updateProfile: (patch: ProfileUpdate) => Promise<User>
  /** Signs out every other session and, unless told otherwise, ends the API tokens. */
  changePassword: (currentPassword: string, newPassword: string, options?: { keepTokens?: boolean }) => Promise<PasswordChangeResult>
  deleteAccount: (password: string) => Promise<void>
}

const SessionContext = createContext<SessionValue | null>(null)
export const ME_KEY = authKeys.scope('me')

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** Validate an `AuthState` answer (`{user, csrf_token}`) before trusting it as the session. */
export function normalizeMe(raw: unknown): Me | null {
  if (!isRecord(raw) || !isRecord(raw.user)) return null
  const source = raw.user
  if (typeof source.id !== 'number' || typeof source.username !== 'string') return null
  const user: User = {
    id: source.id,
    username: source.username,
    email: typeof source.email === 'string' ? source.email : null,
    display_name: typeof source.display_name === 'string' ? source.display_name : '',
    role: source.role === 'admin' ? 'admin' : 'user',
    locale: typeof source.locale === 'string' ? source.locale : 'en',
    settings: isRecord(source.settings) ? source.settings : {},
    created_at: typeof source.created_at === 'string' ? source.created_at : '',
    last_login_at: typeof source.last_login_at === 'string' ? source.last_login_at : null,
    must_change_password: source.must_change_password === true,
  }
  return { user, csrf_token: typeof raw.csrf_token === 'string' ? raw.csrf_token : '' }
}

/** The preferences stored in the profile's free-form `settings`. */
export function preferencesOf(user: User | null | undefined): Preferences {
  const source = user?.settings ?? {}
  const preferences: Preferences = {}
  if (source.theme === 'light' || source.theme === 'dark' || source.theme === 'system') preferences.theme = source.theme
  if (source.color_convention === 'green_up' || source.color_convention === 'red_up') preferences.color_convention = source.color_convention
  if (typeof source.timezone === 'string') preferences.timezone = source.timezone
  if (typeof source.order_remarks === 'boolean') preferences.order_remarks = source.order_remarks
  return preferences
}

async function fetchMe(signal: AbortSignal): Promise<Me | null> {
  try {
    const me = normalizeMe(await unwrap(api.GET('/api/v1/auth/me', { signal })))
    signal.throwIfAborted()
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

const leaving = new Set<() => void>()

/** `listener` runs when the user of this page leaves, whatever ended the session, before anybody else can be signed in. */
export function onUserLeft(listener: () => void): () => void {
  leaving.add(listener)
  return () => void leaving.delete(listener)
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient()
  const dropPrivateData = useCallback(() => {
    queryClient.removeQueries({ predicate: (q) => q.queryKey[0] !== 'meta' && q.queryKey !== ME_KEY })
    for (const listener of leaving) listener()
  }, [queryClient])
  /** Reads the session again. The cookie is shared by all tabs, so the answer can be another user's session. */
  const loadMe = useCallback(async ({ signal }: { signal: AbortSignal }): Promise<Me | null> => {
    const previous = queryClient.getQueryData<Me | null>(ME_KEY)
    // Signing in again replaces the cookie: "nobody" can be the answer to the old one, so it is asked for twice.
    const next = (await fetchMe(signal)) ?? (previous ? await fetchMe(signal) : null)
    if (previous && previous.user.id !== next?.user.id) dropPrivateData()
    return next
  }, [queryClient, dropPrivateData])
  const query = useQuery({
    queryKey: ME_KEY,
    queryFn: loadMe,
    staleTime: Infinity,
    gcTime: Infinity,
    // Another tab may have signed in as someone else in the meantime.
    refetchOnWindowFocus: (q) => (q.state.data ? 'always' : false),
    retry: (count, error) => !(error instanceof ApiError && error.status >= 400 && error.status < 500) && count < 2,
  })
  const me = query.data ?? null
  const userId = me?.user.id ?? null
  const mustChangePassword = me?.user.must_change_password ?? false
  // A direct change of user starts the page anew: drafts and open conversations belong to the previous one.
  const [seen, setSeen] = useState({ userId, changes: 0, previous: null as number | null })
  if (seen.userId !== userId) setSeen({ userId, changes: seen.changes + (seen.userId !== null && userId !== null ? 1 : 0), previous: seen.userId })
  /** The user who signed out here, as opposed to one whose session expired or was revoked. */
  const [signedOut, setSignedOut] = useState<number | null>(null)

  /** Records what a request just established. A read still on its way was answered before that: it is dropped. */
  const putMe = useCallback(
    (next: Me | null) => {
      void queryClient.cancelQueries({ queryKey: ME_KEY, exact: true })
      setCsrfToken(next?.csrf_token || null)
      queryClient.setQueryData(ME_KEY, next)
    },
    [queryClient],
  )

  const applyMe = useCallback(
    (raw: unknown): Me | null => {
      const next = normalizeMe(raw)
      if (next) {
        setSignedOut(null)
        putMe(next)
      }
      return next
    },
    [putMe],
  )

  /** `owner` is the user who leaves. */
  const leave = useCallback(
    (owner: number | null) => {
      setSignedOut(owner)
      // Drop everything that belonged to the previous user, then record "signed out". The event stream ends with
      // the user id (below): ending it here would render views that then read their dropped data again.
      dropPrivateData()
      putMe(null)
    },
    [putMe, dropPrivateData],
  )

  /** Send a request of the session. Without an answer the session itself tells what became of it: it is read again first. */
  const ask = useCallback(
    async <T,>(request: () => Promise<T>): Promise<T> => {
      try {
        return await request()
      } catch (error) {
        await readAgain(queryClient, error)
        throw error
      }
    },
    [queryClient],
  )

  /**
   * Send a request that ends the session. The server closes the event streams of the session before the answer arrives,
   * and this page would take that for a session that somebody else ended. So it stops listening first.
   */
  const endSession = useCallback(
    async <T,>(request: () => Promise<T>): Promise<T> => {
      const listening = eventStream.status !== 'idle'
      eventStream.stop()
      try {
        return await request()
      } catch (error) {
        if (listening) eventStream.start(queryClient, { again: true })
        throw error
      }
    },
    [queryClient],
  )

  const refetchMe = query.refetch
  // A 401 on any request: the session ended elsewhere (expired, revoked), or the request was still under way with
  // the cookie of a session that signing in again has replaced. The server is asked which, and its answer decides.
  useEffect(
    () =>
      setUnauthorizedHandler(() => {
        if (queryClient.getQueryData(ME_KEY)) void refetchMe({ cancelRefetch: false })
      }),
    [queryClient, refetchMe],
  )

  useEffect(() => setStaleTokenHandler(() => void refetchMe()), [refetchMe])

  // Two windows side by side never become hidden, so the visibility check of the query client is not enough.
  useEffect(() => {
    if (userId === null) return
    const check = () => void refetchMe({ cancelRefetch: false })
    window.addEventListener('focus', check)
    return () => window.removeEventListener('focus', check)
  }, [userId, refetchMe])

  // One event stream per tab while signed in. The server ends the stream of a session that is over, and an
  // EventSource does not tell why it failed: the session is read again, which signs an idle tab out.
  useEffect(() => {
    if (userId === null || mustChangePassword) return // refused until the user has replaced a temporary password
    const unsubscribe = eventStream.onStatus((status) => {
      if (status === 'reconnecting') void refetchMe({ cancelRefetch: false })
    })
    eventStream.start(queryClient)
    return () => {
      unsubscribe()
      eventStream.stop()
    }
  }, [userId, mustChangePassword, queryClient, refetchMe])

  const lastProfileUpdate = useRef<{ owner: number | undefined; done: Promise<unknown> } | null>(null)
  const updateProfile = useCallback(
    (patch: ProfileUpdate): Promise<User> => {
      const session = () => queryClient.getQueryData<Me | null>(ME_KEY)
      const owner = session()?.user.id
      const before = lastProfileUpdate.current?.owner === owner ? lastProfileUpdate.current?.done : undefined
      const update = (before ?? Promise.resolve()).then(async () => {
        // While this change waited for its turn, its user may have left: it must not reach the next one's profile.
        if (session()?.user.id !== owner) throw new ApiError({ status: 401, code: 'not_authenticated', message: 'You are not signed in any more. The change was not saved.' })
        const user = await unwrap(api.PATCH('/api/v1/auth/me', { body: patch })).catch((error: unknown) => {
          // Perhaps only the answer was lost, and another window may have changed the profile: the server is asked what it holds.
          if (session()?.user.id === owner) void refetchMe()
          throw error
        })
        const current = session()
        // By now somebody else may be signed in, or nobody.
        if (current?.user.id === user.id) putMe({ ...current, user })
        return user
      })
      lastProfileUpdate.current = { owner, done: update.catch(() => undefined) }
      return update
    },
    [queryClient, putMe, refetchMe],
  )

  const value = useMemo<SessionValue>(() => {
    const loadAfterAuth = async (raw: unknown): Promise<User> => {
      // The token in the answer is used when present; `GET /auth/me` stays the single source for the rest.
      const direct = applyMe(raw)
      if (direct?.csrf_token) return direct.user
      const fresh = await queryClient.fetchQuery({ queryKey: ME_KEY, queryFn: loadMe, staleTime: 0 })
      if (!fresh) throw new ApiError({ status: 401, code: 'not_authenticated', message: 'Sign-in did not start a session. Check that cookies are allowed for this site.' })
      return fresh.user
    }
    const error = query.error instanceof ApiError ? query.error : query.error ? new ApiError({ status: 0, code: 'network_error', message: 'Could not reach the server.' }) : null
    // Whoever was signed out stays so, with what is written in the form, when nobody answers the next time.
    const status: SessionStatus = me ? 'authenticated' : query.isPending ? 'loading' : query.data === undefined ? 'unreachable' : 'anonymous'
    const present = () => queryClient.getQueryData<Me | null>(ME_KEY)?.user ?? null
    /** A request after which the session is over, whether its answer arrives or the server says so when it is asked. */
    const end = async (request: () => Promise<unknown>) => {
      const owner = present()?.id ?? null
      try {
        await ask(() => endSession(request))
      } catch (error) {
        // After any other failure the cookie is still valid, and a sign-in page would leave the session open for the
        // next person at this browser.
        if (present()) throw error
      }
      leave(owner)
    }
    return {
      status,
      user: me?.user ?? null,
      isAdmin: me?.user.role === 'admin',
      ended: me || seen.previous === null ? null : { userId: seen.previous, signedOut: signedOut === seen.previous },
      error: me ? null : error,
      refresh: async () => {
        await refetchMe()
      },
      signIn: async (credentials) => {
        const answer = await ask(() => unwrap(api.POST('/api/v1/auth/login', { body: credentials })))
        return { user: await loadAfterAuth(answer), failedSignIns: answer.failed_sign_ins }
      },
      register: async (input) => loadAfterAuth(await ask(() => unwrap(api.POST('/api/v1/auth/register', { body: input })))),
      signOut: () =>
        end(() =>
          api.POST('/api/v1/auth/logout').catch((error: unknown) => {
            // A session that is already over is fine.
            if (!(error instanceof ApiError && error.isUnauthenticated)) throw error
          }),
        ),
      updateProfile,
      changePassword: async (currentPassword, newPassword, { keepTokens = false } = {}) => {
        const body = { current_password: currentPassword, new_password: newPassword, revoke_tokens: !keepTokens }
        const before = present()
        try {
          const result = await ask(() => unwrap(api.POST('/api/v1/auth/password', { body })))
          const current = queryClient.getQueryData<Me | null>(ME_KEY)
          if (current?.user.must_change_password && current.user.id === before?.id) putMe({ ...current, user: { ...current.user, must_change_password: false } })
          return result
        } catch (error) {
          // The temporary password is replaced: only the answer was lost.
          if (before?.must_change_password && present()?.id === before.id && !present()?.must_change_password) return { revoked_sessions: 0, revoked_tokens: 0 }
          throw error
        }
      },
      deleteAccount: (password) => end(() => http.delete('/auth/me', { body: { password } })),
    }
  }, [me, query.isPending, query.data, query.error, refetchMe, applyMe, putMe, loadMe, leave, ask, endSession, updateProfile, queryClient, seen.previous, signedOut])

  return (
    <SessionContext.Provider value={value}>
      <Fragment key={seen.changes}>{children}</Fragment>
    </SessionContext.Provider>
  )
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
    ended: null,
    isAdmin: value.user?.role === 'admin',
    error: null,
    refresh: async () => {},
    signIn: noop,
    register: noop,
    signOut: async () => {},
    updateProfile: noop,
    changePassword: async () => ({ revoked_sessions: 0, revoked_tokens: 0 }),
    deleteAccount: async () => {},
    ...value,
  }
  return <SessionContext.Provider value={full}>{children}</SessionContext.Provider>
}
