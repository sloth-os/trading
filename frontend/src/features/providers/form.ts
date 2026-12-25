/**
 * The provider form's logic, kept out of the component: presets, the request URL a base URL leads to,
 * validation, and the request bodies. The API key is write-only: it is never read back from the server and
 * it is sent only when the user typed one.
 */
import type { ConnectionResult, Preset, ProbeRequest, Protocol, Provider, ProviderChanges, ProviderCreate } from './api'

export interface ProviderFormState {
  /** Preset id + protocol (`presetKey`), or `custom`. */
  preset: string
  name: string
  protocol: Protocol
  baseUrl: string
  /** Only what the user typed in this session; never the stored key. */
  apiKey: string
  /** Remove the stored key (edit only). */
  clearKey: boolean
  model: string
  /** Month (`YYYY-MM`) up to which the model was trained; empty when nobody entered it. */
  trainingUntil: string
  isDefault: boolean
  enabled: boolean
  /** System providers only: every user may use it. */
  shared: boolean
  /** Server-side refusal fallbacks (official Anthropic endpoint only). */
  serverFallbacks: boolean
  maxOutputTokens: string
  effort: '' | 'low' | 'medium' | 'high'
  temperature: string
}

export const CUSTOM_PRESET = 'custom'

export const PROTOCOL_LABELS: Record<Protocol, string> = {
  openai: 'OpenAI-compatible (chat completions)',
  anthropic: 'Anthropic-compatible (messages)',
}

export function presetKey(preset: Pick<Preset, 'id' | 'protocol'>): string {
  return `${preset.id}:${preset.protocol}`
}

export function presetLabel(preset: Preset, all: readonly Preset[]): string {
  const twice = all.filter((other) => other.id === preset.id).length > 1
  return twice ? `${preset.name} (${preset.protocol === 'anthropic' ? 'Anthropic protocol' : 'OpenAI protocol'})` : preset.name
}

export function emptyProviderForm(): ProviderFormState {
  return { preset: CUSTOM_PRESET, name: '', protocol: 'openai', baseUrl: '', apiKey: '', clearKey: false, model: '', trainingUntil: '', isDefault: false, enabled: true, shared: true, serverFallbacks: true, maxOutputTokens: '', effort: '', temperature: '' }
}

/**
 * Choosing a preset fills protocol, base URL and (when still empty or a preset's name) the name. A key that was typed
 * for another host is dropped: the next connection test would send it to this one.
 */
export function applyPreset(state: ProviderFormState, key: string, presets: readonly Preset[]): ProviderFormState {
  const preset = presets.find((candidate) => presetKey(candidate) === key)
  if (!preset) return { ...state, preset: CUSTOM_PRESET }
  const nameIsPreset = state.name === '' || presets.some((candidate) => candidate.name === state.name)
  const apiKey = leavesHost(state.baseUrl, preset.base_url) ? '' : state.apiKey
  return { ...state, preset: key, protocol: preset.protocol === 'anthropic' ? 'anthropic' : 'openai', baseUrl: preset.base_url, name: nameIsPreset ? preset.name : state.name, apiKey }
}

function flag(provider: Provider, name: string): unknown {
  return (provider.effective_capabilities as Record<string, unknown>)[name]
}

export function formFromProvider(provider: Provider, presets: readonly Preset[] = []): ProviderFormState {
  const params = provider.params as Record<string, unknown>
  const match = presets.find((preset) => preset.protocol === provider.protocol && preset.base_url === provider.base_url)
  const effort = params.effort
  return {
    preset: match ? presetKey(match) : CUSTOM_PRESET,
    name: provider.name,
    protocol: provider.protocol === 'anthropic' ? 'anthropic' : 'openai',
    baseUrl: provider.base_url,
    apiKey: '',
    clearKey: false,
    model: provider.default_model,
    trainingUntil: provider.training_until ?? '',
    isDefault: provider.is_default,
    enabled: provider.enabled,
    shared: provider.shared,
    serverFallbacks: flag(provider, 'server_fallbacks') !== false,
    maxOutputTokens: typeof params.max_output_tokens === 'number' ? String(params.max_output_tokens) : '',
    effort: effort === 'low' || effort === 'medium' || effort === 'high' ? effort : '',
    temperature: typeof params.temperature === 'number' ? String(params.temperature) : '',
  }
}

