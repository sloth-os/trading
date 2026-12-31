/**
 * Small UI settings kept in local storage (ids, toggles, layout choices — never secrets or server data).
 * Changes are shared between components and browser tabs, unless every tab keeps its own (`perTab`).
 */
import { useCallback, useEffect, useMemo, useSyncExternalStore } from 'react'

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

function notify(fullKey: string): void {
  for (const listener of Array.from(listeners.get(fullKey) ?? [])) listener()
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
  notify(fullKey)
}

/** What a tab keeps for itself where the browser blocks its storage. */
const ownMemory = new Map<string, string>()
/** Stands for "nothing": without an entry the tab would begin with the value of another one. */
const NOTHING = 'null'

function keepOwn(fullKey: string, raw: string | null): void {
  try {
    window.sessionStorage.setItem(fullKey, raw ?? NOTHING)
  } catch {
    ownMemory.set(fullKey, raw ?? NOTHING)
  }
}

/** The value of this tab. It begins with that of the tab that was used last, also where that one has none. */
function readOwn(fullKey: string): string | null {
  let own: string | null
  try {
    own = window.sessionStorage.getItem(fullKey)
  } catch {
    own = ownMemory.get(fullKey) ?? null
  }
  if (own !== null) return own === NOTHING ? null : own
  const latest = readSetting(fullKey)
  keepOwn(fullKey, latest)
  return latest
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
  /** Every tab keeps its own value, also when it is loaded again; a new tab begins with that of the tab used last. */
  perTab?: boolean
}

export interface SetOptions {
  /** False for a value of this tab that nobody chose: new tabs do not begin with it. */
  chosen?: boolean
}

/**
 * `const [dense, setDense] = useLocalSetting('orders.dense', false)`.
 * Values are stored as JSON. Pass `null` to the setter to remove the setting.
 */
export function useLocalSetting<T>(key: string, defaultValue: T, options: LocalSettingOptions<T> = {}): [T, (value: T | null, how?: SetOptions) => void] {
  const { userId, validate, perTab = false } = options
  const fullKey = settingKey(key, userId)
  const raw = useSyncExternalStore(
    useCallback((listener: () => void) => subscribe(fullKey, listener), [fullKey]),
    () => (perTab ? readOwn(fullKey) : readSetting(fullKey)),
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
  const set = useCallback(
    (next: T | null, { chosen = true }: SetOptions = {}) => {
      const text = next === null ? null : JSON.stringify(next)
      if (perTab) keepOwn(fullKey, text)
      if (perTab && !chosen) notify(fullKey)
      else writeSetting(fullKey, text)
    },
    [fullKey, perTab],
  )
  // A link opened in a new tab continues with what this tab shows, whatever has been chosen in another one since.
  useEffect(() => {
    if (!perTab) return
    const share = () => {
      const own = readOwn(fullKey)
      if (own !== readSetting(fullKey)) writeSetting(fullKey, own)
    }
    window.addEventListener('focus', share)
    return () => window.removeEventListener('focus', share)
  }, [fullKey, perTab])
  return [value, set]
}
