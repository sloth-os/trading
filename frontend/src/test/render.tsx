/** Test helpers: render a component or a route tree with the application's providers and a fixed session. */
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query'
import { render, type RenderResult } from '@testing-library/react'
import type { ReactElement, ReactNode } from 'react'
import { createMemoryRouter, type RouteObject } from 'react-router'
import { RouterProvider } from 'react-router/dom'

import type { User } from '@/lib/api/types'
import { forgetKept } from '@/lib/kept'
import { StaticPreferencesProvider, type PreferencesValue } from '@/lib/preferences'
import { createQueryClient } from '@/lib/query'
import { StaticSessionProvider, type SessionValue } from '@/lib/session'
import { ConfirmProvider, ToastProvider } from '@/ui'

export function makeUser(overrides: Partial<User> = {}): User {
  return {
    id: 7,
    username: 'alice',
    display_name: 'Alice',
    email: null,
    role: 'user',
    locale: 'en',
    settings: {},
    created_at: '2026-01-02T10:00:00Z',
    last_login_at: '2026-03-01T09:00:00Z',
    must_change_password: false,
    ...overrides,
  }
}

export interface ProviderOptions {
  session?: Partial<SessionValue>
  preferences?: Partial<PreferencesValue>
  queryClient?: QueryClient
}

export function createTestQueryClient(): QueryClient {
  return createQueryClient({ queries: { retry: false, gcTime: Infinity }, mutations: { retry: false } })
}

export function TestProviders({ children, session = {}, preferences = {}, queryClient }: ProviderOptions & { children: ReactNode }) {
  return (
    <QueryClientProvider client={queryClient ?? createTestQueryClient()}>
      <StaticSessionProvider value={session}>
        <StaticPreferencesProvider value={preferences}>
          <ToastProvider>
            <ConfirmProvider>{children}</ConfirmProvider>
          </ToastProvider>
        </StaticPreferencesProvider>
      </StaticSessionProvider>
    </QueryClientProvider>
  )
}

export function renderWithProviders(ui: ReactElement, options: ProviderOptions = {}): RenderResult {
  return render(<TestProviders {...options}>{ui}</TestProviders>)
}

/** Render routes in a memory router, as a new tab does: `renderRoutes([{ path: '/', element: <Page /> }], { path: '/' })`. */
export function renderRoutes(routes: RouteObject[], options: ProviderOptions & { path?: string } = {}) {
  forgetKept()
  const router = createMemoryRouter(routes, { initialEntries: [options.path ?? '/'] })
  const result = render(
    <TestProviders {...options}>
      <RouterProvider router={router} />
    </TestProviders>,
  )
  return { ...result, router }
}
