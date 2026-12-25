import { cleanup, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState, type ReactElement } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { ApiError, networkError } from '@/lib/api/errors'
import { StaticSessionProvider, type SessionValue } from '@/lib/session'
import { makeUser, renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import { AccountSection } from './AccountSection'
import { AppearanceSection } from './AppearanceSection'
import { ProfileSection } from './ProfileSection'
import { describeUserAgent, SecuritySection } from './SecuritySection'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function setup(element: ReactElement, session: Partial<SessionValue>) {
  mockApi((call) => (call.path === '/auth/sessions' ? { body: [] } : undefined))
  renderRoutes([{ path: '/', element }], { session: { user: makeUser({ display_name: 'Alice', email: null }), ...session } })
  return userEvent.setup()
}

it('asks for the password only when the e-mail address changes', async () => {
  const updateProfile = vi.fn().mockResolvedValue(makeUser())
  const user = setup(<ProfileSection />, { updateProfile })
  expect(screen.queryByLabelText(/Your password/)).not.toBeInTheDocument()
  await user.type(screen.getByLabelText(/Display name/), ' B.')
  await user.click(screen.getByRole('button', { name: 'Save profile' }))
  await waitFor(() => expect(updateProfile).toHaveBeenLastCalledWith({ display_name: 'Alice B.' }))

  await user.type(screen.getByLabelText(/E-mail/), 'alice@example.org')
  await user.click(screen.getByRole('button', { name: 'Save profile' }))
  expect(screen.getByText('Enter your password to change the e-mail address.')).toBeInTheDocument()
  expect(screen.getByLabelText(/Your password/)).toHaveFocus()
  expect(updateProfile).toHaveBeenCalledTimes(1)

  updateProfile.mockRejectedValueOnce(new ApiError({ status: 401, code: 'invalid_credentials', message: 'The user name or password is not correct.' }))
  await user.type(screen.getByLabelText(/Your password/), 'my-own-password')
  await user.click(screen.getByRole('button', { name: 'Save profile' }))
  expect(await screen.findByText('That is not your password.')).toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: 'Save profile' }))
  await waitFor(() => expect(updateProfile).toHaveBeenLastCalledWith({ display_name: 'Alice B.', email: 'alice@example.org', current_password: 'my-own-password' }))
})

it.each([true, false])('offers to end the API tokens with a password change (on by default): %s', async (end) => {
  const changePassword = vi.fn().mockResolvedValue({ revoked_sessions: 1, revoked_tokens: end ? 2 : 0 })
  const user = setup(<SecuritySection />, { changePassword })
  await user.type(screen.getByLabelText(/Current password/), 'my-old-password')
  await user.type(screen.getByLabelText(/^New password/), 'my-new-password')
  await user.type(screen.getByLabelText(/Repeat new password/), 'my-new-password')
  const box = screen.getByRole('checkbox', { name: /End all API tokens/ })
  expect(box).toBeChecked()
  if (!end) await user.click(box)
  await user.click(screen.getByRole('button', { name: 'Change password' }))
  await waitFor(() => expect(changePassword).toHaveBeenCalledWith('my-old-password', 'my-new-password', { keepTokens: !end }))
  expect(await screen.findByText(end ? 'Ended: 1 other session and 2 API tokens.' : 'Ended: 1 other session.')).toBeInTheDocument()
})

it('says why the profile was not saved when the reason belongs to no field of the form', async () => {
  const refusal = new ApiError({ status: 422, code: 'validation_failed', message: 'Some values are not valid.', details: { fields: [{ field: 'settings', message: 'Too large.' }] } })
  const user = setup(<ProfileSection />, { updateProfile: vi.fn().mockRejectedValue(refusal) })
  await user.type(screen.getByLabelText(/Display name/), ' B.')
  await user.click(screen.getByRole('button', { name: 'Save profile' }))
  expect(await screen.findByText('Some values are not valid.')).toBeInTheDocument()
})

it('leaves the keyboard on "Save profile" after saving', async () => {
  const saved = makeUser({ display_name: 'Bea', email: null })
  const updateProfile = vi.fn(async () => {
    renamed(saved)
    return saved
  })
  let renamed: (user: typeof saved) => void = () => {}
  function Page() {
    const [user, setUser] = useState(makeUser({ display_name: 'Alice', email: null }))
    renamed = setUser
    return (
      <StaticSessionProvider value={{ user, updateProfile }}>
        <ProfileSection />
      </StaticSessionProvider>
    )
  }
  const user = setup(<Page />, {})
  const save = screen.getByRole('button', { name: 'Save profile' })
  expect(save).toHaveAttribute('aria-disabled', 'true')
  await user.clear(screen.getByLabelText(/Display name/))
  await user.type(screen.getByLabelText(/Display name/), 'Bea')
  save.focus()
  await user.keyboard('{Enter}')
  expect(await screen.findByText('Profile saved')).toBeInTheDocument()
  await waitFor(() => expect(save).toHaveAttribute('aria-disabled', 'true'))
  expect(save).toBeEnabled()
  expect(save).toHaveFocus()
  await user.keyboard('{Enter}')
  expect(updateProfile).toHaveBeenCalledTimes(1)
})

