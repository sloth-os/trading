import { QueryClient } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { apiError, makeAccount, makeWorld, mockApi } from '@/features/trade/testing'
import { accountKeys, createQueryClient } from '@/lib/query'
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

/** The client's own rule for repeating a request, without its waiting times. */
function impatientClient() {
  const queryClient = createQueryClient()
  queryClient.setDefaultOptions({ queries: { ...queryClient.getDefaultOptions().queries, retryDelay: 1 } })
  return queryClient
}

function State() {
  const { account, loading, error, retry } = useSelection()
  return (
    <>
      <p>{loading ? 'loading' : error ? `missing: ${error.message}` : `account: ${account?.name ?? 'none'}`}</p>
      <button onClick={retry}>Try again</button>
    </>
  )
}

function openState(answer: (path: string) => ReturnType<typeof apiError>) {
  const queryClient = impatientClient()
  const calls = mockApi((call) => answer(call.path))
  render(
    <TestProviders session={{ user: makeUser() }} queryClient={queryClient}>
      <SelectionProvider>
        <State />
      </SelectionProvider>
    </TestProviders>,
  )
  return { queryClient, count: (path: string) => calls.filter((call) => call.path === path).length }
}

const LISTS: Record<string, ReturnType<typeof apiError>> = { '/worlds': { body: [makeWorld({ id: 1, kind: 'live', name: 'Live' })] }, '/accounts': { body: [makeAccount({ id: 12, name: 'Practice' })] } }

describe('selection', () => {
  it.each(['/worlds', '/accounts'])('asks again when one request for %s fails', async (path) => {
    let failures = 1
    openState((asked) => (asked === path && failures-- > 0 ? apiError(503, 'busy', 'The server is busy.') : LISTS[asked]))
    expect(await screen.findByText('account: Practice')).toBeInTheDocument()
  })

  it.each(['/worlds', '/accounts'])('says that %s are missing instead of "no account", and loads them on request', async (path) => {
    let down = true
    const { count } = openState((asked) => (asked === path && down ? apiError(503, 'busy', 'The server is busy.') : LISTS[asked]))
    expect(await screen.findByText('missing: The server is busy.')).toBeInTheDocument()
    expect(count(path)).toBe(3)
    down = false
    await userEvent.setup().click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('account: Practice')).toBeInTheDocument()
  })

  it('keeps what it has when a later refresh fails', async () => {
    let down = false
    const { queryClient, count } = openState((asked) => (down ? apiError(503, 'busy', 'The server is busy.') : LISTS[asked]))
    await screen.findByText('account: Practice')
    down = true
    await queryClient.invalidateQueries({ queryKey: accountKeys.lists() })
    expect(count('/accounts')).toBe(4)
    expect(screen.getByText('account: Practice')).toBeInTheDocument()
  })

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
