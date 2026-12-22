import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'

import { makeUser } from '@/test/render'

import { PreferencesProvider, usePreferences } from './preferences'
import { StaticSessionProvider } from './session'

afterEach(() => {
  delete document.documentElement.dataset.theme
  delete document.documentElement.dataset.updown
})

function Probe() {
  const { theme, colorConvention } = usePreferences()
  return (
    <p>
      {theme}, {colorConvention}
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