interface ParsedUrl {
  origin: string
  path: string
}

function parseBaseUrl(text: string): ParsedUrl | null {
  const trimmed = text.trim()
  if (!trimmed || /\s/.test(trimmed)) return null
  let url: URL
  try {
    url = new URL(trimmed)
  } catch {
    return null
  }
  if (url.protocol !== 'https:' && url.protocol !== 'http:') return null
  if (!url.hostname || url.username || url.password || url.search || url.hash) return null
  return { origin: `${url.protocol}//${url.host.toLowerCase()}`, path: url.pathname.replace(/\/+$/, '') }
}

/** Host and port, to which the server binds a stored key; null while the URL is incomplete. */
function keyHost(text: string): string | null {
  const parsed = parseBaseUrl(text)
  if (!parsed) return null
  const url = new URL(parsed.origin)
  return `${url.hostname}:${url.port || (url.protocol === 'https:' ? '443' : '80')}`
}

/** Whether a key for the first URL is none for the second one; an incomplete first URL has no host to leave. */
export function leavesHost(from: string, to: string): boolean {
  const host = keyHost(from)
  return host !== null && host !== keyHost(to)
}

function stripSuffix(path: string, suffix: string): [string, boolean] {
  return path.toLowerCase().endsWith(suffix) ? [path.slice(0, -suffix.length), true] : [path, false]
}

/**
 * The base URL as the server will store it (the same rules as the server's normalization): a pasted
 * `/chat/completions` or `/v1/messages` is removed, vendor prefixes are kept, and a preset URL stays as
 * written. Null when the text is not a usable URL yet.
 */
export function normalizeBaseUrl(protocol: Protocol, text: string, presets: readonly Preset[] = []): string | null {
  const parsed = parseBaseUrl(text)
  if (!parsed) return null
  const asWritten = parsed.origin + parsed.path
  if (presets.some((preset) => !preset.template && preset.protocol === protocol && preset.base_url === asWritten)) return asWritten
  let path = parsed.path
  if (protocol === 'openai') {
    path = stripSuffix(path, '/chat/completions')[0].replace(/\/+$/, '') || '/v1'
  } else {
    const [withoutMessages, stripped] = stripSuffix(path, '/v1/messages')
    path = (stripped ? withoutMessages : stripSuffix(path, '/v1')[0]).replace(/\/+$/, '')
  }
  return parsed.origin + path
}

/** Where requests for this protocol and base URL actually go; null while the URL is incomplete. */
export function effectiveRequestUrl(protocol: Protocol, baseUrl: string, presets: readonly Preset[] = []): string | null {
  const base = normalizeBaseUrl(protocol, baseUrl, presets)
  if (base === null) return null
  return protocol === 'openai' ? `${base}/chat/completions` : `${base}/v1/messages`
}

/** Only `https://api.anthropic.com` gets the server-side refusal fallbacks. */
export function isOfficialAnthropic(protocol: Protocol, baseUrl: string): boolean {
  const parsed = parseBaseUrl(baseUrl)
  return protocol === 'anthropic' && parsed !== null && parsed.origin === 'https://api.anthropic.com'
}

export type ProviderFormErrors = Partial<Record<'name' | 'baseUrl' | 'model' | 'trainingUntil' | 'maxOutputTokens' | 'temperature', string>>

export function validateProviderForm(state: ProviderFormState): ProviderFormErrors {
  const errors: ProviderFormErrors = {}
  const name = state.name.trim()
  if (!name) errors.name = 'Give the provider a name.'
  else if (name.length > 64) errors.name = 'The name must have at most 64 characters.'
  if (!state.baseUrl.trim()) errors.baseUrl = 'Enter the base URL of the endpoint.'
  else if (parseBaseUrl(state.baseUrl) === null) errors.baseUrl = 'Enter a complete URL that starts with https:// and has no query string, user name or password.'
  if (/\s/.test(state.model.trim())) errors.model = 'A model id has no spaces.'
  if (state.trainingUntil.trim() && !/^(19|20)\d\d-(0[1-9]|1[0-2])$/.test(state.trainingUntil.trim())) errors.trainingUntil = 'Use a month such as 2025-06, or leave it empty.'
  if (state.maxOutputTokens.trim()) {
    const value = Number(state.maxOutputTokens)
    if (!Number.isInteger(value) || value < 16 || value > 200000) errors.maxOutputTokens = 'Use a whole number between 16 and 200000.'
  }
  if (state.temperature.trim()) {
    const value = Number(state.temperature)
    if (!Number.isFinite(value) || value < 0 || value > 2) errors.temperature = 'Use a number between 0 and 2.'
  }
  return errors
}

