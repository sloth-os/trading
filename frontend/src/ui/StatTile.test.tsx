import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { StatTile } from './Display'

/** jsdom has no layout: text is as wide as its characters at the element's font size, in a box of 140 px. */
function layOut() {
  vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(140)
  vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockImplementation(function (this: HTMLElement) {
    return Math.max(140, (this.textContent ?? '').length * Number.parseFloat(this.style.fontSize || '1.5') * 16 * 0.6)
  })
}

describe('StatTile', () => {
  afterEach(() => vi.restoreAllMocks())

  it('shows a short amount in the usual size and a long one completely in a smaller one', () => {
    layOut()
    const { rerender } = render(<StatTile label="Equity" value="$1,000.00" />)
    expect(screen.getByText('$1,000.00')).toHaveStyle({ fontSize: '1.5rem' })

    rerender(<StatTile label="Equity" value="$1,000,006,569.12" />)
    const figure = screen.getByText('$1,000,006,569.12')
    expect(figure).toHaveStyle({ fontSize: '0.75rem' })
    expect(figure.scrollWidth).toBeLessThanOrEqual(figure.clientWidth)

    rerender(<StatTile label="Equity" value="$1,000.00" />)
    expect(screen.getByText('$1,000.00')).toHaveStyle({ fontSize: '1.5rem' })
  })
})
