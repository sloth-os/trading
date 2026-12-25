import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState, type ReactNode } from 'react'
import { expect, it } from 'vitest'

import { ApiError } from '@/lib/api'

import { ErrorState } from './Display'

const refused = (fields: { field: string; message: string }[], message = 'The request is not valid.') => new ApiError({ status: 422, code: 'validation_failed', message, details: { fields } })
const reasons = () => screen.queryAllByRole('listitem').map((item) => item.textContent)

it('says which fields the server refused, and why, in the words of a form', () => {
  render(
    <ErrorState
      title="The backtest could not be started"
      error={refused([
        { field: 'body.config.symbols.1', message: "String should match pattern '^[A-Z0-9^][A-Z0-9.\\-=^]{0,31}$'" },
        { field: 'body.config.backtest.execution.slippage_bps', message: 'Input should be greater than or equal to 0' },
        { field: 'body', message: 'the start must be before the end' },
      ])}
    />,
  )
  expect(screen.getByRole('alert')).toHaveTextContent('The request is not valid.')
  expect(reasons()).toEqual([
    'Symbols 2: has characters that are not allowed here, or is too long',
    'Execution slippage bps: Input should be greater than or equal to 0',
    'the start must be before the end',
  ])
})

it('does not repeat what the message says already, and keeps a long list short', () => {
  const { rerender } = render(<ErrorState error={refused([{ field: 'end', message: 'The end is before the start.' }], 'The end is before the start.')} />)
  expect(reasons()).toEqual([])
  rerender(<ErrorState error={refused(Array.from({ length: 40 }, (_, index) => ({ field: `body.config.symbols.${index}`, message: 'unknown' })))} />)
  expect(reasons()).toEqual(['Symbols 1: unknown', 'Symbols 2: unknown', 'Symbols 3: unknown', 'Symbols 4: unknown', 'Symbols 5: unknown', 'Symbols 6: unknown', 'and 34 more'])
})

it.each([
  { place: 'in a part of the page that stays', Around: ({ children }: { children: ReactNode }) => <section>{children}</section> },
  { place: 'as the whole page', Around: ({ children }: { children: ReactNode }) => <>{children}</> },
])('lets the keyboard go on from where "Try again" was: $place', async ({ Around }) => {
  function Page() {
    const [failed, setFailed] = useState(true)
    return (
      <>
        <button>Top of the page</button>
        <main tabIndex={-1}>
          <Around>{failed ? <div><ErrorState error={new Error('The server is busy.')} onRetry={() => setFailed(false)} /></div> : <p>The report</p>}</Around>
          <button>Below it</button>
        </main>
      </>
    )
  }
  render(<Page />)
  const user = userEvent.setup()
  screen.getByRole('button', { name: 'Try again' }).focus()
  await user.keyboard('{Enter}')
  expect(screen.getByText('The report')).toBeInTheDocument()
  expect(document.body).not.toHaveFocus()
  await user.tab()
  expect(screen.getByRole('button', { name: 'Below it' })).toHaveFocus()
  expect(document.querySelectorAll('[tabindex]')).toHaveLength(1) // nothing stays behind
})
