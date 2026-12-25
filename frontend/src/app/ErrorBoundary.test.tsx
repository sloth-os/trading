import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Outlet } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { mockApi } from '@/features/trade/testing'
import { makeUser, renderRoutes } from '@/test/render'
import { SettingsIcon } from '@/ui'

import { defineFeature } from './feature'
import { lazySection } from './lazySection'
import { buildRoutes } from './router'

/** What a browser throws when the file of a page is not there, and what the build throws when its styles are not. */
const MISSING = [
  ['Chrome', new TypeError('Failed to fetch dynamically imported module: http://localhost/assets/BacktestsPage-CLXFWL9L.js')],
  ['Firefox', new TypeError('error loading dynamically imported module: http://localhost/assets/BacktestsPage-CLXFWL9L.js')],
  ['Safari', new TypeError('Importing a module script failed.')],
  ['a style sheet', new Error('Unable to preload CSS for /assets/index-abc.css')],
] as const
const NOT_LOADED = 'This part of the application could not be loaded'

const section = vi.fn<() => Promise<{ default: () => React.ReactNode }>>()
const page = vi.fn<() => Promise<{ Component: () => React.ReactNode }>>()
let broken = false

function Fragile() {
  if (broken) throw new Error('The figures do not add up.')
  return <p>All is well</p>
}

function renderApp(path: string) {
  const { routes } = buildRoutes([
    defineFeature({
      id: 'area',
      routes: [
        { path: 'area', element: <><nav aria-label="Sections of the area">Tabs</nav><Outlet /></>, children: [{ path: 'page', hydrateFallbackElement: <p>Loading</p>, lazy: page }] },
        { path: 'fragile', element: <Fragile /> },
      ],
      nav: [{ id: 'area', label: 'Area', to: '/area/page', icon: SettingsIcon, order: 1 }],
      settings: [
        { id: 'one', label: 'One', path: 'one', order: 1, element: lazySection(async () => () => <p>Section one</p>) },
        { id: 'two', label: 'Two', path: 'two', order: 2, element: lazySection(async () => (await section()).default) },
      ],
    }),
  ])
  return renderRoutes(routes, { path, session: { status: 'authenticated', user: makeUser() } })
}

beforeEach(() => {
  mockApi(() => undefined)
  section.mockReset()
  page.mockReset()
  broken = false
  // React reports what a boundary has caught.
  vi.spyOn(console, 'error').mockImplementation(() => {})
})

describe('a page whose code cannot be loaded', () => {
  it.each(MISSING)('says so in plain words and leaves everything around it (%s)', async (_name, error) => {
    page.mockRejectedValue(error)
    const { router } = renderApp('/settings/one')
    expect(await screen.findByText('Section one')).toBeInTheDocument()
    await act(() => router.navigate('/area/page'))

    expect(await screen.findByRole('alert')).toHaveTextContent(NOT_LOADED)
    expect(screen.getByRole('alert')).not.toHaveTextContent(/assets|module|css/i)
    expect(screen.getByRole('banner')).toBeInTheDocument()
    expect(screen.getByRole('navigation', { name: 'Main' })).toBeInTheDocument()
    expect(screen.getByRole('navigation', { name: 'Sections of the area' })).toBeInTheDocument()
  })

  it('is loaded anew with everything else by "Try again"', async () => {
    const reload = vi.fn()
    vi.stubGlobal('location', { ...window.location, reload })
    page.mockRejectedValue(MISSING[0][1])
    renderApp('/area/page')
    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }))
    expect(reload).toHaveBeenCalledTimes(1)
    vi.unstubAllGlobals()
  })

  it('leaves the links to the other sections of the settings, and is asked for again at the next visit', async () => {
    section.mockRejectedValueOnce(MISSING[0][1])
    const { router } = renderApp('/settings/two')
    expect(await screen.findByRole('alert')).toHaveTextContent(NOT_LOADED)
    await userEvent.click(screen.getByRole('link', { name: 'One' }))
    expect(await screen.findByText('Section one')).toBeInTheDocument()

    section.mockResolvedValue({ default: () => <p>Section two</p> })
    await act(() => router.navigate('/settings/two'))
    expect(await screen.findByText('Section two')).toBeInTheDocument()
    expect(screen.queryByText('Section one')).not.toBeInTheDocument()
    expect(section).toHaveBeenCalledTimes(2)
  })
})

describe('a page that fails to render', () => {
  it('starts anew with "Try again", and keeps the navigation meanwhile', async () => {
    broken = true
    renderApp('/fragile?day=3')
    expect(await screen.findByRole('alert')).toHaveTextContent('The figures do not add up.')
    expect(screen.getByRole('navigation', { name: 'Main' })).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    broken = false
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(screen.getByText('All is well')).toBeInTheDocument())
  })
})
