import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { FormEvent } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { Button } from './Button'

describe('Button', () => {
  it('keeps its icons when it renders another element', () => {
    render(
      <Button asChild leftIcon={<svg data-testid="left" />} rightIcon={<svg data-testid="right" />}>
        <a href="/backtests/new">New backtest</a>
      </Button>,
    )
    const link = screen.getByRole('link', { name: 'New backtest' })
    expect(link).toHaveAttribute('href', '/backtests/new')
    expect(link).toContainElement(screen.getByTestId('left'))
    expect(link).toContainElement(screen.getByTestId('right'))
  })

  it('takes no second press while it waits, and keeps the focus', async () => {
    const [send, submit] = [vi.fn(), vi.fn((event: FormEvent) => event.preventDefault())]
    const form = (loading: boolean) => (
      <form onSubmit={submit}>
        <input aria-label="Quantity" />
        <Button loading={loading} onClick={send}>
          Send
        </Button>
        <Button type="submit" loading={loading} disabled={loading}>
          Order
        </Button>
      </form>
    )
    const { rerender } = render(form(false))
    const user = userEvent.setup()
    const button = screen.getByRole('button', { name: 'Order' })
    await user.click(button)
    expect(submit).toHaveBeenCalledTimes(1)
    rerender(form(true))
    expect(button).toHaveFocus()
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).toHaveAttribute('aria-busy', 'true')
    await user.keyboard('{Enter}')
    await user.click(button)
    await user.click(screen.getByRole('button', { name: 'Send' }))
    await user.type(screen.getByLabelText('Quantity'), '1{Enter}')
    expect(submit).toHaveBeenCalledTimes(1)
    expect(send).not.toHaveBeenCalled()
  })

  it('sends a form once when it is double-clicked, and takes every click elsewhere', async () => {
    const [step, submit] = [vi.fn(), vi.fn((event: FormEvent) => event.preventDefault())]
    render(
      <form onSubmit={submit}>
        <Button onClick={step}>Step 1 day</Button>
        <Button type="submit">Order</Button>
      </form>,
    )
    const user = userEvent.setup()
    await user.dblClick(screen.getByRole('button', { name: 'Order' }))
    await user.dblClick(screen.getByRole('button', { name: 'Step 1 day' }))
    expect(submit).toHaveBeenCalledTimes(1)
    expect(step).toHaveBeenCalledTimes(2)
  })
})
