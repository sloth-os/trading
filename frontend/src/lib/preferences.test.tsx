import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'

import { makeUser } from '@/test/render'

import type { User } from './api/types'
import { PreferencesProvider, usePreferences } from './preferences'
import { StaticSessionProvider } from './session'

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
