import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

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
})
