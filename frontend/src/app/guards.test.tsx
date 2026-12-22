import { screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { ApiError } from '@/lib/api/errors'
import { makeUser, renderRoutes } from '@/test/render'

import { buildRegistry, defineFeature } from './feature'
import { RequireAdmin, RequireAnonymous, RequireAuth, RequireTemporaryPassword } from './guards'

const routes = [
  { element: <RequireAnonymous />, children: [{ path: '/sign-in', element: <p>Sign-in page</p> }] },
  { element: <RequireTemporaryPassword />, children: [{ path: '/new-password', element: <p>New password page</p> }] },
  {
    element: <RequireAuth />,
    children: [
      { path: '/', element: <p>Start page</p> },
      { path: '/trade', element: <p>Trade page</p> },
      { element: <RequireAdmin />, children: [{ path: '/admin', element: <p>Admin page</p> }] },
    ],
  },
]

describe('route guards', () => {
  it('sends a visitor to sign-in and remembers where they were going', () => {
    const { router } = renderRoutes(routes, { path: '/trade?tab=orders', session: { status: 'anonymous', user: null } })
    expect(screen.getByText('Sign-in page')).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/sign-in')
    expect(router.state.location.state).toEqual({ from: '/trade?tab=orders' })
  })

  it('shows the page to a signed-in user', () => {
    renderRoutes(routes, { path: '/trade', session: { status: 'authenticated', user: makeUser() } })
    expect(screen.getByText('Trade page')).toBeInTheDocument()
  })

  it('waits while the session is loading and offers a retry when the server is unreachable', () => {
    const loading = renderRoutes(routes, { path: '/trade', session: { status: 'loading', user: null } })
    expect(screen.getByRole('status', { name: 'Loading your session' })).toBeInTheDocument()
    expect(screen.queryByText('Trade page')).not.toBeInTheDocument()
    loading.unmount()

    renderRoutes(routes, { path: '/trade', session: { status: 'unreachable', user: null, error: new ApiError({ status: 0, code: 'network_error', message: 'Could not reach the server.' }) } })
    expect(screen.getByText('Could not reach the server')).toBeInTheDocument()
    expect(screen.getByText('network_error')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
  })

  it('brings a signed-in user from sign-in back to the page they asked for', () => {
    const { router } = renderRoutes(routes, { path: '/sign-in', session: { status: 'authenticated', user: makeUser() } })
    expect(router.state.location.pathname).toBe('/')
    expect(screen.getByText('Start page')).toBeInTheDocument()
  })

  it('opens nothing but the new password page to a user with a temporary password', () => {
    const user = makeUser({ role: 'admin', must_change_password: true })
    for (const path of ['/', '/trade?tab=orders', '/admin', '/sign-in', '/new-password']) {
      const { router, unmount } = renderRoutes(routes, { path, session: { status: 'authenticated', user, isAdmin: true } })
      expect(router.state.location.pathname).toBe('/new-password')
      expect(screen.getByText('New password page')).toBeInTheDocument()
      unmount()
    }
  })

  it('has no new password page for anybody else', () => {
    const signedIn = renderRoutes(routes, { path: '/new-password', session: { status: 'authenticated', user: makeUser() } })
    expect(signedIn.router.state.location.pathname).toBe('/')
    signedIn.unmount()
    const visitor = renderRoutes(routes, { path: '/new-password', session: { status: 'anonymous', user: null } })
    expect(visitor.router.state.location.pathname).toBe('/sign-in')
  })

  it('keeps non-administrators out of admin routes', () => {
    const user = renderRoutes(routes, { path: '/admin', session: { status: 'authenticated', user: makeUser() } })
    expect(screen.getByText('Administrators only')).toBeInTheDocument()
    expect(screen.queryByText('Admin page')).not.toBeInTheDocument()
    user.unmount()

    renderRoutes(routes, { path: '/admin', session: { status: 'authenticated', user: makeUser({ role: 'admin' }), isAdmin: true } })
    expect(screen.getByText('Admin page')).toBeInTheDocument()
  })
})

describe('feature registry', () => {
  const Icon = () => null
  it('orders navigation and settings and rejects duplicate names', () => {
    const registry = buildRegistry([
      defineFeature({ id: 'settings', nav: [{ id: 'settings', label: 'Settings', to: '/settings', icon: Icon, order: 90 }], settings: [{ id: 'tokens', label: 'API tokens', path: 'tokens', order: 50, element: null }] }),
      defineFeature({ id: 'trade', usesSelection: true, nav: [{ id: 'trade', label: 'Trade', to: '/trade', icon: Icon, order: 30 }], settings: [{ id: 'providers', label: 'Model providers', path: 'providers', order: 30, element: null }] }),
    ])
    expect(registry.nav.map((entry) => entry.id)).toEqual(['trade', 'settings'])
    expect(registry.settings.map((section) => section.id)).toEqual(['providers', 'tokens'])
    expect(registry.usesSelection).toBe(true)
    expect(registry.sidePanel).toBeNull()
    expect(() => buildRegistry([defineFeature({ id: 'a' }), defineFeature({ id: 'a' })])).toThrow(/Two features/)
  })
})
