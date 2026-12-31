/** Route guards: who may see a route. They render the outlet, a redirect, or an explanation. */
import { Navigate, Outlet, useLocation, type Location } from 'react-router'

import type { User } from '@/lib/api/types'
import { useSession } from '@/lib/session'
import { ConfirmProvider, EmptyState, ErrorState, LockIcon, Spinner } from '@/ui'

export const SIGN_IN_PATH = '/sign-in'
export const NEW_PASSWORD_PATH = '/new-password'

export interface FromState {
  from?: string
  /** The user whose session ended on that page: the way back is theirs only. */
  userId?: number
}

/**
 * Where to go after signing in: the page that was asked for, if it is a local path and was not left behind by
 * somebody else whose session ended there.
 */
export function returnPath(location: Location, user: User | null): string {
  const { from, userId } = (location.state as FromState | null) ?? {}
  if (userId !== undefined && userId !== user?.id) return '/'
  return typeof from === 'string' && from.startsWith('/') && !from.startsWith('//') && !from.startsWith(SIGN_IN_PATH) ? from : '/'
}

function FullPage({ children }: { children: React.ReactNode }) {
  return <main className="flex min-h-dvh items-center justify-center bg-bg p-6">{children}</main>
}

function SessionPending() {
  const { status, error, refresh } = useSession()
  if (status === 'unreachable') {
    return (
      <FullPage>
        <ErrorState error={error} title="Could not reach the server" onRetry={() => void refresh()} />
      </FullPage>
    )
  }
  return (
    <FullPage>
      <Spinner label="Loading your session" size={24} />
    </FullPage>
  )
}

/**
 * Signed-in users only. Visitors are sent to the sign-in page and brought back afterwards, and so is a user whose
 * session expired. After signing out, the next person starts on the dashboard. A user with a temporary password has
 * to replace it first: the server answers nothing else until then.
 */
export function RequireAuth() {
  const { status, user, ended } = useSession()
  const location = useLocation()
  if (status === 'authenticated') {
    if (user?.must_change_password) return <Navigate to={NEW_PASSWORD_PATH} replace />
    // A question that is still open goes with the page of the user it was put to.
    return (
      <ConfirmProvider>
        <Outlet />
      </ConfirmProvider>
    )
  }
  if (status === 'anonymous') {
    if (ended?.signedOut) return <Navigate to={SIGN_IN_PATH} replace />
    const from = `${location.pathname}${location.search}${location.hash}`
    const state: FromState = ended ? { from, userId: ended.userId } : { from }
    return <Navigate to={SIGN_IN_PATH} replace state={state} />
  }
  return <SessionPending />
}

/** Visitors only (sign-in, registration): a signed-in user is sent to where they were going. */
export function RequireAnonymous() {
  const { status, user } = useSession()
  const location = useLocation()
  if (status === 'anonymous') return <Outlet />
  if (status === 'authenticated') return <Navigate to={returnPath(location, user)} replace />
  return <SessionPending />
}

/** Signed-in users who still have to replace a temporary password. Everybody else has nothing to do here. */
export function RequireTemporaryPassword() {
  const { status, user } = useSession()
  if (status === 'authenticated') return user?.must_change_password ? <Outlet /> : <Navigate to="/" replace />
  if (status === 'anonymous') return <Navigate to={SIGN_IN_PATH} replace />
  return <SessionPending />
}

/** Administrators only. Use inside `RequireAuth`. Other users get an explanation, not a redirect. */
export function RequireAdmin() {
  const { isAdmin } = useSession()
  if (isAdmin) return <Outlet />
  return (
    <EmptyState
      icon={<LockIcon size={28} />}
      title="Administrators only"
      description="Your account does not have access to this page. Ask an administrator of this server if you need it."
    />
  )
}
