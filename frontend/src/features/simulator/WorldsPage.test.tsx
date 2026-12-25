import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { renderRoutes, renderWithProviders } from '@/test/render'

import { apiError, makeAccount, makeWorld, mockApi } from '../trade/testing'
import { CreateWorldDialog, WorldsPage } from './WorldsPage'

afterEach(() => vi.unstubAllGlobals())

const WARNING = 'Real prices may be missing'

function open(dataMode: 'live' | 'synthetic' | (() => string), create?: () => Promise<never>) {
  mockApi((call) => {
    if (create && call.path === '/worlds' && call.method === 'POST') return create()
    if (call.path === '/meta') return { body: { name: 'SlothQuant', version: '0', registration_mode: 'open', data_mode: typeof dataMode === 'string' ? dataMode : dataMode(), features: {}, disclaimers: [] } }
    if (call.path === '/worlds/scenarios') return { body: [{ key: 'dotcom_bust', name: 'Dot-com bust', start: '2000-03-01', end: '2002-10-31', description: 'The technology bubble deflates.' }] }
    return undefined
  })
  const onClose = vi.fn()
  renderWithProviders(<CreateWorldDialog onClose={onClose} onCreated={vi.fn()} />)
  return onClose
}

it('keeps what was typed when Escape is pressed', async () => {
  const onClose = open('synthetic')
  const user = userEvent.setup()
  await user.type(await screen.findByLabelText(/^Name/), 'Spring')
  await user.keyboard('{Escape}')
  expect(onClose).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(onClose).toHaveBeenCalledTimes(1)
})

it('warns that real prices may be missing in a world that starts before every source has history', async () => {
  open('live')
  const user = userEvent.setup()
  const start = await screen.findByLabelText(/^Start date/)
  fireEvent.change(start, { target: { value: '2008-01-02' } })
  expect(screen.queryByText(WARNING)).not.toBeInTheDocument()
  fireEvent.change(start, { target: { value: '2001-01-02' } })
  expect(await screen.findByText(WARNING)).toBeInTheDocument()

  await user.selectOptions(screen.getByLabelText('Data'), 'synthetic')
  expect(screen.queryByText(WARNING)).not.toBeInTheDocument()

  await user.selectOptions(screen.getByLabelText('Data'), 'market')
  await user.click(screen.getByRole('radio', { name: 'A preset scenario' }))
  expect(screen.queryByText(WARNING)).not.toBeInTheDocument()
  await user.selectOptions(await screen.findByLabelText(/^Scenario/), 'dotcom_bust')
  expect(await screen.findByText(WARNING)).toBeInTheDocument()
})

it('does not claim that no world was made when the answer is lost', async () => {
  open('synthetic', () => Promise.reject(new TypeError('Failed to fetch')))
  fireEvent.change(await screen.findByLabelText(/^Start date/), { target: { value: '2024-01-02' } })
  await userEvent.setup().click(screen.getByRole('button', { name: 'Create world' }))
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('No answer from the simulator')
  expect(alert).toHaveTextContent('The world may have been created. Look at the list of worlds before you try again.')
})

it('does not warn on an installation that generates its prices', async () => {
  open('synthetic')
  await screen.findByRole('option', { name: 'Synthetic market' })
  await userEvent.setup().selectOptions(screen.getByLabelText('Data'), 'market')
  fireEvent.change(screen.getByLabelText(/^Start date/), { target: { value: '2001-01-02' } })
  expect(screen.queryByText(WARNING)).not.toBeInTheDocument()
})

it('offers the generated market first as soon as the server knows that it has no other, unless the user chose', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  try {
    let mode = 'connecting'
    open(() => mode)
    await waitFor(() => expect(screen.getByLabelText('Data')).toHaveValue('market'))
    await act(() => vi.advanceTimersByTimeAsync(100))
    mode = 'synthetic'
    await act(() => vi.advanceTimersByTimeAsync(2_500))
    await waitFor(() => expect(screen.getByLabelText('Data')).toHaveValue('synthetic'))
    fireEvent.change(screen.getByLabelText('Data'), { target: { value: 'market' } })
    await act(() => vi.advanceTimersByTimeAsync(61_000))
    expect(screen.getByLabelText('Data')).toHaveValue('market')
  } finally {
    vi.useRealTimers()
  }
})

it('names everything that is deleted with a world, closed accounts, bots and agents included', async () => {
  const open = makeAccount({ world_id: 2 })
  const closed = makeAccount({ id: 13, world_id: 2, status: 'closed' })
  const elsewhere = makeAccount({ id: 14, world_id: 1, status: 'closed' })
  let listsClosed = true
  mockApi((call) => {
    if (call.path === '/worlds') return { body: { items: [makeWorld()], next_cursor: null } }
    if (call.path !== '/accounts') return undefined
    if (call.query.get('include_closed') !== 'true') return { body: { items: [open], next_cursor: null } }
    return listsClosed ? { body: { items: [open, closed, elsewhere], next_cursor: null } } : apiError(503, 'database_unavailable', 'The database is not reachable.')
  })
  const user = userEvent.setup()
  const question = async () => {
    await user.click(await screen.findByRole('button', { name: 'Actions: Time machine' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Delete world' }))
    return screen.findByRole('alertdialog', { name: 'Delete Time machine?' })
  }
  const page = renderRoutes([{ path: '/', element: <WorldsPage /> }])
  const dialog = await question()
  await waitFor(() => expect(dialog).toHaveTextContent('The world, its 1 open account and 1 closed account are removed, with their orders, history, bots and agents. This cannot be undone.'))
  page.unmount()

  // The number is not needed to say what is lost.
  listsClosed = false
  renderRoutes([{ path: '/', element: <WorldsPage /> }])
  expect(await question()).toHaveTextContent('The world and all its accounts, open and closed, are removed, with their orders, history, bots and agents. This cannot be undone.')
})
