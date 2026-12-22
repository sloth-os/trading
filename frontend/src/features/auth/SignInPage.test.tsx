import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { RequireAnonymous, RequireAuth } from '@/app/guards'
import { ApiError } from '@/lib/api/errors'
import type { Meta } from '@/lib/api/types'
import { metaKeys } from '@/lib/query'
import { createTestQueryClient, makeUser, renderRoutes } from '@/test/render'

import { describeAuthError } from './errors'
import { validateRegistration } from './RegisterPage'
import { SignInPage } from './SignInPage'

const META: Meta = {
  name: 'SlothQuant',
  version: '0.1.0',
  registration_mode: 'open',
  data_mode: 'synthetic',
  sources_answering: true,
  features: {},
  token_scopes: ['read', 'trade', 'quant', 'ai'],
  password_min_length: 10,
  disclaimers: [],
}

function setup(signIn: ReturnType<typeof vi.fn>, meta: Meta = META) {
  const queryClient = createTestQueryClient()
  queryClient.setQueryData(metaKeys.all, meta)
  const routes = [
    { element: <RequireAnonymous />, children: [{ path: '/sign-in', element: <SignInPage /> }] },
    { element: <RequireAuth />, children: [{ path: '/', element: <p>Start page</p> }] },
  ]
  return renderRoutes(routes, { path: '/sign-in', queryClient, session: { status: 'anonymous', user: null, signIn: signIn as never } })
}

describe('sign-in form', () => {
  beforeEach(() => {
    // Any request the page still makes (the meta query is primed) should fail loudly in a test.
    vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { status: 500 })))
  })
  afterEach(() => vi.unstubAllGlobals())

  it('submits trimmed credentials', async () => {
    const user = userEvent.setup()
    const signIn = vi.fn().mockResolvedValue(makeUser())
    setup(signIn)
    await user.type(screen.getByLabelText(/User name/), '  alice ')
    await user.type(screen.getByLabelText(/Password/), 'correct-horse-battery')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    await waitFor(() => expect(signIn).toHaveBeenCalledWith({ username: 'alice', password: 'correct-horse-battery' }))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Create an account' })).toHaveAttribute('href', '/register')
    expect(screen.getByText('Forgot your password? Ask the administrator of this server for a temporary one.')).toBeInTheDocument()
  })

  it('asks for missing fields without calling the server', async () => {
    const user = userEvent.setup()
    const signIn = vi.fn()
    setup(signIn)
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(screen.getByText('Enter your user name.')).toBeInTheDocument()
    expect(screen.getByText('Enter your password.')).toBeInTheDocument()
    expect(screen.getByLabelText(/User name/)).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText(/User name/)).toHaveFocus()
    expect(signIn).not.toHaveBeenCalled()
  })

  it('shows the server message for wrong credentials and clears the password', async () => {
    const user = userEvent.setup()
    const signIn = vi.fn().mockRejectedValue(new ApiError({ status: 401, code: 'invalid_credentials', message: 'The user name or password is not correct.' }))
    setup(signIn)
    await user.type(screen.getByLabelText(/User name/), 'alice')
    await user.type(screen.getByLabelText(/Password/), 'wrong-password')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('The user name or password is not correct.')
    expect(screen.getByLabelText(/Password/)).toHaveValue('')
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeEnabled()
  })

  it('shows field errors from a validation answer', async () => {
    const user = userEvent.setup()
    const signIn = vi.fn().mockRejectedValue(
      new ApiError({ status: 422, code: 'validation_failed', message: 'Some values are not valid.', details: { fields: [{ field: 'body.username', message: 'must be at most 64 characters' }] } }),
    )
    setup(signIn)
    await user.type(screen.getByLabelText(/User name/), 'a')
    await user.type(screen.getByLabelText(/Password/), 'b')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText('must be at most 64 characters')).toBeInTheDocument()
    expect(screen.getByText('Check the highlighted fields.')).toBeInTheDocument()
  })

  it('tells about failed attempts since the last sign-in', async () => {
    const user = userEvent.setup()
    setup(vi.fn().mockResolvedValueOnce({ user: makeUser(), failedSignIns: 3 }))
    await user.type(screen.getByLabelText(/User name/), 'alice')
    await user.type(screen.getByLabelText(/Password/), 'the-right-password')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText('3 sign-ins failed since your last visit')).toBeInTheDocument()
  })

  it('says how long this browser has to wait, and lets another user sign in meanwhile', async () => {
    const user = userEvent.setup()
    const signIn = vi.fn().mockRejectedValue(new ApiError({ status: 403, code: 'account_locked', message: 'Too many wrong passwords in this browser. Try again in 15 minutes.', retryAfter: 900 }))
    setup(signIn)
    await user.type(screen.getByLabelText(/User name/), 'alice')
    await user.type(screen.getByLabelText(/Password/), 'whatever-it-is')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText('Signing in is paused')).toBeInTheDocument()
    expect(screen.getByText(/Try again in 15 minutes\./)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeEnabled()
  })

  it('says that a temporary password has expired', async () => {
    const user = userEvent.setup()
    const message = 'This temporary password has expired. Ask the administrator of this server for a new one.'
    setup(vi.fn().mockRejectedValue(new ApiError({ status: 403, code: 'temporary_password_expired', message })))
    await user.type(screen.getByLabelText(/User name/), 'alice')
    await user.type(screen.getByLabelText(/Password/), 'abcde-fghjk-mnpqr-stuvw')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText('Temporary password expired')).toBeInTheDocument()
    expect(screen.getByText(message)).toBeInTheDocument()
  })

  it('blocks further attempts while rate limited', async () => {
    const user = userEvent.setup()
    const signIn = vi.fn().mockRejectedValue(new ApiError({ status: 429, code: 'rate_limited', message: 'Too many requests.', retryAfter: 42 }))
    setup(signIn)
    await user.type(screen.getByLabelText(/User name/), 'alice')
    await user.type(screen.getByLabelText(/Password/), 'whatever-it-is')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText('Too many attempts')).toBeInTheDocument()
    expect(screen.getByText(/Try again in 42s\./)).toBeInTheDocument()
    const button = screen.getByRole('button', { name: /Try again in \d+s/ })
    expect(button).toBeDisabled()
    expect(signIn).toHaveBeenCalledTimes(1)
  })

  it('hides the registration link when registration is closed', () => {
    setup(vi.fn(), { ...META, registration_mode: 'closed' })
    expect(screen.queryByRole('link', { name: 'Create an account' })).not.toBeInTheDocument()
    expect(screen.getByText(/Registration is closed on this server/)).toBeInTheDocument()
  })
})

describe('auth helpers', () => {
  it('maps invite problems to the invite field', () => {
    const failure = describeAuthError(new ApiError({ status: 403, code: 'invalid_invite', message: 'The invitation code is not valid or was already used.' }))
    expect(failure.fields).toEqual({ invite_code: 'The invitation code is not valid or was already used.' })
  })

  it('validates a registration before it is sent', () => {
    const base = { username: 'alice', displayName: '', email: '', password: 'long-enough-pw', confirm: 'long-enough-pw', inviteCode: '' }
    expect(validateRegistration(base, { passwordMinLength: 10, inviteRequired: false })).toEqual({})
    const errors = validateRegistration({ ...base, username: '-a', email: 'nope', password: 'short', confirm: 'other' }, { passwordMinLength: 10, inviteRequired: true })
    expect(Object.keys(errors).sort()).toEqual(['confirm', 'email', 'invite_code', 'password', 'username'])
  })
})
