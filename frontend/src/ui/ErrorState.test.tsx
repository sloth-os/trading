import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState, type ReactNode } from 'react'
import { expect, it } from 'vitest'

import { ApiError, networkError } from '@/lib/api'

import { ErrorState } from './Display'
import { ToastProvider, useToast } from './Toast'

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

it('does not claim that an action failed when it got no answer', async () => {
  function Page() {
    const toast = useToast()
    return (
      <>
        <button onClick={() => toast.error('Could not pause the bot', networkError(undefined, true))}>Pause</button>
        <button onClick={() => toast.error('Could not fork the strategy', networkError(undefined, true), 'Look at the list of your strategies.')}>Fork</button>
      </>
    )
  }
  const { rerender } = render(<ErrorState title="The bot could not be paused" error={networkError(undefined, true)} />)
  expect(screen.getByRole('alert')).toHaveTextContent('No answer from the serverThe action may have been carried out all the same. Look at the page before you repeat it.')
  expect(screen.queryByText(/could not/i)).not.toBeInTheDocument()
  rerender(<ErrorState title="Could not load the bots" error={networkError()} />)
  expect(screen.getByRole('alert')).toHaveTextContent('Could not load the botsCould not reach the server.')
  // What does not show on this page: the message says where to look.
  rerender(<ErrorState title="The backtest could not be started" error={networkError(undefined, true)} unsure="Look at the list of backtests." />)
  expect(screen.getByRole('alert')).toHaveTextContent('No answer from the serverLook at the list of backtests.')
  rerender(<ErrorState title="The backtest could not be started" error={refused([], 'Too many symbols.')} unsure="Look at the list of backtests." />)
  expect(screen.getByRole('alert')).toHaveTextContent('The backtest could not be startedToo many symbols.')
  rerender(<ToastProvider><Page /></ToastProvider>)
  await userEvent.setup().click(screen.getByRole('button', { name: 'Pause' }))
  expect(await screen.findByText('No answer from the server')).toBeInTheDocument()
  expect(screen.getByText('The action may have been carried out all the same. Look at the page before you repeat it.')).toBeInTheDocument()
  await userEvent.setup().click(screen.getByRole('button', { name: 'Fork' }))
  expect(await screen.findByText('Look at the list of your strategies.')).toBeInTheDocument()
  expect(screen.queryByText(/could not/i)).not.toBeInTheDocument()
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
