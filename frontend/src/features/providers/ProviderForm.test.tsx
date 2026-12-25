import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { renderWithProviders } from '@/test/render'

import { mockApi } from '../trade/testing'
import type { ConnectionResult, Preset, Provider } from './api'
import { applyPreset, effectiveRequestUrl, emptyProviderForm, failureTitle, formFromProvider, isOfficialAnthropic, normalizeBaseUrl, toCreateBody, toPatchBody, validateProviderForm } from './form'
import { ProviderForm } from './ProviderForm'

afterEach(() => vi.unstubAllGlobals())

const PRESETS: Preset[] = [
  { id: 'openai', name: 'OpenAI', protocol: 'openai', base_url: 'https://api.openai.com/v1', needs_allowlist: false, template: false, key_hint: 'sk-…' },
  { id: 'anthropic', name: 'Anthropic', protocol: 'anthropic', base_url: 'https://api.anthropic.com', needs_allowlist: false, template: false, key_hint: 'sk-ant-…' },
  { id: 'deepseek', name: 'DeepSeek', protocol: 'openai', base_url: 'https://api.deepseek.com', needs_allowlist: false, template: false, key_hint: '' },
  { id: 'deepseek', name: 'DeepSeek', protocol: 'anthropic', base_url: 'https://api.deepseek.com/anthropic', needs_allowlist: false, template: false, key_hint: '' },
]

function makeProvider(overrides: Partial<Provider> = {}): Provider {
  return {
    id: 4,
    name: 'My Claude',
    protocol: 'anthropic',
    base_url: 'https://api.anthropic.com',
    request_url: 'https://api.anthropic.com/v1/messages',
    default_model: 'claude-fable-5-2',
    training_until: null,
    models: [],
    params: {},
    capabilities: {},
    effective_capabilities: { server_fallbacks: true },
    enabled: true,
    is_default: true,
    shared: false,
    system: false,
    demo: false,
    editable: true,
    has_key: true,
    api_key_hint: '…5678',
    last_test_at: null,
    last_test_ok: null,
    last_error: '',
    created_at: '2026-12-01T10:00:00Z',
    updated_at: '2026-12-01T10:00:00Z',
    ...overrides,
  }
}

function connection(overrides: Partial<ConnectionResult>): ConnectionResult {
  return { ok: false, latency_ms: 120, model: '', error_kind: null, status: null, message: '', hint: '', note: '', suggested_base_url: null, degraded: [], base_url: 'https://api.openai.com/v1', request_url: 'https://api.openai.com/v1/chat/completions', models: [], ...overrides }
}

