import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { SectionNav } from './SectionNav'

const LINKS = ['one', 'two', 'three', 'four'].map((name) => ({ to: `/${name}`, label: name }))

describe('SectionNav', () => {
  afterEach(() => vi.restoreAllMocks())

  it('scrolls the tab of the current page into view where the bar is wider than the screen', () => {
    // jsdom has no layout: every tab is 100 px wide in a bar of 250 px.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const index = LINKS.findIndex((link) => link.label === this.textContent)
      return index < 0 ? new DOMRect(0, 0, 250, 36) : new DOMRect(index * 100, 0, 100, 36)
    })
    render(
      <MemoryRouter initialEntries={['/four']}>
        <SectionNav aria-label="Sections" links={LINKS} />
      </MemoryRouter>,
    )
    expect(screen.getByRole('link', { name: 'four' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('navigation', { name: 'Sections' }).scrollLeft).toBe(150)
  })
})
