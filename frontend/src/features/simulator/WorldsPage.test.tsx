import { fireEvent, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { renderWithProviders } from '@/test/render'

import { mockApi } from '../trade/testing'
import { CreateWorldDialog } from './WorldsPage'

afterEach(() => vi.unstubAllGlobals())

const WARNING = 'Real prices may be missing'

function open(dataMode: 'live' | 'synthetic') {
  mockApi((call) => {
    if (call.path === '/meta') return { body: { name: 'SlothQuant', version: '0', registration_mode: 'open', data_mode: dataMode, features: {}, disclaimers: [] } }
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

it('does not warn on an installation that generates its prices', async () => {
  open('synthetic')
  await screen.findByRole('option', { name: 'Synthetic market' })
  await userEvent.setup().selectOptions(screen.getByLabelText('Data'), 'market')
  fireEvent.change(screen.getByLabelText(/^Start date/), { target: { value: '2001-01-02' } })
  expect(screen.queryByText(WARNING)).not.toBeInTheDocument()
})
