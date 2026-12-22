import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { Button } from '@/ui'

import { ExpressionInput, SuggestionsProvider } from './ExpressionInput'
import type { Suggestion } from './spec'

const SUGGESTIONS: Suggestion[] = [
  { kind: 'function', name: 'sma', signature: 'sma(x, n)', description: 'Average', insert: 'sma(' },
  { kind: 'function', name: 'smooth', signature: 'smooth(x)', description: 'Smooth', insert: 'smooth(' },
]

function setup({ initial = '', disabled = false } = {}) {
  const submit = vi.fn()
  function Form() {
    const [value, setValue] = useState(initial)
    return (
      <SuggestionsProvider value={SUGGESTIONS}>
        <form onSubmit={(event) => (event.preventDefault(), submit(value))}>
          <ExpressionInput aria-label="Rule" value={value} onValueChange={setValue} />
          <Button type="submit" disabled={disabled}>Run</Button>
        </form>
      </SuggestionsProvider>
    )
  }
  render(<Form />)
  return { user: userEvent.setup(), field: screen.getByRole<HTMLTextAreaElement>('textbox', { name: 'Rule' }), submit }
}

afterEach(() => vi.unstubAllGlobals())

describe('ExpressionInput', () => {
  it('wraps a long rule in a field that is as high as the text', async () => {
    const { user, field } = setup({ initial: 'close > 1' })
    expect(field.tagName).toBe('TEXTAREA')
    await user.type(field, ' and close < 9')
    // The copy that gives the field its height always holds the text of the field.
    expect(field.previousElementSibling).toHaveAttribute('data-text', 'close > 1 and close < 9 ')
  })

  it('submits the form with Enter like a one-line field, and never takes a line break', async () => {
    const { user, field, submit } = setup({ initial: 'close > 1' })
    await user.type(field, '{Enter}')
    expect(submit).toHaveBeenCalledExactlyOnceWith('close > 1')
    expect(field).toHaveValue('close > 1')
  })

  it('does not submit past a disabled button', async () => {
    const { user, field, submit } = setup({ initial: 'close > 1', disabled: true })
    await user.type(field, '{Enter}')
    expect(submit).not.toHaveBeenCalled()
  })

  it('turns pasted line breaks into spaces and leaves the caret behind the pasted text', async () => {
    const { user, field } = setup({ initial: 'ab' })
    await user.click(field)
    field.setSelectionRange(1, 1)
    await user.paste('1\n+\n2')
    expect(field).toHaveValue('a1 + 2b')
    expect(field.selectionStart).toBe(6)
  })

  it('moves through the suggestions with the arrow keys, inserts with Enter and closes with Escape', async () => {
    const { user, field, submit } = setup()
    expect(field).not.toHaveAttribute('role') // a textarea may have no other role than its own
    await user.type(field, 'sm')
    expect(screen.getAllByRole('option')).toHaveLength(2)
    expect(field).toHaveAttribute('aria-controls', screen.getByRole('listbox').id)
    expect(field).toHaveAttribute('aria-activedescendant', screen.getAllByRole('option')[0]?.id)
    expect(screen.getByRole('status')).toHaveTextContent('2 suggestions')
    await user.keyboard('{ArrowDown}{Enter}')
    expect(field).toHaveValue('smooth(')
    expect(submit).not.toHaveBeenCalled()
    await user.type(field, 'sm')
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
    expect(field).toHaveValue('smooth(sm')
  })

  it('has the caret behind an inserted suggestion before the next key, however late the next frame is', async () => {
    vi.stubGlobal('requestAnimationFrame', () => 0)
    const { user, field } = setup({ initial: 's + 1' })
    await user.click(field)
    field.setSelectionRange(1, 1)
    await user.keyboard('m{ArrowDown}{Enter}x')
    expect(field).toHaveValue('smooth(x + 1')
  })
})
