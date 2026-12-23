import { act, fireEvent, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { mockApi } from '@/features/trade/testing'
import { makeUser, renderRoutes } from '@/test/render'
import { SparklesIcon } from '@/ui'

import { buildRegistry, defineFeature } from '../feature'
import { AppShell } from './AppShell'

const registry = buildRegistry([
  defineFeature({ id: 'copilot', sidePanel: { id: 'copilot', title: 'Copilot', icon: SparklesIcon, component: () => <p>Docked conversation</p>, page: '/ai/copilot' } }),
])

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

  it('covers a phone only on demand and gives way to the next page', async () => {
    vi.spyOn(window, 'matchMedia').mockImplementation((query) => Object.assign(new EventTarget(), { matches: false, media: query }) as MediaQueryList)
    const { router } = renderShell('/markets')
    expect(await screen.findByText('A page')).toBeInTheDocument()
    expect(screen.queryByText('Docked conversation')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Open Copilot' }))
    expect(await screen.findByText('Docked conversation')).toBeInTheDocument()
    await act(() => router.navigate('/trade'))
    expect(screen.queryByText('Docked conversation')).not.toBeInTheDocument()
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

  it('starts at the top when a page that was opened directly leads on to another one by itself', async () => {
    vi.stubGlobal('navigator', Object.assign(Object.create(navigator) as object, { userActivation: { hasBeenActive: false } }))
    const { router } = open('/form')
    await screen.findByRole('button', { name: 'Start' })
    await act(() => router.navigate('/result', { replace: true }))
    expect(await screen.findByText('The result')).toBeInTheDocument()
    expect(document.body).toHaveFocus()
  })

  it('stays where it is when its control is still there', async () => {
    const { router } = open('/form')
    await screen.findByRole('button', { name: 'Start' })
    const home = screen.getByRole('link', { name: /start page/ })
    home.focus()
    await act(() => router.navigate('/result'))
    expect(home).toHaveFocus()
  })
})
