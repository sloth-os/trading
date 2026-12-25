import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { StaticSelectionProvider, type SelectionValue } from '@/app/selection'
import { renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import { PerformancePage } from './PerformancePage'

afterEach(() => vi.unstubAllGlobals())

function show(selection: Partial<SelectionValue>) {
  const calls = mockApi(() => undefined)
  const page = (
    <StaticSelectionProvider value={{ available: true, ...selection }}>
      <PerformancePage />
    </StaticSelectionProvider>
  )
  renderRoutes([{ path: '/simulator/performance', element: page }], { path: '/simulator/performance' })
  return calls
}

it('says that the accounts could not be loaded instead of "no account selected", and asks again on request', async () => {
  const retry = vi.fn()
  show({ error: new Error('The server is busy.'), retry })
  expect(await screen.findByText('Could not load your accounts')).toBeInTheDocument()
  expect(screen.getByRole('alert')).toHaveTextContent('The server is busy.')
  expect(screen.queryByText('No account selected')).not.toBeInTheDocument()
  await userEvent.setup().click(screen.getByRole('button', { name: 'Try again' }))
  expect(retry).toHaveBeenCalledOnce()
})

it('claims nothing about the account while the accounts are on their way', async () => {
  const calls = show({ loading: true })
  expect(await screen.findByText('Total return')).toBeInTheDocument()
  expect(screen.queryByText(/^No /)).not.toBeInTheDocument()
  expect(calls).toEqual([])
})

it('leads somebody without an account to the accounts', async () => {
  show({ worldId: 1 })
  expect(await screen.findByText('No account selected')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Go to accounts' })).toHaveAttribute('href', '/simulator/accounts')
})
