import { QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { apiError, mockApi } from '@/features/trade/testing'
import { api, unwrap } from '@/lib/api/client'
import { SessionProvider, useSession } from '@/lib/session'
import { createTestQueryClient, makeUser } from '@/test/render'

import { RequireAnonymous, RequireAuth } from './guards'

const users = { alice: makeUser({ id: 1, username: 'alice' }), bob: makeUser({ id: 2, username: 'bob' }) }
type Name = keyof typeof users

class SilentSource {
  addEventListener(): void {}
  close(): void {}
}

beforeEach(() => vi.stubGlobal('EventSource', SilentSource))
afterEach(() => vi.unstubAllGlobals())

function Page({ name }: { name: string }) {
  const { signOut } = useSession()
  return (
    <>
      <p>{name}</p>
      <button onClick={() => void signOut()}>Sign out</button>
      <button onClick={() => void unwrap(api.GET('/api/v1/watchlists')).catch(() => {})}>Read</button>
    </>
  )
}

function SignIn() {
  const { signIn } = useSession()
  return (Object.keys(users) as Name[]).map((name) => (
    <button key={name} onClick={() => void signIn({ username: name, password: 'x' })}>
      Sign in as {name}
    </button>
  ))
}

function open(path: string) {
  let current: Name | null = 'alice'
  mockApi((call) => {
    const answer = () => (current ? { body: { user: users[current], csrf_token: `token-${current}` } } : apiError(401, 'not_authenticated', 'Sign in first.'))
    if (call.path === '/auth/me') return answer()
    if (call.path === '/auth/login') {
      current = (call.body as { username: Name }).username
      return answer()
    }
    if (call.path === '/auth/logout') {
      current = null
      return { body: {} }
    }
    return current ? { body: {} } : apiError(401, 'not_authenticated', 'Sign in first.')
  })
  const router = createMemoryRouter(
    [
      { element: <RequireAnonymous />, children: [{ path: '/sign-in', element: <SignIn /> }] },
      { element: <RequireAuth />, children: [{ path: '/', element: <Page name="Dashboard" /> }, { path: '/bots/:id', element: <Page name="Bot" /> }] },
    ],
    { initialEntries: [path] },
  )
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <SessionProvider>
        <RouterProvider router={router} />
      </SessionProvider>
    </QueryClientProvider>,
  )
  return { router, expire: () => (current = null) }
}

it.each(['alice', 'bob'])('starts %s on the dashboard after alice signed out on another page', async (next) => {
  open('/bots/7?tab=runs')
  expect(await screen.findByText('Bot')).toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: 'Sign out' }))
  await userEvent.click(await screen.findByRole('button', { name: `Sign in as ${next}` }))
  expect(await screen.findByText('Dashboard')).toBeInTheDocument()
})

it.each([
  { next: 'alice', page: 'Bot' },
  { next: 'bob', page: 'Dashboard' },
])('after the session of alice expired, $next lands on the page: $page', async ({ next, page }) => {
  const { expire } = open('/bots/7?tab=runs')
  await screen.findByText('Bot')
  expire()
  await userEvent.click(screen.getByRole('button', { name: 'Read' }))
  await userEvent.click(await screen.findByRole('button', { name: `Sign in as ${next}` }))
  expect(await screen.findByText(page)).toBeInTheDocument()
})

it('returns a user whose session expired after they had signed out and in again', async () => {
  const { router, expire } = open('/bots/7')
  await screen.findByText('Bot')
  await userEvent.click(screen.getByRole('button', { name: 'Sign out' }))
  await userEvent.click(await screen.findByRole('button', { name: 'Sign in as alice' }))
  await screen.findByText('Dashboard')
  await act(() => router.navigate('/bots/8'))
  expire()
  await userEvent.click(screen.getByRole('button', { name: 'Read' }))
  await userEvent.click(await screen.findByRole('button', { name: 'Sign in as alice' }))
  expect(await screen.findByText('Bot')).toBeInTheDocument()
})
