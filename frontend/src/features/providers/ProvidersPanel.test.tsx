import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { renderWithProviders } from '@/test/render'

import { mockApi } from '../trade/testing'
import { ProvidersPanel } from './ProvidersPanel'

afterEach(() => vi.unstubAllGlobals())

const provider = { id: 4, name: 'Work endpoint', protocol: 'openai', request_url: 'https://llm.example.com/v1/chat/completions', default_model: 'large', enabled: true, is_default: false, shared: false, system: false, demo: false, editable: true, has_key: true, api_key_hint: '…5678', last_test_at: null, last_test_ok: null }

async function choose(item: string, enabled = true, tools = true) {
  const report = { flags: { tools }, probes: [{ name: 'tools', passed: tools, detail: '' }], requests: 5 }
  const calls = mockApi((call) => (call.path === '/llm/providers' ? { body: [{ ...provider, enabled }] } : call.path === '/llm/providers/4' ? { body: { ...provider, enabled, is_default: true } } : call.path === '/llm/providers/4/capabilities' ? { body: report } : call.path === '/llm/presets' ? { body: [] } : undefined))
  renderWithProviders(<ProvidersPanel />)
  await userEvent.click(await screen.findByRole('button', { name: 'Actions: Work endpoint' }))
  await userEvent.click(await screen.findByRole('menuitem', { name: item }))
  return calls
}

it.each([true, false])('says who answers after a provider was made the default (enabled: %s)', async (enabled) => {
  const calls = await choose('Make default', enabled)
  expect(await screen.findByText('Work endpoint is now the default')).toBeInTheDocument()
  expect(screen.queryByText('It is disabled: another provider answers until you enable it.') !== null).toBe(!enabled)
  expect(calls.find((call) => call.method === 'PATCH')?.body).toEqual({ is_default: true })
})

it.each([true, false])('says what does not work with a model that calls no tools (this one does: %s)', async (tools) => {
  await choose('Check capabilities', true, tools)
  expect(await screen.findByText('5 test requests were sent.')).toBeInTheDocument()
  expect(screen.queryByText(/They will not work with large; another model of this provider may do\./) !== null).toBe(!tools)
})

it('says who answers in its place before a provider is deleted', async () => {
  const calls = await choose('Delete', true)
  expect(await screen.findByText(/then answered by your default provider, or without one by a shared provider or the built-in demo\./)).toBeInTheDocument()
  expect(calls.some((call) => call.method === 'DELETE')).toBe(false)
})
