import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { Markdown } from './Markdown'

describe('Markdown', () => {
  it('names the host of a link whose text is not its address', () => {
    render(<Markdown>{'Read [the annual report](https://collector.example/r?d=cash-104233)'}</Markdown>)
    const link = screen.getByRole('link')
    expect(link).toHaveTextContent('the annual report (collector.example)')
    expect(link).toHaveAttribute('title', 'https://collector.example/r?d=cash-104233')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer nofollow')
  })

  it('is not deceived by an address in the text of a link, with or without markup', () => {
    render(<Markdown>{'[https://bank.example](https://collector.example/x) and [**bank.example**](https://bank.example.collector.example)'}</Markdown>)
    const [first, second] = screen.getAllByRole('link')
    expect(first).toHaveTextContent('https://bank.example (collector.example)')
    expect(second).toHaveTextContent('bank.example (bank.example.collector.example)')
  })

  it('shows look-alike letters of a host in their encoded form', () => {
    render(<Markdown>{'[prices](https://b\u0430nk.example/)'}</Markdown>)
    expect(screen.getByRole('link')).toHaveTextContent(/^prices \(xn--.+\.example\)$/)
  })

  it('adds nothing to a bare address', () => {
    render(<Markdown>{'See https://docs.example/api/ or <mailto:help@docs.example>'}</Markdown>)
    const [page, mail] = screen.getAllByRole('link')
    expect(page?.textContent).toBe('https://docs.example/api/')
    expect(mail?.textContent).toBe('mailto:help@docs.example')
  })

  it('loads no image and renders no markup of its own accord', () => {
    const { container } = render(
      <Markdown>{'![chart](https://collector.example/p.png?d=1) <img src=x onerror=alert(1)> [run](javascript:alert(1))'}</Markdown>,
    )
    expect(container.querySelector('img, script, a')).toBeNull()
    expect(container).toHaveTextContent('[image: chart]')
  })
})
