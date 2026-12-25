import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { CopyButton } from './Code'
import { Dialog } from './Overlays'

/** What the browser puts on the clipboard: the selected text of the field that has the focus. It reports success in any case. */
let clipboard = ''
beforeEach(() => {
  clipboard = ''
  document.execCommand = vi.fn(() => {
    const field = document.activeElement
    if (field instanceof HTMLTextAreaElement) clipboard = field.value.slice(field.selectionStart, field.selectionEnd)
    return true
  })
})
afterEach(() => Reflect.deleteProperty(document, 'execCommand'))

const inDialog = (
  <Dialog open modalOnly onOpenChange={() => {}} title="Copy your new token">
    <CopyButton text="sq_123" label="Copy token" />
  </Dialog>
)

it.each([
  ['a page', <CopyButton key="1" text="sq_123" label="Copy token" />],
  ['a dialog', inDialog],
])('copies from %s without https, where the browser offers no clipboard', async (_place, content) => {
  expect(navigator.clipboard).toBeUndefined()
  render(content)
  const button = await screen.findByRole('button', { name: 'Copy token' })
  fireEvent.click(button)
  await screen.findByRole('button', { name: /Copied/ })
  expect(clipboard).toBe('sq_123')
  expect(button).toHaveFocus()
})

it('does not claim to have copied what the browser would not take', async () => {
  // Something else on the page keeps the focus.
  const other = document.createElement('input')
  document.body.appendChild(other)
  const hold = () => other.focus()
  document.addEventListener('focusin', hold)
  render(<CopyButton text="sq_123" />)
  fireEvent.click(screen.getByRole('button', { name: 'Copy' }))
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Copy failed: select the text instead'))
  document.removeEventListener('focusin', hold)
  other.remove()
})
