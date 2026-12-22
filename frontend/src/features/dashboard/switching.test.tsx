import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { StaticSelectionProvider } from '@/app/selection'
import { renderRoutes } from '@/test/render'

import { makeAccount, makePosition, mockApi } from '../trade/testing'
import { DashboardPage } from './DashboardPage'

afterEach(() => vi.unstubAllGlobals())

it('closes the position of the account the question was asked in, also when another tab switches the account meanwhile', async () => {
  const calls = mockApi((call) => {
    const id = Number(/^\/accounts\/(\d+)/.exec(call.path)?.[1])
    if (call.method === 'POST') return { status: 201, body: { id: 9, symbol: 'AAPL' } }
    if (call.path.endsWith('/positions')) return { body: [makePosition()] }
    if (/^\/accounts\/\d+$/.test(call.path)) return { body: makeAccount({ id }) }
    return undefined
  })
  let switchAccount: (accountId: number) => void = () => {}
  function Page() {
    const [accountId, setAccountId] = useState(12)
    switchAccount = setAccountId
    return (
      <StaticSelectionProvider value={{ available: true, worldId: 1, accountId }}>
        <DashboardPage />
      </StaticSelectionProvider>
    )
  }
  renderRoutes([{ path: '/', element: <Page /> }])
  const user = userEvent.setup()
  await user.click(await screen.findByRole('button', { name: 'Close AAPL position' }))
  const question = await screen.findByRole('alertdialog')
  act(() => switchAccount(13))
  await waitFor(() => expect(calls.some((call) => call.path === '/accounts/13/positions')).toBe(true))
  await user.click(within(question).getByRole('button', { name: 'Close position' }))
  await waitFor(() => expect(calls.filter((call) => call.method === 'POST').map((call) => call.path)).toEqual(['/accounts/12/positions/AAPL/close']))
})
