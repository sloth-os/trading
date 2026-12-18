/**
 * Small UI settings kept in local storage (ids, toggles, layout choices — never secrets or server data).
 * Changes are shared between components and browser tabs.
 */
import { useCallback, useMemo, useSyncExternalStore } from 'react'

const PREFIX = 'sq:'
const listeners = new Map<string, Set<() => void>>()
/** Fallback when storage is unavailable (private mode, blocked cookies). */
const memory = new Map<string, string>()

function storage(): Storage | null {
  try {
    return window.localStorage
  } catch {
    return null
  }
}

export function settingKey(key: string, userId?: number | string | null): string {
  return userId === null || userId === undefined ? `${PREFIX}${key}` : `${PREFIX}u${userId}:${key}`
}

export function readSetting(fullKey: string): string | null {
  try {
    return storage()?.getItem(fullKey) ?? memory.get(fullKey) ?? null
  } catch {
    return memory.get(fullKey) ?? null
  }
}

export function writeSetting(fullKey: string, raw: string | null): void {
  if (raw === null) memory.delete(fullKey)
  else memory.set(fullKey, raw)
  try {
    if (raw === null) storage()?.removeItem(fullKey)
    else storage()?.setItem(fullKey, raw)
  } catch {
    // Storage is full or blocked: the in-memory copy keeps the setting for this tab.
  }
  for (const listener of Array.from((listeners.get(fullKey) ?? []))) listener()
}

function subscribe(fullKey: string, listener: () => void): () => void {
  let set = listeners.get(fullKey)
  if (!set) {
    set = new Set()
    listeners.set(fullKey, set)
  }
  set.add(listener)
  const onStorage = (event: StorageEvent) => {
    if (event.key === fullKey || event.key === null) listener()
  }
  window.addEventListener('storage', onStorage)
  return () => {
    set.delete(listener)
    window.removeEventListener('storage', onStorage)
  }
}

export interface LocalSettingOptions<T> {
  /** Scope the setting to a user so accounts on a shared browser do not mix. */
  userId?: number | string | null
  /** Reject stored values that no longer make sense; the default is used instead. */
  validate?: (value: unknown) => value is T
}

/**
 * `const [dense, setDense] = useLocalSetting('orders.dense', false)`.
 * Values are stored as JSON. Pass `null` to the setter to remove the setting.
 */
export function useLocalSetting<T>(key: string, defaultValue: T, options: LocalSettingOptions<T> = {}): [T, (value: T | null) => void] {
  const { userId, validate } = options
  const fullKey = settingKey(key, userId)
  const raw = useSyncExternalStore(
    useCallback((listener: () => void) => subscribe(fullKey, listener), [fullKey]),
    () => readSetting(fullKey),
    () => null,
  )
  const value = useMemo<T>(() => {
    if (raw === null) return defaultValue
    try {
      const parsed: unknown = JSON.parse(raw)
      if (validate ? validate(parsed) : parsed !== null && parsed !== undefined) return parsed as T
    } catch {
      // Not JSON: ignore the stored value.
    }
    return defaultValue
    // defaultValue and validate are expected to be stable enough; raw drives the update.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [raw])
  const set = useCallback((next: T | null) => writeSetting(fullKey, next === null ? null : JSON.stringify(next)), [fullKey])
  return [value, set]
}
