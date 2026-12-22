import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { Tabs } from '@/ui'

import { SectionNav } from './SectionNav'

const LINKS = ['one', 'two', 'three', 'four'].map((name) => ({ to: `/${name}`, label: name }))

describe('SectionNav', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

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
    expect(screen.getByRole('navigation', { name: 'Sections' }).scrollLeft).toBe(174)
  })

  it('does so again when the bar gets narrower, for tabs with panels too', () => {
    let width = 1000
    let resized: () => void = () => undefined
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: () => void) { resized = callback }
      observe() {}
      disconnect() {}
    })
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      const index = LINKS.findIndex((link) => link.label === this.textContent)
      return index < 0 ? new DOMRect(0, 0, width, 36) : new DOMRect(index * 100, 0, 100, 36)
    })
    render(<Tabs aria-label="Parts" value="four" tabs={LINKS.map(({ label }) => ({ value: label, label }))} />)
    const bar = screen.getByRole('tablist', { name: 'Parts' })
    expect(bar.scrollLeft).toBe(0)
    width = 250
    resized()
    expect(bar.scrollLeft).toBe(174)
  })
})