describe('provider form rules', () => {
  it('shows where requests really go for each protocol', () => {
    expect(effectiveRequestUrl('openai', 'https://api.openai.com/v1', PRESETS)).toBe('https://api.openai.com/v1/chat/completions')
    expect(effectiveRequestUrl('openai', 'https://api.openai.com/v1/chat/completions/', PRESETS)).toBe('https://api.openai.com/v1/chat/completions')
    expect(effectiveRequestUrl('openai', 'https://llm.example.com', PRESETS)).toBe('https://llm.example.com/v1/chat/completions')
    expect(effectiveRequestUrl('openai', 'https://ark.example.com/api/v3', PRESETS)).toBe('https://ark.example.com/api/v3/chat/completions')
    expect(effectiveRequestUrl('anthropic', 'https://api.anthropic.com/v1/messages', PRESETS)).toBe('https://api.anthropic.com/v1/messages')
    expect(effectiveRequestUrl('anthropic', 'https://gateway.example.com/claude/v1', PRESETS)).toBe('https://gateway.example.com/claude/v1/messages')
    // A preset URL stays as written (DeepSeek documents a bare host).
    expect(normalizeBaseUrl('openai', 'https://api.deepseek.com', PRESETS)).toBe('https://api.deepseek.com')
    expect(effectiveRequestUrl('openai', 'not a url', PRESETS)).toBeNull()
    expect(effectiveRequestUrl('openai', 'https://user:pw@example.com/v1', PRESETS)).toBeNull()
  })

  it('fills protocol, URL and name from a preset and keeps a name the user typed', () => {
    const fromPreset = applyPreset(emptyProviderForm(), 'anthropic:anthropic', PRESETS)
    expect(fromPreset).toMatchObject({ protocol: 'anthropic', baseUrl: 'https://api.anthropic.com', name: 'Anthropic' })
    const switched = applyPreset(fromPreset, 'deepseek:openai', PRESETS)
    expect(switched).toMatchObject({ protocol: 'openai', baseUrl: 'https://api.deepseek.com', name: 'DeepSeek' })
    expect(applyPreset({ ...emptyProviderForm(), name: 'Work key' }, 'openai:openai', PRESETS).name).toBe('Work key')
  })

  it('keeps a typed key for the same host only', () => {
    // Typed before anything was chosen, it is meant for what is chosen now.
    const chosen = applyPreset({ ...emptyProviderForm(), apiKey: 'sk-1' }, 'deepseek:openai', PRESETS)
    expect(chosen.apiKey).toBe('sk-1')
    expect(applyPreset(chosen, 'deepseek:anthropic', PRESETS).apiKey).toBe('sk-1')
    expect(applyPreset(chosen, 'openai:openai', PRESETS).apiKey).toBe('')
  })

  it('validates name, URL and request defaults', () => {
    expect(validateProviderForm(emptyProviderForm())).toEqual({ name: 'Give the provider a name.', baseUrl: 'Enter the base URL of the endpoint.' })
    const state = { ...emptyProviderForm(), name: 'A', baseUrl: 'https://api.example.com/v1?key=1', maxOutputTokens: '5', temperature: '3' }
    expect(Object.keys(validateProviderForm(state)).sort()).toEqual(['baseUrl', 'maxOutputTokens', 'temperature'])
  })

  it('never sends a key the user did not type, and sends the fallback switch only as an override', () => {
    const provider = makeProvider()
    const state = formFromProvider(provider, PRESETS)
    expect(state.apiKey).toBe('')
    expect(toPatchBody(state, provider)).not.toHaveProperty('api_key')
    expect(toPatchBody({ ...state, apiKey: ' sk-ant-new ' }, provider).api_key).toBe('sk-ant-new')
    expect(toPatchBody({ ...state, clearKey: true }, provider).api_key).toBe('')
    expect(isOfficialAnthropic('anthropic', 'https://api.anthropic.com/v1')).toBe(true)
    expect(isOfficialAnthropic('anthropic', 'https://proxy.example.com')).toBe(false)
    expect(toPatchBody(state, provider).capabilities).toEqual({})
    expect(toPatchBody({ ...state, serverFallbacks: false }, provider).capabilities).toEqual({ server_fallbacks: false })
    // A third-party host never gets the flag, whatever the switch says.
    expect(toCreateBody({ ...state, baseUrl: 'https://proxy.example.com', serverFallbacks: false }).capabilities).toEqual({})
    expect(toCreateBody(state, true).shared).toBe(false)
  })

  it('titles each failure class', () => {
    expect(failureTitle({ error_kind: 'auth', status: 401 })).toBe('The key was rejected')
    expect(failureTitle({ error_kind: 'egress_blocked', status: null })).toMatch(/egress policy/)
    expect(failureTitle({ error_kind: 'something_new', status: 418 })).toBe('The connection test failed (HTTP 418)')
  })
})

