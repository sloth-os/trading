import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'

import { readSetting, settingKey, useLocalSetting } from './useLocalSetting'

afterEach(() => {
  window.localStorage.clear()
  window.sessionStorage.clear()
})

function Choice({ perTab }: { perTab: boolean }) {
  const [value, setValue] = useLocalSetting<number | null>('choice', null, { userId: 7, perTab })
  return (
    <>
      <output>{String(value)}</output>
      <button onClick={() => setValue(3)}>Three</button>
      <button onClick={() => setValue(null)}>None</button>
    </>
  )
}

const stored = settingKey('choice', 7)
const elsewhere = (raw: string) => {
  window.localStorage.setItem(stored, raw)
  act(() => void window.dispatchEvent(new StorageEvent('storage', { key: stored })))
}
const shown = () => screen.getByRole('status').textContent
const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }))

it('follows what another tab stores', () => {
  render(<Choice perTab={false} />)
  press('Three')
  expect(shown()).toBe('3')
  elsewhere('5')
  expect(shown()).toBe('5')
  press('None')
  expect(shown()).toBe('null')
  expect(readSetting(stored)).toBeNull()
})

it('keeps "nothing" where the tab began with it', () => {
  render(<Choice perTab />)
  expect(shown()).toBe('null')
  elsewhere('5')
  expect(shown()).toBe('null')
})

it('keeps the value of its own tab, "nothing" included, and hands it on when the tab is used again', () => {
  elsewhere('5')
  render(<Choice perTab />)
  expect(shown()).toBe('5')
  for (const [name, value] of [['Three', '3'], ['None', 'null']] as const) {
    press(name)
    expect(shown()).toBe(value)
    elsewhere('5')
    expect(shown()).toBe(value)
    act(() => void window.dispatchEvent(new Event('focus')))
    expect(shown()).toBe(value)
    expect(String(readSetting(stored))).toBe(value)
  }
})
