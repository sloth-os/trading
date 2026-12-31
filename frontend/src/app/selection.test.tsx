import { QueryClient } from '@tanstack/react-query'
import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { apiError, makeAccount, makeWorld, mockApi } from '@/features/trade/testing'
import { accountKeys, createQueryClient, worldKeys } from '@/lib/query'
import { makeUser, TestProviders } from '@/test/render'

import { SelectionProvider, useSelection } from './selection'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  window.localStorage.clear()
  window.sessionStorage.clear()
})

function Tab({ name }: { name: string }) {
  const { account, accounts, setAccount, replaced } = useSelection()
  return (
    <section aria-label={name}>
      <p>account: {account?.name ?? 'none'}</p>
      <p>replaced: {replaced}</p>
      {accounts.map((item) => (
        <button key={item.id} onClick={() => setAccount(item.id)}>
          {item.name}
        </button>
      ))}
    </section>
  )
}

/** A tab of the browser: it has its own query cache. */
function openTab(name: string, accounts: () => unknown[], worlds: () => unknown[] = () => [makeWorld({ id: 1, kind: 'live', name: 'Live' })]) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  mockApi((call) => {
    if (call.path === '/worlds') return { body: worlds() }
    if (call.path === '/accounts') return { body: accounts() }
    return undefined
  })
  const { unmount } = render(
    <TestProviders session={{ user: makeUser() }} queryClient={queryClient}>
      <SelectionProvider>
        <Tab name={name} />
      </SelectionProvider>
    </TestProviders>,
  )
  return { queryClient, unmount }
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

  describe('in several tabs', () => {
    const ACCOUNTS = [makeAccount({ id: 12, name: 'Practice' }), makeAccount({ id: 20, name: 'Momentum' })]

    /** Every tab of a browser has a session storage of its own; the local storage is one for all. */
    function newTab(): Storage {
      const values = new Map<string, string>()
      const own = { getItem: (key: string) => values.get(key) ?? null, setItem: (key: string, value: string) => void values.set(key, value), removeItem: (key: string) => void values.delete(key) }
      return own as unknown as Storage
    }
    const inTab = (tab: Storage) => vi.spyOn(window, 'sessionStorage', 'get').mockReturnValue(tab)

    it('keeps its account when another tab selects one, also when it is loaded again', async () => {
      const [first, second] = [newTab(), newTab()]
      inTab(first)
      const { unmount } = openTab('first', () => ACCOUNTS)
      await screen.findByText('account: Practice')

      window.localStorage.setItem('sq:u7:selection', JSON.stringify({ worldId: 1, accountId: 20 }))
      act(() => void window.dispatchEvent(new StorageEvent('storage', { key: 'sq:u7:selection' })))
      expect(screen.getByText('account: Practice')).toBeInTheDocument()

      unmount()
      openTab('first, loaded again', () => ACCOUNTS)
      expect(await screen.findByText('account: Practice')).toBeInTheDocument()

      inTab(second)
      openTab('second', () => ACCOUNTS)
      expect(await within(screen.getByRole('region', { name: 'second' })).findByText('account: Momentum')).toBeInTheDocument()
    })

    it('hands its latest choice to a new tab', async () => {
      inTab(newTab())
      openTab('first', () => ACCOUNTS)
      await userEvent.setup().click(await screen.findByRole('button', { name: 'Momentum' }))
      await screen.findByText('account: Momentum')
      inTab(newTab())
      openTab('second', () => ACCOUNTS)
      expect(await within(screen.getByRole('region', { name: 'second' })).findByText('account: Momentum')).toBeInTheDocument()
    })

    it('hands its account to a new tab when it was used last, but not one that nobody chose', async () => {
      const share = (accountId: number) => window.localStorage.setItem('sq:u7:selection', JSON.stringify({ worldId: 1, accountId }))
      const shared = () => (JSON.parse(window.localStorage.getItem('sq:u7:selection') ?? '{}') as { accountId?: number }).accountId
      let accounts = ACCOUNTS
      inTab(newTab())
      share(12)
      const { queryClient } = openTab('first', () => accounts)
      await screen.findByText('account: Practice')
      share(20)
      accounts = [makeAccount({ id: 13, name: 'Third' }), ...ACCOUNTS.slice(1)]
      await act(() => queryClient.invalidateQueries({ queryKey: accountKeys.lists() }))
      expect(await screen.findByText('account: Third')).toBeInTheDocument()
      expect(shared()).toBe(20)

      act(() => void window.dispatchEvent(new Event('focus')))
      expect(shared()).toBe(13)
      expect(screen.getByText('account: Third')).toBeInTheDocument()
    })
  })

  it('says that another account is selected when the selected one is gone', async () => {
    let accounts = [makeAccount({ id: 12, name: 'Practice' }), makeAccount({ id: 20, name: 'Momentum' })]
    const { queryClient } = openTab('tab', () => accounts)
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', { name: 'Momentum' }))
    await screen.findByText('account: Momentum')
    expect(screen.getByText('replaced: 0')).toBeInTheDocument() // the user's own choice

    accounts = accounts.slice(0, 1)
    await act(() => queryClient.invalidateQueries({ queryKey: accountKeys.lists() }))
    expect(await screen.findByText('account: Practice')).toBeInTheDocument()
    expect(screen.getByText('replaced: 1')).toBeInTheDocument()
    expect(screen.getByText('Another account is selected')).toBeInTheDocument()
    expect(screen.getByText('“Momentum” is no longer among your open accounts. “Practice” is selected now.')).toBeInTheDocument()
    await waitFor(() => expect(JSON.parse(window.sessionStorage.getItem('sq:u7:selection') ?? '{}')).toEqual({ worldId: 1, accountId: 12 }))

    accounts = []
    await act(() => queryClient.invalidateQueries({ queryKey: accountKeys.lists() }))
    expect(await screen.findByText('“Practice” is no longer among your open accounts. You have no other account in this world.')).toBeInTheDocument()
    expect(screen.queryByText('Another account is selected')).not.toBeInTheDocument() // the latest notice only

    // The first account of a world without one takes nothing away.
    accounts = [makeAccount({ id: 21, name: 'New' })]
    await act(() => queryClient.invalidateQueries({ queryKey: accountKeys.lists() }))
    expect(await screen.findByText('account: New')).toBeInTheDocument()
    expect(screen.getByText('replaced: 2')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'New' }))
    await waitFor(() => expect(screen.queryByText('No account is selected')).not.toBeInTheDocument())
  })

  it('says that another world is selected when the selected one is gone', async () => {
    let worlds = [makeWorld({ id: 1, kind: 'live', name: 'Live' }), makeWorld({ id: 2, name: 'The crash' })]
    const accounts = [makeAccount({ id: 12, name: 'Practice' }), makeAccount({ id: 30, name: 'Short seller', world_id: 2 })]
    window.localStorage.setItem('sq:u7:selection', JSON.stringify({ worldId: 2, accountId: 30 }))
    const { queryClient } = openTab(
      'tab',
      () => accounts,
      () => worlds,
    )
    await screen.findByText('account: Short seller')
    worlds = worlds.slice(0, 1)
    await act(() => queryClient.invalidateQueries({ queryKey: worldKeys.all }))
    expect(await screen.findByText('account: Practice')).toBeInTheDocument()
    expect(screen.getByText('replaced: 1')).toBeInTheDocument()
    expect(screen.getByText('Another world is selected')).toBeInTheDocument()
    expect(screen.getByText('“The crash” is no longer among your worlds. “Practice” in “Live” is selected now.')).toBeInTheDocument()
  })

  it('replaces a stored account that is gone since the last visit without a word', async () => {
    window.localStorage.setItem('sq:u7:selection', JSON.stringify({ worldId: 1, accountId: 99 }))
    openTab('tab', () => [makeAccount({ id: 12, name: 'Practice' })])
    expect(await screen.findByText('account: Practice')).toBeInTheDocument()
    expect(screen.getByText('replaced: 0')).toBeInTheDocument()
    expect(screen.queryByText('Another account is selected')).not.toBeInTheDocument()
  })
})
