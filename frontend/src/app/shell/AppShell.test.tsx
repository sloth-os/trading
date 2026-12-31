import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Navigate } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { mockApi } from '@/features/trade/testing'
import { makeUser, renderRoutes } from '@/test/render'
import { SettingsIcon, SparklesIcon } from '@/ui'

import { buildRegistry, defineFeature } from '../feature'
import { AppShell } from './AppShell'

const registry = buildRegistry([
  defineFeature({ id: 'copilot', sidePanel: { id: 'copilot', title: 'Copilot', icon: SparklesIcon, component: ({ onClose }) => <button onClick={onClose}>Docked conversation</button>, page: '/ai/copilot' } }),
  defineFeature({ id: 'settings', nav: [{ id: 'settings', label: 'Settings', to: '/settings', icon: SettingsIcon, order: 1 }] }),
])

/** A window of this width in rem. The shell asks only for the least width. */
function windowOf(width: number) {
  vi.spyOn(window, 'matchMedia').mockImplementation((query) => Object.assign(new EventTarget(), { matches: width >= Number.parseFloat(/min-width: ([\d.]+)rem/.exec(query)?.[1] ?? 'Infinity'), media: query }) as MediaQueryList)
}

function renderShell(path: string) {
  return renderRoutes([{ path: '/', element: <AppShell registry={registry} />, children: [{ path: '*', element: <p>A page</p> }] }], { path, session: { status: 'authenticated', user: makeUser() } })
}