describe('ProviderForm', () => {
  it('applies a preset, shows the effective request URL and reports a failed test with the server hint', async () => {
    const user = userEvent.setup()
    const reveal = vi.spyOn(Element.prototype, 'scrollIntoView')
    const calls = mockApi((call) => {
      if (call.path === '/llm/providers/probe') {
        return { body: connection({ error_kind: 'auth', status: 401, message: 'The API key was rejected by api.openai.com.', hint: 'Check the API key: the endpoint rejected it. It must belong to this provider and be active.' }) }
      }
      return undefined
    })
    renderWithProviders(<ProviderForm presets={PRESETS} provider={null} onSaved={vi.fn()} onCancel={vi.fn()} />)

    expect(screen.getByText('Prompts are sent to this endpoint')).toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('Preset'), 'openai:openai')
    expect(screen.getByLabelText(/^Base URL/)).toHaveValue('https://api.openai.com/v1')
    expect(screen.getByText('https://api.openai.com/v1/chat/completions')).toBeInTheDocument()
    expect(screen.getByLabelText(/^Name/)).toHaveValue('OpenAI')

    const key = screen.getByLabelText('API key')
    expect(key).toHaveAttribute('type', 'password')
    expect(key).toHaveAttribute('autocomplete', 'off')
    await user.type(key, 'sk-wrong')
    await user.click(screen.getByRole('button', { name: 'Test connection' }))

    expect(await screen.findByText('The key was rejected')).toBeInTheDocument()
    // The report stands below the fields, outside of the part of the dialog that is in view on most screens.
    expect(reveal.mock.contexts).toContain(screen.getByRole('alert').parentElement)
    expect(screen.getByText(/It must belong to this provider and be active/)).toBeInTheDocument()
    expect(calls.find((call) => call.path === '/llm/providers/probe')?.body).toMatchObject({ protocol: 'openai', base_url: 'https://api.openai.com/v1', api_key: 'sk-wrong' })
  })

  it('leads to the list when nobody knows whether the provider was added', async () => {
    const user = userEvent.setup()
    mockApi((call) => (call.path === '/llm/providers' ? Promise.reject(new TypeError('Failed to fetch')) : undefined))
    renderWithProviders(<ProviderForm presets={PRESETS} provider={null} onSaved={vi.fn()} onCancel={vi.fn()} />)
    await user.selectOptions(screen.getByLabelText('Preset'), 'openai:openai')
    await user.click(screen.getByRole('button', { name: 'Save provider' }))
    expect(await screen.findByText('No answer from the server. The provider may have been saved. Look at the list of providers before you add it again.')).toBeVisible()
  })

  it('forgets the stored training date when another model is entered, and keeps one typed for it', async () => {
    const user = userEvent.setup()
    renderWithProviders(<ProviderForm presets={PRESETS} provider={makeProvider({ training_until: '2025-06' })} onSaved={vi.fn()} onCancel={vi.fn()} />)
    const [model, until] = [screen.getByRole('combobox', { name: /model/i }), screen.getByLabelText(/^Training data until/)]
    expect(until).toHaveValue('2025-06')
    await user.type(model, '-next')
    expect(until).toHaveValue('')
    await user.type(until, '2026-01')
    await user.type(model, '-b')
    expect(until).toHaveValue('2026-01')
  })

  it('offers the suggested URL of a failed test', async () => {
    const user = userEvent.setup()
    mockApi((call) => (call.path === '/llm/providers/probe' ? { body: connection({ error_kind: 'not_found', status: 404, hint: 'Check the base URL and the model id.', suggested_base_url: 'https://llm.example.com/api/v1' }) } : undefined))
    renderWithProviders(<ProviderForm presets={PRESETS} provider={null} onSaved={vi.fn()} onCancel={vi.fn()} />)
    await user.type(screen.getByLabelText(/^Base URL/), 'https://llm.example.com')
    await user.click(screen.getByRole('button', { name: 'Test connection' }))
    expect(await screen.findByText('Wrong URL or model')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Use this URL' }))
    expect(screen.getByLabelText(/^Base URL/)).toHaveValue('https://llm.example.com/api/v1')
    // The button is gone with the report; the keyboard stays with what it changed.
    expect(screen.getByLabelText(/^Base URL/)).toHaveFocus()
  })

  it('keeps the stored key write-only when editing and saves without it', async () => {
    const user = userEvent.setup()
    const provider = makeProvider()
    const onSaved = vi.fn()
    const calls = mockApi((call) => (call.method === 'PATCH' && call.path === '/llm/providers/4' ? { body: { ...provider, name: 'Claude (work)' } } : undefined))
    renderWithProviders(<ProviderForm presets={PRESETS} provider={provider} onSaved={onSaved} onCancel={vi.fn()} />)

    const key = screen.getByLabelText('API key')
    expect(key).toHaveValue('')
    expect(key).toHaveAttribute('placeholder', expect.stringContaining('…5678'))
    expect(screen.getByText(/It cannot be read back/)).toBeInTheDocument()
    // The official Anthropic endpoint offers the refusal-fallback switch, on by default.
    expect(screen.getByRole('switch', { name: /Server-side refusal fallbacks/ })).toBeChecked()

    const name = screen.getByLabelText(/^Name/)
    await user.clear(name)
    await user.type(name, 'Claude (work)')
    await user.click(screen.getByRole('button', { name: 'Save changes' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalled())
    const patch = calls.find((call) => call.method === 'PATCH')
    expect(patch?.body).toMatchObject({ name: 'Claude (work)', base_url: 'https://api.anthropic.com' })
    expect(patch?.body).not.toHaveProperty('api_key')
  })

  it('keeps a pasted key when Escape is pressed', async () => {
    const [onCancel, user] = [vi.fn(), userEvent.setup()]
    renderWithProviders(<ProviderForm presets={PRESETS} provider={null} onSaved={vi.fn()} onCancel={onCancel} />)
    await user.type(screen.getByLabelText(/^API key/), 'sk-test')
    await user.keyboard('{Escape}')
    expect(onCancel).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(onCancel).toHaveBeenCalledTimes(1)
  })

  it('stops on validation errors before calling the server', async () => {
    const user = userEvent.setup()
    const calls = mockApi(() => undefined)
    renderWithProviders(<ProviderForm presets={PRESETS} provider={null} onSaved={vi.fn()} onCancel={vi.fn()} />)
    await user.click(screen.getByRole('button', { name: 'Save provider' }))
    expect(await screen.findByText('Give the provider a name.')).toBeInTheDocument()
    expect(calls).toHaveLength(0)
    // The button stands below the part of the dialog that scrolls: the first field that is wrong comes into view.
    expect(screen.getByLabelText(/^Name/)).toHaveFocus()
  })

  it('opens the request defaults when one of them is wrong', async () => {
    renderWithProviders(<ProviderForm presets={PRESETS} provider={makeProvider({ params: { temperature: 7 } })} onSaved={vi.fn()} onCancel={vi.fn()} />)
    const defaults = screen.getByText('Request defaults (optional)').closest('details') as HTMLDetailsElement
    expect(defaults.open).toBe(false)
    await userEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    expect(await screen.findByText('Use a number between 0 and 2.')).toBeInTheDocument()
    expect(defaults.open).toBe(true)
    expect(screen.getByLabelText('Temperature')).toHaveFocus()
  })

  it('shows what an endpoint answered beside the settings it was asked with, and beside no others', async () => {
    const user = userEvent.setup()
    let answer = () => {}
    let wait: Promise<void> | null = null
    const calls = mockApi(async (call) => {
      if (call.path !== '/llm/providers/probe') return undefined
      const { model } = call.body as { model: string }
      if (wait) await wait
      return { body: connection({ ok: true, model, models: ['large', 'small'] }) }
    })
    renderWithProviders(<ProviderForm presets={PRESETS} provider={null} onSaved={vi.fn()} onCancel={vi.fn()} />)
    const [model, key, test] = [screen.getByRole('combobox', { name: /^Model/ }), screen.getByLabelText('API key'), () => user.click(screen.getByRole('button', { name: 'Test connection' }))]
    await user.type(screen.getByLabelText(/^Base URL/), 'https://llm.example.com/v1')
    await user.type(key, 'sk-first-host')
    await user.type(model, 'large')
    await test()
    expect(await screen.findByText(/^Connected to large/)).toBeInTheDocument()
    expect(document.querySelectorAll('datalist option')).toHaveLength(2)

    // Another model of the same endpoint: the test says nothing about it.
    await user.type(model, '-that-does-not-exist')
    expect(screen.queryByText(/^Connected to/)).not.toBeInTheDocument()
    expect(document.querySelectorAll('datalist option')).toHaveLength(2)

    // The answer comes when the model is another one again.
    wait = new Promise((resolve) => (answer = resolve))
    await test()
    await user.clear(model)
    await user.type(model, 'small')
    answer()
    await waitFor(() => expect(screen.getByRole('button', { name: 'Test connection' })).toBeEnabled())
    expect(screen.queryByText(/^Connected to/)).not.toBeInTheDocument()

    // Another endpoint: neither its models nor the key that was typed for the first host.
    await user.selectOptions(screen.getByLabelText('Preset'), 'anthropic:anthropic')
    expect(document.querySelectorAll('datalist option')).toHaveLength(0)
    expect(key).toHaveValue('')
    await test()
    expect(calls.at(-1)?.body).toMatchObject({ base_url: 'https://api.anthropic.com', api_key: '' })
  })

  it('says that the stored key goes when the provider moves to another host', async () => {
    const user = userEvent.setup()
    renderWithProviders(<ProviderForm presets={PRESETS} provider={makeProvider()} onSaved={vi.fn()} onCancel={vi.fn()} />)
    const [url, key] = [screen.getByLabelText(/^Base URL/), screen.getByLabelText('API key')]
    await user.click(screen.getByRole('checkbox', { name: 'Remove the stored key' }))
    expect(key).toBeDisabled()
    await user.clear(url)
    await user.type(url, 'https://proxy.example.com')
    expect(key).toHaveAccessibleDescription('The stored key belongs to the previous host and is deleted when you save: enter the key for this one.')
    expect(key).not.toHaveAttribute('placeholder', expect.stringContaining('leave empty to keep it'))
    expect(key).toBeEnabled()
    expect(screen.queryByRole('checkbox', { name: 'Remove the stored key' })).not.toBeInTheDocument()
    // The same host under another path keeps it.
    await user.clear(url)
    await user.type(url, 'https://api.anthropic.com:443/v1')
    expect(key).toHaveAccessibleDescription(/A key is stored/)
  })
})
