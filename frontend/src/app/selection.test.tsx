import { QueryClient } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { makeAccount, makeWorld, mockApi } from '@/features/trade/testing'
import { accountKeys } from '@/lib/query'
import { makeUser, TestProviders } from '@/test/render'

import { SelectionProvider, useSelection } from './selection'

afterEach(() => vi.unstubAllGlobals())

function Tab({ name }: { name: string }) {
  const { account, accounts, setAccount } = useSelection()
  return (
    <section aria-label={name}>
      <p>account: {account?.name ?? 'none'}</p>
      {accounts.map((item) => (
        <button key={item.id} onClick={() => setAccount(item.id)}>
          {item.name}
        </button>
      ))}
    </section>
  )
}

/** Two tabs of one browser: separate query caches, one local storage. */
function openTab(name: string, accounts: () => unknown[]) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  mockApi((call) => {
    if (call.path === '/worlds') return { body: [makeWorld({ id: 1, kind: 'live', name: 'Live' })] }
    if (call.path === '/accounts') return { body: accounts() }
    return undefined
  })
  render(
    <TestProviders session={{ user: makeUser() }} queryClient={queryClient}>
      <SelectionProvider>
        <Tab name={name} />
      </SelectionProvider>
    </TestProviders>,
  )
  return queryClient
}

describe('selection', () => {
  it('keeps an account that another tab created and selected', async () => {
    const accounts = [makeAccount({ id: 12, name: 'Practice' })]
    openTab('old tab', () => accounts)
    await within(screen.getByRole('region', { name: 'old tab' })).findByText('account: Practice')

    // The old tab's list does not hold the new account yet.
    accounts.push(makeAccount({ id: 20, name: 'Momentum' }))
    openTab('new tab', () => accounts)
    const fresh = within(screen.getByRole('region', { name: 'new tab' }))
    await userEvent.setup().click(await fresh.findByRole('button', { name: 'Momentum' }))
    expect(await fresh.findByText('account: Momentum')).toBeInTheDocument()
    expect(await within(screen.getByRole('region', { name: 'old tab' })).findByText('account: Momentum')).toBeInTheDocument()
    expect(fresh.getByText('account: Momentum')).toBeInTheDocument()
  })

  it('replaces a stored account that no longer exists', async () => {
    let accounts = [makeAccount({ id: 12, name: 'Practice' }), makeAccount({ id: 20, name: 'Momentum' })]
    const queryClient = openTab('tab', () => accounts)
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Momentum' }))
    await screen.findByText('account: Momentum')
    accounts = accounts.slice(0, 1)
    await queryClient.invalidateQueries({ queryKey: accountKeys.lists() })
    expect(await screen.findByText('account: Practice')).toBeInTheDocument()
    await waitFor(() => expect(JSON.parse(window.localStorage.getItem('sq:u7:selection') ?? '{}')).toEqual({ worldId: 1, accountId: 12 }))
  })
})
