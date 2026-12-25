import { fireEvent, screen, waitFor } from '@testing-library/react'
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

function openField({ answers = Promise.resolve(), ...field }: { answers?: Promise<void>; clearOnSelect?: boolean; several?: boolean } = {}) {
  mockApi(async (call) => {
    if (call.path !== '/market/search') return undefined
    await answers
    const q = (call.query.get('q') ?? '').toLowerCase()
    return { body: MARKET.filter((item) => `${item.symbol} ${item.name}`.toLowerCase().includes(q)) }
  })
  const picked = vi.fn()
  function Form() {
    const [text, setText] = useState('')
    return (
      <>
        <SymbolInput aria-label="Symbol" value={text} onValueChange={setText} onSelect={(chosen) => picked(chosen.symbol)} {...field} />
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

it('waits for the hits when Enter comes before them', async () => {
  let answer = () => {}
  const { picked, field, user } = openField({ answers: new Promise((resolve) => (answer = resolve)) })
  await user.type(field, 'robotics{Enter}')
  expect(screen.getByText(/^Searching…/)).toHaveTextContent('Searching… Press Enter again to use “robotics” as typed.')
  expect(picked).not.toHaveBeenCalled()
  answer()
  await waitFor(() => expect(picked).toHaveBeenCalledExactlyOnceWith('SYN-ALFA'))
  expect(field).toHaveValue('SYN-ALFA')
  expect(field).toHaveAttribute('aria-expanded', 'false')
})

it.each([
  { name: 'nothing is found', text: 'brk.b{Enter}', picks: ['BRK.B'] },
  { name: 'the keyboard goes on to the next field', text: 'robotics{Enter}{Tab}', picks: ['SYN-ALFA'] },
  { name: 'the keyboard goes on to the next field of a form that adds to a list', several: true, text: 'robotics{Enter}{Tab}', picks: ['SYN-ALFA'] },
  { name: 'the keyboard leaves the search of the page header', clearOnSelect: true, text: 'robotics{Enter}{Tab}', picks: [] },
  { name: 'the next entry of a list is typed', several: true, text: 'syn-alp{Enter}robotics{Enter}', picks: ['SYN-ALP', 'SYN-ALFA'] },
  { name: 'Enter is pressed again', text: 'robotics{Enter}{Enter}', picks: ['ROBOTICS'] },
  { name: 'the text changes before the answer', text: 'robotics{Enter}{Backspace}', picks: [] },
  { name: 'Escape closes the list', text: 'robotics{Enter}{Escape}', picks: [] },
])('keeps to what was meant when $name', async ({ text, picks, ...kind }: { name: string; text: string; picks: string[]; clearOnSelect?: boolean; several?: boolean }) => {
  let answer = () => {}
  const { picked, field, user } = openField({ answers: new Promise((resolve) => (answer = resolve)), clearOnSelect: kind.clearOnSelect, several: kind.several })
  await user.type(field, text)
  answer()
  await new Promise((resolve) => setTimeout(resolve, 300))
  expect(picked.mock.calls.flat()).toEqual(picks)
})

it('lets a mouse choose that is moved, not one that rests where the list opens', async () => {
  const { picked, field, user } = openField()
  await user.type(field, 'robotics')
  const second = await screen.findByRole('option', { name: /SYN-ALPS/ })
  fireEvent.pointerEnter(second)
  fireEvent.pointerOver(second)
  expect(second).toHaveAttribute('aria-selected', 'false')
  fireEvent.pointerMove(second)
  expect(second).toHaveAttribute('aria-selected', 'true')
  await user.keyboard('{Enter}')
  expect(picked).toHaveBeenCalledExactlyOnceWith('SYN-ALPS')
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