describe('the docked panel', () => {
  beforeEach(() => {
    window.localStorage.setItem('sq:u7:sidePanel.open', 'true')
    mockApi(() => undefined)
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('is not docked on its own full page, and is back on the next page', async () => {
    windowOf(80)
    const { router } = renderShell('/ai/copilot/12')
    expect(await screen.findByText('A page')).toBeInTheDocument()
    expect(screen.queryByText('Docked conversation')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Copilot/ })).not.toBeInTheDocument()

    await act(() => router.navigate('/ai/analyst'))
    expect(await screen.findByText('Docked conversation')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Close Copilot' })).toHaveLength(2)

    await act(() => router.navigate('/ai/copilot'))
    expect(screen.queryByText('Docked conversation')).not.toBeInTheDocument()
  })

  it.each([
    ['a phone', 23],
    ['a tablet', 64],
    ['a window one pixel too narrow to dock it', 79.9375],
  ])('covers %s only on demand and gives way to the next page', async (_name, width) => {
    windowOf(width)
    const { router } = renderShell('/markets')
    expect(await screen.findByText('A page')).toBeInTheDocument()
    expect(screen.queryByText('Docked conversation')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Open Copilot' }))
    expect(await screen.findByText('Docked conversation')).toBeInTheDocument()
    await act(() => router.navigate('/trade'))
    expect(screen.queryByText('Docked conversation')).not.toBeInTheDocument()
  })

  it.each([
    ['its own button', () => screen.getAllByRole('button', { name: 'Close Copilot' })[1]!],
    ['a control of its content', () => screen.getByRole('button', { name: 'Docked conversation' })],
  ])('gives the focus back to the button in the header when it is closed with %s', async (_name, control) => {
    windowOf(80)
    const user = userEvent.setup()
    renderShell('/markets')
    await screen.findByText('Docked conversation')
    await user.click(control())
    expect(screen.queryByText('Docked conversation')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Open Copilot' })).toHaveFocus()
  })

  it('takes the keyboard where it covers the page, and Escape closes it', async () => {
    windowOf(64)
    const user = userEvent.setup()
    renderShell('/markets')
    await user.click(await screen.findByRole('button', { name: 'Open Copilot' }))
    const panel = screen.getByRole('complementary', { name: 'Copilot' })
    expect(within(panel).getByRole('button', { name: 'Close Copilot' })).toHaveFocus()
    await user.tab()
    expect(within(panel).getByText('Docked conversation')).toHaveFocus()
    // Escape first closes what is open in front of the panel.
    await user.click(screen.getByRole('button', { name: /Account menu/ }))
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(panel).toBeInTheDocument()

    within(panel).getByText('Docked conversation').focus()
    await user.keyboard('{Escape}')
    expect(panel).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Open Copilot' })).toHaveFocus()
  })
})

describe('the navigation of a phone', () => {
  beforeEach(() => void mockApi(() => undefined))
  afterEach(() => vi.restoreAllMocks())

  it('is closed by the way back of the browser', async () => {
    windowOf(23)
    const user = userEvent.setup()
    const { router } = renderShell('/markets')
    await screen.findByText('A page')
    await act(() => router.navigate('/trade'))
    await user.click(screen.getByRole('button', { name: 'Open navigation' }))
    expect(screen.getByRole('dialog', { name: 'SlothQuant' })).toBeInTheDocument()
    await act(() => router.navigate(-1))
    expect(router.state.location.pathname).toBe('/markets')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('main')).toHaveFocus())
  })
})

describe('the keyboard after a change of page', () => {
  beforeEach(() => void mockApi(() => undefined))
  afterEach(() => vi.unstubAllGlobals())

  const open = (path: string) =>
    renderRoutes(
      [
        {
          path: '/',
          element: <AppShell registry={registry} />,
          children: [
            { path: 'form', element: <button>Start</button> },
            { path: 'result', element: <p>The result</p> },
            { path: 'settings', element: <Navigate to="/settings/profile" replace /> },
            { path: 'settings/profile', element: <p>The profile</p> },
          ],
        },
      ],
      { path, session: { status: 'authenticated', user: makeUser() } },
    )

  it('goes on in the new page when the control that led there is gone', async () => {
    const { router } = open('/form')
    const start = await screen.findByRole('button', { name: 'Start' })
    // A page that was opened directly starts at the top, with the link that skips the navigation.
    expect(document.body).toHaveFocus()
    start.focus()
    await act(() => router.navigate('/result'))
    expect(await screen.findByText('The result')).toBeInTheDocument()
    expect(screen.getByRole('main')).toHaveFocus()
  })

  it('begins in the page after signing in, where the button that led there is gone', async () => {
    vi.stubGlobal('navigator', Object.assign(Object.create(navigator) as object, { userActivation: { hasBeenActive: true } }))
    open('/result')
    await screen.findByText('The result')
    await waitFor(() => expect(screen.getByRole('main')).toHaveFocus())
  })

  it('starts at the top when a page that was opened directly leads on to another one by itself', async () => {
    vi.stubGlobal('navigator', Object.assign(Object.create(navigator) as object, { userActivation: { hasBeenActive: false } }))
    const { router } = open('/form')
    await screen.findByRole('button', { name: 'Start' })
    await act(() => router.navigate('/result', { replace: true }))
    expect(await screen.findByText('The result')).toBeInTheDocument()
    expect(document.body).toHaveFocus()
  })

  it.each([
    ['the navigation', (user: ReturnType<typeof userEvent.setup>) => user.click(within(screen.getByRole('navigation', { name: 'Main' })).getByRole('link', { name: 'Settings' }))],
    [
      'the navigation of a phone',
      async (user: ReturnType<typeof userEvent.setup>) => {
        await user.click(screen.getByRole('button', { name: 'Open navigation' }))
        await user.click(within(screen.getByRole('dialog')).getByRole('link', { name: 'Settings' }))
      },
    ],
    [
      'the account menu',
      async (user: ReturnType<typeof userEvent.setup>) => {
        await user.click(screen.getByRole('button', { name: /Account menu/ }))
        await user.keyboard('{ArrowDown}{Enter}')
      },
    ],
  ])('goes on in the page that was chosen in %s, where its keys scroll', async (_name, choose) => {
    const user = userEvent.setup()
    open('/form')
    await screen.findByRole('button', { name: 'Start' })
    await choose(user)
    expect(await screen.findByText('The profile')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('main')).toHaveFocus())
    // The page that is open already, chosen once more.
    const link = within(screen.getByRole('navigation', { name: 'Main' })).getByRole('link', { name: 'Settings' })
    link.focus()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(screen.getByRole('main')).toHaveFocus())
  })

  it('stays where it is when its control is still there', async () => {
    const { router } = open('/form')
    await screen.findByRole('button', { name: 'Start' })
    const home = screen.getByRole('link', { name: /start page/ })
    home.focus()
    await act(() => router.navigate('/result'))
    expect(home).toHaveFocus()
  })

  it('stays there also when the page before was chosen in the navigation', async () => {
    const user = userEvent.setup()
    const { router } = open('/form')
    await screen.findByRole('button', { name: 'Start' })
    await user.click(within(screen.getByRole('navigation', { name: 'Main' })).getByRole('link', { name: 'Settings' }))
    await waitFor(() => expect(screen.getByRole('main')).toHaveFocus())
    // As the search of the header does it: Enter in its field leads to the next page.
    const search = screen.getByRole('button', { name: 'Open navigation' })
    search.focus()
    await act(() => router.navigate('/result'))
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)))
    expect(search).toHaveFocus()
  })
})