it('takes the user to the field of the password form that has to be corrected', async () => {
  const changePassword = vi.fn().mockRejectedValue(new ApiError({ status: 401, code: 'invalid_credentials', message: 'The user name or password is not correct.' }))
  const user = setup(<SecuritySection />, { changePassword })
  await user.type(screen.getByLabelText(/^New password/), 'my-new-password')
  await user.type(screen.getByLabelText(/Repeat new password/), 'my-new-password')
  await user.click(screen.getByRole('button', { name: 'Change password' }))
  expect(screen.getByText('Enter your current password.')).toBeInTheDocument()
  expect(screen.getByLabelText(/Current password/)).toHaveFocus()
  await user.type(screen.getByLabelText(/Current password/), 'not-my-password')
  await user.click(screen.getByRole('button', { name: 'Change password' }))
  expect(await screen.findByText('That is not your current password.')).toBeInTheDocument()
  expect(screen.getByLabelText(/Current password/)).toHaveFocus()
})

it('says at the button, not above the fields, why a whole form failed', async () => {
  const session = { changePassword: vi.fn().mockRejectedValue(networkError(undefined, true)), updateProfile: vi.fn().mockRejectedValue(networkError(undefined, true)) }
  const user = setup(<><SecuritySection /><ProfileSection /></>, session)
  await user.type(screen.getByLabelText(/Current password/), 'my-old-password')
  await user.type(screen.getByLabelText(/^New password/), 'my-new-password')
  await user.type(screen.getByLabelText(/Repeat new password/), 'my-new-password')
  await user.click(screen.getByRole('button', { name: 'Change password' }))
  await waitFor(() => expect(screen.getByRole('form', { name: 'Change password' })).toHaveTextContent(/Repeat new password.*End all API tokens.*The new password may count already: if the old one is refused, use the new one.*Change password$/))
  await user.type(screen.getByLabelText(/Display name/), ' B.')
  await user.click(screen.getByRole('button', { name: 'Save profile' }))
  await waitFor(() => expect(screen.getByRole('form', { name: 'Profile' })).toHaveTextContent(/E-mail.*No answer from the server.*may have been carried out all the same.*Save profile$/))
})

it.each([
  ['Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36', 'Chrome on Windows'],
  ['Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0', 'Edge on Windows'],
  ['Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.1 Safari/605.1.15', 'Safari on macOS'],
  ['Mozilla/5.0 (X11; Linux x86_64; rv:146.0) Gecko/20100101 Firefox/146.0', 'Firefox on Linux'],
  ['Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.1 Mobile/15E148 Safari/604.1', 'Safari on iOS'],
  ['Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/143.0.7499.40 Mobile/15E148 Safari/604.1', 'Chrome on iOS'],
  ['Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) FxiOS/146.0 Mobile/15E148 Safari/605.1.15', 'Firefox on iOS'],
  ['Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 EdgiOS/143.0.0.0 Mobile/15E148 Safari/604.1', 'Edge on iOS'],
  ['Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Mobile Safari/537.36 EdgA/143.0.0.0', 'Edge on Android'],
  ['Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/29.0 Chrome/136.0.0.0 Mobile Safari/537.36', 'Samsung Internet on Android'],
  ['Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 OPR/126.0.0.0', 'Opera on Windows'],
  ['python-requests/2.32', 'python-requests/2.32'],
  ['', 'Unknown device'],
])('names the browser of a session: %s', (userAgent, name) => {
  expect(describeUserAgent(userAgent)).toBe(name)
})

it('offers UTC as display time zone, once', async () => {
  const names = Intl.supportedValuesOf('timeZone').filter((zone) => zone !== 'UTC')
  for (const zones of [names, [...names, 'UTC']]) {
    vi.spyOn(Intl, 'supportedValuesOf').mockReturnValue(zones)
    setup(<AppearanceSection />, {})
    expect(within(screen.getByLabelText('Display time zone')).getAllByRole('option', { name: 'UTC' })).toHaveLength(1)
    cleanup()
  }
})

it('says before an account is deleted what stays, and promises no export', () => {
  setup(<AccountSection />, {})
  expect(screen.getByText(/keeps your user name/)).toBeInTheDocument()
  expect(screen.queryByText(/export/i)).not.toBeInTheDocument()
})
