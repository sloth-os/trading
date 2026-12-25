import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { ApiError, networkError } from '@/lib/api/errors'
import type { Meta } from '@/lib/api/types'
import type { SessionValue } from '@/lib/session'
import { metaKeys } from '@/lib/query'
import { createTestQueryClient, makeUser, renderRoutes } from '@/test/render'

import { NewPasswordPage, validateNewPassword } from './NewPasswordPage'

const TEMPORARY = 'abcde-fghjk-mnpqr-stuvw'

function setup(session: Partial<SessionValue>) {
  const queryClient = createTestQueryClient()
  queryClient.setQueryData(metaKeys.all, { password_min_length: 12 } as Meta)
  renderRoutes([{ path: '/', element: <NewPasswordPage /> }], { queryClient, session: { user: makeUser({ must_change_password: true }), ...session } })
  return userEvent.setup()
}

async function fill(user: ReturnType<typeof userEvent.setup>, current: string, next: string, confirm = next) {
  await user.type(screen.getByLabelText(/Temporary password/), current)
  await user.type(screen.getByLabelText(/^New password/), next)
  await user.type(screen.getByLabelText(/Repeat new password/), confirm)
  await user.click(screen.getByRole('button', { name: 'Save new password' }))
}

describe('new password page', () => {
  it('sends the temporary and the new password', async () => {
    const changePassword = vi.fn().mockResolvedValue({ revoked_sessions: 0, revoked_tokens: 0 })
    const user = setup({ changePassword })
    expect(screen.getByRole('heading', { name: 'Choose a new password' })).toBeInTheDocument()
    await fill(user, TEMPORARY, 'my-own-password')
    await waitFor(() => expect(changePassword).toHaveBeenCalledWith(TEMPORARY, 'my-own-password'))
    expect(await screen.findByText('Password changed')).toBeInTheDocument()
  })

  it('checks the rules before asking the server', async () => {
    const changePassword = vi.fn()
    const user = setup({ changePassword })
    await user.click(screen.getByRole('button', { name: 'Save new password' }))
    expect(screen.getByText('Enter the temporary password you signed in with.')).toBeInTheDocument()
    expect(screen.getByLabelText(/Temporary password/)).toHaveFocus()
    expect(changePassword).not.toHaveBeenCalled()
    expect(validateNewPassword({ current: TEMPORARY, next: 'short', confirm: 'other' }, 12)).toEqual({ new_password: 'Use at least 12 characters.', confirm: 'The two passwords are not the same.' })
    expect(validateNewPassword({ current: TEMPORARY, next: TEMPORARY, confirm: TEMPORARY }, 12)).toEqual({ new_password: 'Choose a password that differs from the temporary one.' })
  })

  it('says why the server refuses a common password', async () => {
    const message = 'The password must not be one of the most common passwords, which are tried first.'
    const refused = new ApiError({ status: 422, code: 'validation_failed', message: 'Some values are not valid.', details: { fields: [{ field: 'body.new_password', message }] } })
    const user = setup({ changePassword: vi.fn().mockRejectedValue(refused) })
    await fill(user, TEMPORARY, 'password1234')
    expect(await screen.findByText(message)).toBeInTheDocument()
    expect(screen.getByLabelText(/^New password/)).toHaveAttribute('aria-invalid', 'true')
  })

  it('says at the button, not above the fields, that there was no answer, and what may have happened', async () => {
    const user = setup({ changePassword: vi.fn().mockRejectedValue(networkError(undefined, true)) })
    await fill(user, TEMPORARY, 'my-own-password')
    await waitFor(() => expect(screen.getByRole('form')).toHaveTextContent(/Repeat new password.*No answer from the server\. The new password may count already.*Save new password$/))
  })

  it('explains a wrong and an expired temporary password', async () => {
    const changePassword = vi
      .fn()
      .mockRejectedValueOnce(new ApiError({ status: 401, code: 'invalid_credentials', message: 'The user name or password is not correct.' }))
      .mockRejectedValueOnce(new ApiError({ status: 403, code: 'temporary_password_expired', message: 'This temporary password has expired.' }))
    const user = setup({ changePassword })
    await fill(user, 'not-the-temporary-one', 'my-own-password')
    expect(await screen.findByText('That is not the temporary password.')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Save new password' }))
    expect(await screen.findByText('Temporary password expired')).toBeInTheDocument()
    expect(screen.queryByText('That is not the temporary password.')).not.toBeInTheDocument()
  })

  it('offers to sign out instead', async () => {
    const signOut = vi.fn().mockResolvedValue(undefined)
    const user = setup({ signOut })
    await user.click(screen.getByRole('button', { name: 'Sign out' }))
    expect(signOut).toHaveBeenCalledTimes(1)
  })
})
