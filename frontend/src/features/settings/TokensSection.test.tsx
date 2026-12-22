import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { makeUser, renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import { TokensSection } from './TokensSection'

afterEach(() => vi.unstubAllGlobals())

it('says while creating a token that whatever places orders needs the scope Trade', async () => {
  mockApi((call) => (call.path === '/auth/tokens' ? { body: [] } : undefined))
  renderRoutes([{ path: '/', element: <TokensSection /> }], { session: { user: makeUser() } })
  await userEvent.click((await screen.findAllByRole('button', { name: /create token/i }))[0]!)
  const dialog = await screen.findByRole('dialog')
  expect(within(dialog).getByText(/need Trade in addition to Quant or AI/)).toBeInTheDocument()
})
