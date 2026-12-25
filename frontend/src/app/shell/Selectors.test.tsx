import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'

import { makeWorld } from '@/features/trade/testing'
import { ApiError } from '@/lib/api/errors'
import { renderWithProviders } from '@/test/render'

import { StaticSelectionProvider, type SelectionValue } from '../selection'
import { WorldAccountSelectors } from './Selectors'

const failure = new ApiError({ status: 503, code: 'unavailable', message: 'The server is busy.' })

function openWith(value: Partial<SelectionValue>) {
  const retry = vi.fn()
  renderWithProviders(
    <StaticSelectionProvider value={{ retry, ...value }}>
      <WorldAccountSelectors />
    </StaticSelectionProvider>,
  )
  return { retry, user: userEvent.setup() }
}

it('says on every page that the worlds are missing, and loads them again', async () => {
  const { retry, user } = openWith({ error: failure })
  await user.click(screen.getByRole('button', { name: 'Worlds not loaded, try again' }))
  expect(retry).toHaveBeenCalledOnce()
})

it('does not claim that a world has no account while the accounts are missing', async () => {
  const world = makeWorld()
  const { retry, user } = openWith({ available: true, worlds: [world], world, worldId: world.id, error: failure })
  await user.click(screen.getByRole('button', { name: 'Account: Not loaded' }))
  expect(await screen.findByText('Your accounts could not be loaded.')).toBeInTheDocument()
  await user.click(screen.getByRole('menuitem', { name: 'Try again' }))
  expect(retry).toHaveBeenCalledOnce()
})

it('does not claim it while they are on their way either', async () => {
  const world = makeWorld()
  const { user } = openWith({ available: true, worlds: [world], world, worldId: world.id, loading: true })
  await user.click(screen.getByRole('button', { name: 'Account: Loading' }))
  expect(await screen.findByText('Your accounts are being loaded.')).toBeInTheDocument()
})