function paramsOf(state: ProviderFormState): Record<string, unknown> {
  const params: Record<string, unknown> = {}
  if (state.maxOutputTokens.trim()) params.max_output_tokens = Number(state.maxOutputTokens)
  if (state.effort) params.effort = state.effort
  if (state.temperature.trim()) params.temperature = Number(state.temperature)
  return params
}

function capabilitiesOf(state: ProviderFormState, existing: Record<string, unknown> = {}): Record<string, unknown> {
  const flags: Record<string, unknown> = { ...existing }
  delete flags.server_fallbacks
  // The switch is an override only when the user turns the default (on) off.
  if (isOfficialAnthropic(state.protocol, state.baseUrl) && !state.serverFallbacks) flags.server_fallbacks = false
  return flags
}

export function toCreateBody(state: ProviderFormState, system = false): ProviderCreate {
  const body: ProviderCreate = {
    name: state.name.trim(),
    protocol: state.protocol,
    base_url: state.baseUrl.trim(),
    default_model: state.model.trim(),
    training_until: state.trainingUntil.trim(),
    enabled: state.enabled,
    is_default: state.isDefault,
    params: paramsOf(state),
    capabilities: capabilitiesOf(state),
    // An empty key means "no key" (local endpoints); the field is never prefilled.
    api_key: state.apiKey.trim(),
  }
  if (system) body.shared = state.shared
  return body
}

/**
 * Changes for an existing provider. `api_key` is present only when the user typed a new key (or asked to
 * remove the stored one, sent as an empty string): leaving the field empty keeps the stored key.
 */
export function toPatchBody(state: ProviderFormState, provider: Provider, system = false): ProviderChanges {
  const changes: ProviderChanges = {
    name: state.name.trim(),
    base_url: state.baseUrl.trim(),
    default_model: state.model.trim(),
    training_until: state.trainingUntil.trim(),
    enabled: state.enabled,
    is_default: state.isDefault,
    params: paramsOf(state),
    capabilities: capabilitiesOf(state, provider.capabilities as Record<string, unknown>),
  }
  if (state.apiKey.trim()) changes.api_key = state.apiKey.trim()
  else if (state.clearKey) changes.api_key = ''
  if (system) changes.shared = state.shared
  return changes
}

export function toProbeBody(state: ProviderFormState, providerId: number | null): ProbeRequest {
  const body: ProbeRequest = { protocol: state.protocol, base_url: state.baseUrl.trim(), model: state.model.trim(), list_models: true, api_key: state.apiKey.trim() }
  // Without a typed key the server tests with the stored key of this provider.
  if (providerId !== null) body.provider_id = providerId
  return body
}

const FAILURE_TITLES: Record<string, string> = {
  auth: 'The key was rejected',
  not_found: 'Wrong URL or model',
  invalid_request: 'The endpoint rejected the request',
  rate_limit: 'The endpoint is rate limiting',
  quota: 'The provider account has no credit left',
  connection: 'The endpoint is unreachable',
  timeout: 'The endpoint did not answer in time',
  egress_blocked: 'Blocked by the server’s egress policy',
  protocol: 'The answer is not a model response',
  context_length: 'The model rejected the test prompt',
  config: 'The settings are incomplete',
  server: 'The endpoint failed',
  overloaded: 'The endpoint is overloaded',
}

/** A short title for a failed connection test; the server's own hint is shown below it. */
export function failureTitle(result: Pick<ConnectionResult, 'error_kind' | 'status'>): string {
  const known = result.error_kind ? FAILURE_TITLES[result.error_kind] : undefined
  if (known) return known
  return result.status ? `The connection test failed (HTTP ${result.status})` : 'The connection test failed'
}
