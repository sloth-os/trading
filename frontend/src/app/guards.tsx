/** Route guards: who may see a route. They render the outlet, a redirect, or an explanation. */
import { Navigate, Outlet, useLocation, type Location } from 'react-router'

import { useSession } from '@/lib/session'
import { EmptyState, ErrorState, LockIcon, Spinner } from '@/ui'

export const SIGN_IN_PATH = '/sign-in'
export const NEW_PASSWORD_PATH = '/new-password'

export interface FromState {
  from?: string
}

/** Where to go after signing in: the page that was asked for, if it is a local path. */
export function returnPath(location: Location): string {
  const from = (location.state as FromState | null)?.from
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
 * Signed-in users only. Visitors are sent to the sign-in page and brought back afterwards. A user with a
 * temporary password has to replace it first: the server answers nothing else until then.
 */
export function RequireAuth() {
  const { status, user } = useSession()
  const location = useLocation()
  if (status === 'authenticated') return user?.must_change_password ? <Navigate to={NEW_PASSWORD_PATH} replace /> : <Outlet />
  if (status === 'anonymous') {
    const from = `${location.pathname}${location.search}${location.hash}`
    return <Navigate to={SIGN_IN_PATH} replace state={{ from } satisfies FromState} />
  }
  return <SessionPending />
}

/** Visitors only (sign-in, registration): a signed-in user is sent to where they were going. */
export function RequireAnonymous() {
  const { status } = useSession()
  const location = useLocation()
  if (status === 'anonymous') return <Outlet />
  if (status === 'authenticated') return <Navigate to={returnPath(location)} replace />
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
