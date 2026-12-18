/** The runtime settings form: text fields in, a validated change set out (only what differs is sent). */
import { isDecimalString } from '@/lib/format'

import type { RuntimeSettings, RuntimeSettingsChanges } from './api'

export interface LimitField {
  key: Exclude<keyof RuntimeSettings, 'registration_mode' | 'demo_llm_enabled' | 'overridden' | 'default_starting_cash'>
  label: string
  hint: string
  min: number
  max: number
}

export const LIMIT_FIELDS: readonly LimitField[] = [
  { key: 'max_accounts_per_user', label: 'Simulated accounts per user', hint: '1 to 1,000.', min: 1, max: 1000 },
  { key: 'max_worlds_per_user', label: 'Replay worlds per user', hint: '0 turns historical replay off for regular users.', min: 0, max: 1000 },
  { key: 'max_strategies_per_user', label: 'Strategies per user', hint: '1 to 100,000.', min: 1, max: 100_000 },
  { key: 'max_deployments_per_user', label: 'Running bots per user', hint: '0 turns strategy bots off.', min: 0, max: 1000 },
  { key: 'max_agents_per_user', label: 'Trading agents per user', hint: '0 turns trading agents off.', min: 0, max: 1000 },
  { key: 'max_concurrent_jobs_per_user', label: 'Jobs at the same time per user', hint: 'Backtests, optimisations and analyses; 1 to 64.', min: 1, max: 64 },
  { key: 'max_open_orders_per_account', label: 'Open orders per account', hint: '1 to 10,000.', min: 1, max: 10_000 },
  { key: 'llm_default_daily_token_limit', label: 'Daily token allowance on shared providers', hint: 'Per user, per day; 0 blocks shared providers unless a user has an allowance of their own. Users’ own providers are never metered.', min: 0, max: 1_000_000_000 },
  { key: 'llm_max_concurrency_per_user', label: 'Model requests at the same time per user', hint: '1 to 32.', min: 1, max: 32 },
]

export interface SettingsFormValues {
  registration_mode: RuntimeSettings['registration_mode']
  demo_llm_enabled: boolean
  default_starting_cash: string
  limits: Record<LimitField['key'], string>
}

export function toFormValues(settings: RuntimeSettings): SettingsFormValues {
  const limits = {} as Record<LimitField['key'], string>
  for (const field of LIMIT_FIELDS) limits[field.key] = String(settings[field.key])
  return { registration_mode: settings.registration_mode, demo_llm_enabled: settings.demo_llm_enabled, default_starting_cash: settings.default_starting_cash, limits }
}

export function validateSettings(values: SettingsFormValues): Record<string, string> {
  const errors: Record<string, string> = {}
  const cash = values.default_starting_cash.trim()
  if (!isDecimalString(cash) || cash.startsWith('-') || /^0*(\.0*)?$/.test(cash)) errors.default_starting_cash = 'Enter an amount above zero, for example 100000.00.'
  for (const field of LIMIT_FIELDS) {
    const text = values.limits[field.key].trim()
    const value = Number(text)
    if (!/^\d+$/.test(text) || value < field.min || value > field.max) errors[field.key] = `Enter a whole number from ${field.min.toLocaleString('en-US')} to ${field.max.toLocaleString('en-US')}.`
  }
  return errors
}

/** Only the settings that differ from the saved ones. Call after `validateSettings` found nothing. */
export function changedSettings(values: SettingsFormValues, saved: RuntimeSettings): RuntimeSettingsChanges {
  const changes: RuntimeSettingsChanges = {}
  if (values.registration_mode !== saved.registration_mode) changes.registration_mode = values.registration_mode
  if (values.demo_llm_enabled !== saved.demo_llm_enabled) changes.demo_llm_enabled = values.demo_llm_enabled
  // Money stays a string; compared as text so "100000" against "100000.00" is sent and the server normalises it.
  if (values.default_starting_cash.trim() !== saved.default_starting_cash) changes.default_starting_cash = values.default_starting_cash.trim()
  for (const field of LIMIT_FIELDS) {
    const value = Number(values.limits[field.key].trim())
    if (value !== saved[field.key]) changes[field.key] = value
  }
  return changes
}
