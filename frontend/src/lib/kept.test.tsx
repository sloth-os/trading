import { act, fireEvent, render, screen } from '@testing-library/react'
import { useRef, useState } from 'react'
import { createMemoryRouter, Link, Outlet } from 'react-router'
import { RouterProvider } from 'react-router/dom'
import { expect, it, vi } from 'vitest'

import { renderRoutes, TestProviders } from '@/test/render'
import { useCursorPagination } from '@/ui'
import { forgetKept, useKept, useKeptPlace } from './kept'

function List() {
  const [account, setAccount] = useState(1)
  const [search, setSearch] = useKept('search', '')
  const [own, setOwn] = useKept(null, '')
  const pager = useCursorPagination(`orders ${account}`, 25)
  const turn = pager.bind({ items: [1], next_cursor: `after ${pager.page}` })
  return (
    <>
      <input aria-label="Search" value={search} onChange={(event) => setSearch(event.target.value)} />
      <input aria-label="Not kept" value={own} onChange={(event) => setOwn(event.target.value)} />
      <p>
        page {pager.page}, {pager.cursor ?? 'the first'}, {pager.limit} rows
      </p>
      <button onClick={turn.onNext}>Next</button>
      <button onClick={() => pager.setLimit(100)}>100 rows</button>
      <button onClick={() => setAccount(3 - account)}>Other account</button>
      <Link to="/item">Item</Link>
    </>
  )
}

const Other = () => <List />

const pages = [
  { path: '/list', element: <List /> },
  { path: '/other', element: <Other /> },
  { path: '/item', element: <Link to="/list">All</Link> },
]
const typed = () => ['Search', 'Not kept'].map((name) => (screen.getByLabelText(name) as HTMLInputElement).value)

it('brings back what a list showed, and only on the way back', async () => {
  const { router } = renderRoutes(pages, { path: '/list' })
  fireEvent.change(screen.getByLabelText('Search'), { target: { value: 'momentum' } })
  fireEvent.change(screen.getByLabelText('Not kept'), { target: { value: 'x' } })
  fireEvent.click(screen.getByRole('button', { name: '100 rows' }))
  fireEvent.click(screen.getByRole('button', { name: 'Next' }))
  fireEvent.click(screen.getByRole('button', { name: 'Next' }))
  expect(screen.getByText('page 3, after 2, 100 rows')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('link', { name: 'Item' }))

  fireEvent.click(await screen.findByRole('link', { name: 'All' }))
  expect(await screen.findByText('page 1, the first, 25 rows')).toBeInTheDocument()
  expect(typed()).toEqual(['', ''])

  await act(() => router.navigate(-2))
  expect(await screen.findByText('page 3, after 2, 100 rows')).toBeInTheDocument()
  expect(typed()).toEqual(['momentum', ''])
  await act(() => router.navigate(2))
  expect(typed()).toEqual(['', ''])
})

it('keeps the lists of two accounts apart', () => {
  renderRoutes(pages, { path: '/list' })
  fireEvent.click(screen.getByRole('button', { name: 'Next' }))
  fireEvent.click(screen.getByRole('button', { name: 'Other account' }))
  expect(screen.getByText('page 1, the first, 25 rows')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Other account' }))
  expect(screen.getByText('page 2, after 1, 25 rows')).toBeInTheDocument()
})

it('keeps two pages apart that the router has not made itself', async () => {
  forgetKept()
  // The browser has no key for an entry such as that of a link to "#main".
  const entries = ['/list', '/other'].map((pathname) => ({ pathname, key: 'default' }))
  const router = createMemoryRouter(pages, { initialEntries: entries, initialIndex: 0 })
  render(<RouterProvider router={router} />, { wrapper: TestProviders })
  fireEvent.click(screen.getByRole('button', { name: 'Next' }))
  await act(() => router.navigate(1))
  expect(router.state.location).toMatchObject({ pathname: '/other', key: 'default' })
  expect(screen.getByText('page 1, the first, 25 rows')).toBeInTheDocument()
  await act(() => router.navigate(-1))
  expect(screen.getByText('page 2, after 1, 25 rows')).toBeInTheDocument()
})

it('forgets it when the user leaves', async () => {
  const { router } = renderRoutes(pages, { path: '/list' })
  fireEvent.change(screen.getByLabelText('Search'), { target: { value: 'mine' } })
  fireEvent.click(screen.getByRole('link', { name: 'Item' }))
  await screen.findByRole('link', { name: 'All' })
  forgetKept()
  await act(() => router.navigate(-1))
  expect(typed()).toEqual(['', ''])
})

/** jsdom has no layout: the box is as long as `length` says. */
function box(element: HTMLElement, length: { now: number }) {
  let top = 0
  Object.defineProperty(element, 'scrollTop', {
    get: () => top,
    set: (value: number) => {
      top = Math.min(value, length.now)
      fireEvent.scroll(element)
    },
    configurable: true,
  })
}

function Shell() {
  const main = useRef<HTMLElement>(null)
  return (
    <main ref={main} onScroll={useKeptPlace(main)}>
      <div>
        <Outlet />
      </div>
    </main>
  )
}

it('returns to the place in a page as soon as the page is long enough', async () => {
  const grown: (() => void)[] = []
  vi.stubGlobal(
    'ResizeObserver',
    class {
      constructor(report: () => void) {
        grown.push(report)
      }
      observe() {}
      disconnect() {}
    },
  )
  const { router } = renderRoutes([{ element: <Shell />, children: pages }], { path: '/list' })
  const length = { now: 2000 }
  const main = screen.getByRole('main')
  box(main, length)
  main.scrollTop = 700
  fireEvent.click(screen.getByRole('link', { name: 'Item' }))
  await screen.findByRole('link', { name: 'All' })
  expect(main.scrollTop).toBe(0)

  // The rows of the list are not there yet.
  length.now = 100
  await act(() => router.navigate(-1))
  expect(main.scrollTop).toBe(100)
  length.now = 1500
  grown.at(-1)?.()
  expect(main.scrollTop).toBe(700)

  // Another way back, and the reader scrolls before the rows arrive.
  await act(() => router.navigate(1))
  length.now = 100
  await act(() => router.navigate(-1))
  fireEvent.wheel(main)
  length.now = 1500
  main.scrollTop = 40
  await act(() => router.navigate(1))
  await act(() => router.navigate(-1))
  expect(main.scrollTop).toBe(40)

  // The same page with another address (a tab) stays where it is.
  await act(() => router.navigate('/list?tab=orders'))
  expect(main.scrollTop).toBe(40)
  vi.unstubAllGlobals()
})
