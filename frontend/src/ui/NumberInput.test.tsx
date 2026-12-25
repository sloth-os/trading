import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, it } from 'vitest'

import { NumberInput, sanitizeDecimalText, type NumberInputProps } from './NumberInput'

describe('what a typed number means', () => {
  it.each([
    // A comma as the decimal separator.
    ['0,5', '0.5'],
    ['1,5', '1.5'],
    [',5', '.5'],
    ['12,3456', '12.3456'],
    ['1.000,50', '1000.50'],
    ['1.234.567,89', '1234567.89'],
    ['1 000,50', '1000.50'],
    // A comma that divides groups of digits.
    ['1,000', '1000'],
    ['100,000', '100000'],
    ['1,234.50', '1234.50'],
    ['1,234,567.89', '1234567.89'],
    ['12,34,567', '1234567'],
    // Three digits that cannot be a group.
    ['0,500', '0.500'],
    ['1234,567', '1234.567'],
    // Points alone.
    ['1.000', '1.000'],
    ['1.000.000', '1000000'],
    // A key that was pressed twice or by mistake.
    ['1..5', '1.5'],
    ['0,,5', '0.5'],
    ['1.5,', '1.5'],
    ['1,5.', '1.5'],
    ['abc', ''],
    ['', ''],
  ])('%s is %s', (text, value) => expect(sanitizeDecimalText(text)).toBe(value))

  it('cuts what a field does not take instead of joining it to the rest', () => {
    expect(sanitizeDecimalText('1,5', 0)).toBe('1')
    expect(sanitizeDecimalText('1.5', 0)).toBe('1')
    expect(sanitizeDecimalText('1,000', 0)).toBe('1000')
    expect(sanitizeDecimalText('1.23456', 4)).toBe('1.2345')
  })

  it('keeps a leading minus only where negative numbers are allowed', () => {
    expect(sanitizeDecimalText('-1,5', 8, true)).toBe('-1.5')
    expect(sanitizeDecimalText('\u22121.5', 8, true)).toBe('-1.5')
    expect(sanitizeDecimalText('-1,5')).toBe('1.5')
  })
})

describe('the number field', () => {
  function open(props: Partial<NumberInputProps> = {}, start = '') {
    const values: string[] = []
    function Form() {
      const [value, setValue] = useState(start)
      return (
        <>
          <NumberInput
            aria-label="Quantity"
            {...props}
            value={value}
            onValueChange={(next) => {
              values.push(next)
              setValue(next)
            }}
          />
          <button onClick={() => setValue('7')}>Seven</button>
        </>
      )
    }
    render(<Form />)
    return { field: screen.getByLabelText<HTMLInputElement>('Quantity'), last: () => values.at(-1), user: userEvent.setup() }
  }

  it.each([
    ['0,5', '0.5'],
    ['1,000', '1000'],
    ['1.000,50', '1000.50'],
  ])('leaves %s as it is typed and shows %s when it is left', async (text, value) => {
    const { field, last, user } = open({ maxDecimals: 2 })
    await user.type(field, text)
    expect(field).toHaveValue(text)
    await user.tab()
    expect(field).toHaveValue(value)
    expect(last()).toBe(value)
  })

  it('takes a pasted number the same way', async () => {
    const { field, last, user } = open()
    await user.click(field)
    await user.paste('1.234,5')
    expect(last()).toBe('1234.5')
    await user.tab()
    expect(field).toHaveValue('1234.5')
  })

  it('does not make 15 of 1.5 where only whole numbers are taken', async () => {
    const { field, last, user } = open({ maxDecimals: 0 })
    await user.type(field, '1.5')
    expect(last()).toBe('1')
    await user.tab()
    expect(field).toHaveValue('1')
  })

  it('does not take more decimals than it uses', async () => {
    const { field, last, user } = open({ maxDecimals: 2 })
    await user.type(field, '0.239')
    expect(field).toHaveValue('0.23')
    // Three digits can still be a group ("1.239,50"): the third one goes when the number is confirmed.
    await user.clear(field)
    await user.type(field, '1.239')
    expect(last()).toBe('1.23')
    await user.keyboard('{Enter}')
    expect(field).toHaveValue('1.23')
  })

  it('shows what is used when Enter is pressed', async () => {
    const { field, last, user } = open()
    await user.type(field, '1,000{Enter}')
    expect(field).toHaveValue('1000')
    expect(last()).toBe('1000')
  })

  it('takes a negative number with a comma where it is allowed', async () => {
    const { field, last, user } = open({ allowNegative: true })
    await user.type(field, '-1,5')
    expect(field).toHaveValue('-1,5')
    await user.tab()
    expect(last()).toBe('-1.5')
  })

  it('shows a value that comes from elsewhere', async () => {
    const { field, user } = open({ step: '1' })
    await user.type(field, '1,5')
    fireEvent.click(screen.getByRole('button', { name: 'Seven' }))
    expect(field).toHaveValue('7')
    await user.keyboard('{ArrowUp}')
    expect(field).toHaveValue('8')
  })
})
