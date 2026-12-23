import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { apiError, mockApi, type MockReply } from '@/features/trade/testing'
import { makeUser } from '@/test/render'

import type { User } from './api/types'
import { PreferencesProvider, usePreferences } from './preferences'
import { SessionProvider, StaticSessionProvider } from './session'

afterEach(() => {
  delete document.documentElement.dataset.theme
  delete document.documentElement.dataset.updown
})

function Probe() {
  const { theme, colorConvention, orderRemarks, firstSteps } = usePreferences()
  return (
    <p>
      {theme}, {colorConvention}
      {orderRemarks ? '' : ', no remarks'}
      {firstSteps ? '' : ', no first steps'}
    </p>
  )
}

const signedInAs = (settings: Record<string, unknown>, id: number) => (
  <StaticSessionProvider value={{ user: makeUser({ id, settings }) }}>
    <PreferencesProvider>
      <Probe />
    </PreferencesProvider>
  </StaticSessionProvider>
)

it("does not hand one user's colour convention to the next user of the browser", async () => {
  const first = render(signedInAs({ theme: 'dark', color_convention: 'red_up' }, 1))
  expect(await screen.findByText('dark, red_up')).toBeInTheDocument()
  first.unmount()
  // Bob never chose a convention. With Alice's, his losses would be drawn in the colour of gains.
  render(signedInAs({}, 2))
  expect(await screen.findByText('system, green_up')).toBeInTheDocument()
  await waitFor(() => expect(document.documentElement.dataset.updown).toBe('green-up'))
})

it('also when the next user signs in on the same page, without a reload', async () => {
  const page = (user: User | null) => (
    <StaticSessionProvider value={{ user }}>
      <PreferencesProvider>
        <Probe />
      </PreferencesProvider>
    </StaticSessionProvider>
  )
  const { rerender } = render(page(makeUser({ id: 1, settings: { theme: 'dark', color_convention: 'red_up' } })))
  expect(await screen.findByText('dark, red_up')).toBeInTheDocument()
  rerender(page(null))
  rerender(page(makeUser({ id: 2, settings: {} })))
  expect(await screen.findByText('system, green_up')).toBeInTheDocument()
})

it('shows remarks in the ticket unless the profile says otherwise', async () => {
  const first = render(signedInAs({}, 3))
  expect(await screen.findByText('system, green_up')).toBeInTheDocument()
  first.unmount()
  render(signedInAs({ order_remarks: false }, 3))
  expect(await screen.findByText('system, green_up, no remarks')).toBeInTheDocument()
})

it('shows the first steps until the profile says they are over', async () => {
  render(signedInAs({ first_steps: false }, 4))
  expect(await screen.findByText('system, green_up, no first steps')).toBeInTheDocument()
})

describe('two changes at once', () => {
  afterEach(() => vi.unstubAllGlobals())

  function Choices() {
    const { setTheme, setColorConvention } = usePreferences()
    return (
      <>
        <button onClick={() => void setTheme('dark').catch(() => undefined)}>Dark</button>
        <button onClick={() => void setColorConvention('red_up').catch(() => undefined)}>Red up</button>
      </>
    )
  }

  /** A server that answers every change when the test says so. */
  async function open() {
    vi.stubGlobal('EventSource', class { addEventListener() {} close() {} })
    let settings: Record<string, unknown> = { theme: 'light', color_convention: 'green_up' }
    const waiting: ((refused?: boolean) => Promise<void>)[] = []
    mockApi((call) => {
      if (call.path !== '/auth/me') return undefined
      if (call.method === 'GET') return { body: { user: makeUser({ settings }), csrf_token: 'token' } }
      return new Promise<MockReply>((resolve) => {
        waiting.push((refused) =>
          act(async () => {
            if (!refused) settings = { ...settings, ...(call.body as { settings: object }).settings }
            resolve(refused ? apiError(503, 'service_unavailable', 'Not now.') : { body: makeUser({ settings }) })
            await new Promise((done) => setTimeout(done, 20))
          }),
        )
      })
    })
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <SessionProvider>
          <PreferencesProvider>
            <Probe />
            <Choices />
          </PreferencesProvider>
        </SessionProvider>
      </QueryClientProvider>,
    )
    await screen.findByText('light, green_up')
    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: 'Dark' }))
    await user.click(screen.getByRole('button', { name: 'Red up' }))
    expect(screen.getByText('dark, red_up')).toBeInTheDocument()
    await waitFor(() => expect(waiting.length).toBeGreaterThan(0))
    return waiting
  }

  it('the answer to the first does not take back the second', async () => {
    const waiting = await open()
    await waiting[0]?.()
    expect(screen.getByText('dark, red_up')).toBeInTheDocument()
    await waitFor(() => expect(waiting).toHaveLength(2))
    await waiting[1]?.()
    expect(screen.getByText('dark, red_up')).toBeInTheDocument()
  })

  it('a refusal takes back its own change only', async () => {
    const waiting = await open()
    await waiting[0]?.(true)
    expect(screen.getByText('light, red_up')).toBeInTheDocument()
    await waitFor(() => expect(waiting).toHaveLength(2))
    await waiting[1]?.()
    expect(screen.getByText('light, red_up')).toBeInTheDocument()
  })

  it('a change that is still on its way when its user leaves is not shown to the next one', async () => {
    const updateProfile = () => new Promise<User>(() => {})
    const page = (user: User | null) => (
      <StaticSessionProvider value={{ user, updateProfile }}>
        <PreferencesProvider>
          <Probe />
          <Choices />
        </PreferencesProvider>
      </StaticSessionProvider>
    )
    const { rerender } = render(page(makeUser({ id: 1, settings: { theme: 'light' } })))
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Dark' }))
    expect(screen.getByText('dark, green_up')).toBeInTheDocument()
    rerender(page(null))
    rerender(page(makeUser({ id: 2, settings: { theme: 'light' } })))
    expect(await screen.findByText('light, green_up')).toBeInTheDocument()
  })
})
