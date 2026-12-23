import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactElement } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/errors'
import type { SessionValue } from '@/lib/session'
import { makeUser, renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import { ProfileSection } from './ProfileSection'
import { SecuritySection } from './SecuritySection'

afterEach(() => vi.unstubAllGlobals())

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
