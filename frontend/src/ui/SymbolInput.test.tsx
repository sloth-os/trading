import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { mockApi } from '@/features/trade/testing'
import type { SearchHit } from '@/lib/api/types'
import { renderWithProviders } from '@/test/render'

import { SymbolInput } from './SymbolInput'

const hit = (symbol: string, name: string): SearchHit => ({ symbol, name, exchange: 'SYN', asset_class: 'synthetic', currency: 'USD' })
const MARKET = [hit('SYN-ALFA', 'Alfa Robotics'), hit('SYN-ALPS', 'Alps Robotics'), hit('SYN-ALP', 'Alp Dairy')]

afterEach(() => vi.unstubAllGlobals())

function openField() {
  mockApi((call) => {
    if (call.path !== '/market/search') return undefined
    const q = (call.query.get('q') ?? '').toLowerCase()
    return { body: MARKET.filter((item) => `${item.symbol} ${item.name}`.toLowerCase().includes(q)) }
  })
  const picked = vi.fn()
  function Form() {
    const [text, setText] = useState('')
    return (
      <>
        <SymbolInput aria-label="Symbol" value={text} onValueChange={setText} onSelect={(chosen) => picked(chosen.symbol)} />
        <button>Buy</button>
        <p>Some text of the page</p>
      </>
    )
  }
  renderWithProviders(<Form />)
  return { picked, field: screen.getByRole('combobox', { name: 'Symbol' }), user: userEvent.setup() }
}

it('takes the first hit when the name of an instrument was typed, and shows beforehand which one that is', async () => {
  const { picked, field, user } = openField()
  await user.type(field, 'robotics')
  expect(await screen.findByRole('option', { name: /SYN-ALFA/, selected: true })).toBeInTheDocument()
  await user.keyboard('{Enter}')
  expect(picked).toHaveBeenCalledExactlyOnceWith('SYN-ALFA')
  expect(field).toHaveValue('SYN-ALFA')
})

it('takes the symbol that was typed, also when it is not the first hit', async () => {
  const { picked, field, user } = openField()
  await user.type(field, 'syn-alp')
  expect(await screen.findByRole('option', { name: /Alp Dairy/, selected: true })).toBeInTheDocument()
  await user.keyboard('{Enter}')
  expect(picked).toHaveBeenCalledExactlyOnceWith('SYN-ALP')
})

it('takes the hit that the arrow keys lead to', async () => {
  const { picked, field, user } = openField()
  await user.type(field, 'robotics')
  await screen.findAllByRole('option')
  await user.keyboard('{ArrowDown}')
  expect(field).toHaveAttribute('aria-activedescendant', screen.getByRole('option', { name: /SYN-ALPS/ }).id)
  await user.keyboard('{Enter}')
  expect(picked).toHaveBeenCalledExactlyOnceWith('SYN-ALPS')
})

it('takes a text without a hit as it was typed', async () => {
  const { picked, field, user } = openField()
  await user.type(field, 'brk.b')
  await screen.findByText(/Press Enter to use it as typed/)
  await user.keyboard('{Enter}')
  expect(picked).toHaveBeenCalledExactlyOnceWith('BRK.B')
})

it('closes the list when the keyboard leaves the field', async () => {
  const { picked, field, user } = openField()
  await user.type(field, 'robotics')
  await screen.findAllByRole('option')
  // Browsers make a box that scrolls a stop of its own, and a click would then leave the field.
  expect(screen.getByRole('listbox')).toHaveAttribute('tabindex', '-1')
  await user.tab()
  expect(screen.getByRole('button', { name: 'Buy' })).toHaveFocus()
  expect(field).toHaveAttribute('aria-expanded', 'false')
  expect(screen.queryByRole('option')).not.toBeInTheDocument()
  // The text stays, and nothing was chosen for the person.
  expect(field).toHaveValue('robotics')
  expect(picked).not.toHaveBeenCalled()
})

it('takes a hit with the mouse and keeps the focus in the field', async () => {
  const { picked, field, user } = openField()
  await user.type(field, 'robotics')
  await user.click(await screen.findByRole('option', { name: /SYN-ALPS/ }))
  expect(picked).toHaveBeenCalledExactlyOnceWith('SYN-ALPS')
  expect(field).toHaveFocus()
  await waitFor(() => expect(field).toHaveAttribute('aria-expanded', 'false'))
})
