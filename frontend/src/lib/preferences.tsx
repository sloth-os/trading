/**
 * Preferences of the user: theme, the up / down colour convention, the display time zone, whether the order
 * ticket shows remarks, and whether the dashboard shows the first steps. They live in the user's profile; a copy of the appearance in local storage keeps the sign-in page and the first paint in the
 * chosen theme. The provider stamps `data-theme` and `data-updown` on <html>, which is what the tokens read.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import type { Preferences } from './api/types'
import { resolveTimeZone } from './format/datetime'
import { readSetting, settingKey, useLocalSetting } from './hooks/useLocalSetting'
import { preferencesOf, useSession } from './session'

export type ThemeChoice = 'system' | 'light' | 'dark'
export type ResolvedTheme = 'light' | 'dark'
export type ColorConvention = 'green_up' | 'red_up'

export interface PreferencesValue {
  theme: ThemeChoice
  resolvedTheme: ResolvedTheme
  colorConvention: ColorConvention
  /** The zone times are shown in (the preference, or the browser's zone). */
  timeZone: string
  /** The stored preference; null follows the browser. */
  timeZonePreference: string | null
  /** Whether the preview of an order may state facts about the account that bear on it. */
  orderRemarks: boolean
  /** Whether the dashboard shows the first steps: until they are finished or dismissed. */
  firstSteps: boolean
  setTheme: (theme: ThemeChoice) => Promise<void>
  setColorConvention: (convention: ColorConvention) => Promise<void>
  setTimeZone: (zone: string | null) => Promise<void>
  setOrderRemarks: (shown: boolean) => Promise<void>
  setFirstSteps: (shown: boolean) => Promise<void>
}

interface StoredPrefs {
  theme: ThemeChoice
  color_convention: ColorConvention
  timezone: string | null
}

const DEFAULTS: StoredPrefs = { theme: 'system', color_convention: 'green_up', timezone: null }

function isStoredPrefs(value: unknown): value is StoredPrefs {
  if (typeof value !== 'object' || value === null) return false
  const v = value as Record<string, unknown>
  return (
    (v.theme === 'system' || v.theme === 'light' || v.theme === 'dark') &&
    (v.color_convention === 'green_up' || v.color_convention === 'red_up') &&
    (v.timezone === null || typeof v.timezone === 'string')
  )
}

const PreferencesContext = createContext<PreferencesValue | null>(null)

function systemTheme(): ResolvedTheme {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(prefers-color-scheme: dark)').matches
    ? 'dark'
    : 'light'
}

function useSystemTheme(): ResolvedTheme {
  const [theme, setTheme] = useState<ResolvedTheme>(systemTheme)
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const onChange = () => setTheme(media.matches ? 'dark' : 'light')
    media.addEventListener('change', onChange)
    return () => media.removeEventListener('change', onChange)
  }, [])
  return theme
}

/** Stamp the theme on <html>; also called once before the first render to avoid a flash. */
export function applyThemeAttributes(theme: ResolvedTheme, convention: ColorConvention): void {
  const root = document.documentElement
  root.dataset.theme = theme
  root.dataset.updown = convention === 'red_up' ? 'red-up' : 'green-up'
}

/** Apply the locally remembered theme without waiting for React or the profile. */
export function stampStoredTheme(): void {
  let stored: StoredPrefs = DEFAULTS
  try {
    const parsed: unknown = JSON.parse(readSetting(settingKey('prefs')) ?? 'null')
    if (isStoredPrefs(parsed)) stored = parsed
  } catch {
    // Unreadable setting: the defaults apply.
  }
  applyThemeAttributes(stored.theme === 'system' ? systemTheme() : stored.theme, stored.color_convention)
}

/** `base` with the changes that are on their way to the server, the latest last. */
const withChanges = (base: StoredPrefs, changes: readonly Preferences[]): StoredPrefs => Object.assign({}, base, ...changes) as StoredPrefs

export function PreferencesProvider({ children }: { children: ReactNode }) {
  const { user, updateProfile } = useSession()
  const [stored, setStored] = useLocalSetting<StoredPrefs>('prefs', DEFAULTS, { validate: isStoredPrefs })
  const system = useSystemTheme()

  // The profile is the source of truth once it is known: mirror it locally. What the user never chose gets
  // the default, not what an earlier user of this browser chose.
  const serverPrefs = useMemo(() => (user ? preferencesOf(user) : null), [user])
  const profile = useRef<StoredPrefs>(DEFAULTS)
  const underWay = useRef<Preferences[]>([])
  // Changes belong to the user who made them. This runs before the profile of the next one is read below, and when a
  // direct change of user replaces this provider.
  useEffect(
    () => () => {
      underWay.current = []
    },
    [user?.id],
  )
  useEffect(() => {
    if (!serverPrefs) return
    profile.current = {
      theme: serverPrefs.theme ?? DEFAULTS.theme,
      color_convention: serverPrefs.color_convention ?? DEFAULTS.color_convention,
      // The server drops a key set to null, so an absent zone means "follow the browser".
      timezone: serverPrefs.timezone ?? null,
    }
    // The answer to one change does not know the next one, which the user sees already.
    const next = withChanges(profile.current, underWay.current)
    if (next.theme !== stored.theme || next.color_convention !== stored.color_convention || next.timezone !== stored.timezone) {
      setStored(next)
    }
    // Only react to a sign-in and to profile changes, not to local edits in flight.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [user?.id, serverPrefs?.theme, serverPrefs?.color_convention, serverPrefs?.timezone])

  const resolvedTheme: ResolvedTheme = stored.theme === 'system' ? system : stored.theme
  useEffect(() => {
    applyThemeAttributes(resolvedTheme, stored.color_convention)
  }, [resolvedTheme, stored.color_convention])

  const signedIn = user !== null
  const firstSteps = user?.settings.first_steps !== false
  const save = useCallback(
    async (patch: Preferences) => {
      if (!signedIn) {
        setStored(withChanges(stored, [patch]))
        return
      }
      underWay.current = [...underWay.current, patch]
      setStored(withChanges(stored, underWay.current))
      const settled = () => {
        underWay.current = underWay.current.filter((item) => item !== patch)
      }
      try {
        await updateProfile({ settings: { ...patch } })
        settled()
      } catch (error) {
        // The appearance may be another user's by now.
        if (underWay.current.includes(patch)) {
          settled()
          setStored(withChanges(profile.current, underWay.current))
        }
        throw error
      }
    },
    [stored, setStored, signedIn, updateProfile],
  )

  const value = useMemo<PreferencesValue>(
    () => ({
      theme: stored.theme,
      resolvedTheme,
      colorConvention: stored.color_convention,
      timeZone: resolveTimeZone(stored.timezone),
      timeZonePreference: stored.timezone,
      orderRemarks: serverPrefs?.order_remarks ?? true,
      firstSteps,
      setTheme: (theme) => save({ theme }),
      setColorConvention: (color_convention) => save({ color_convention }),
      setTimeZone: (timezone) => save({ timezone }),
      setOrderRemarks: async (shown) => {
        await updateProfile({ settings: { order_remarks: shown } })
      },
      setFirstSteps: async (shown) => {
        await updateProfile({ settings: { first_steps: shown } })
      },
    }),
    [stored, resolvedTheme, serverPrefs?.order_remarks, firstSteps, save, updateProfile],
  )

  return <PreferencesContext.Provider value={value}>{children}</PreferencesContext.Provider>
}

const FALLBACK: PreferencesValue = {
  theme: 'system',
  resolvedTheme: 'light',
  colorConvention: 'green_up',
  timeZone: resolveTimeZone(null),
  timeZonePreference: null,
  orderRemarks: true,
  firstSteps: true,
  setTheme: async () => {},
  setColorConvention: async () => {},
  setTimeZone: async () => {},
  setOrderRemarks: async () => {},
  setFirstSteps: async () => {},
}

/** Preferences in effect. Outside a provider (isolated component tests) the defaults apply. */
export function usePreferences(): PreferencesValue {
  return useContext(PreferencesContext) ?? FALLBACK
}

/** Test helper: fixed preferences. */
export function StaticPreferencesProvider({ value, children }: { value: Partial<PreferencesValue>; children: ReactNode }) {
  return <PreferencesContext.Provider value={{ ...FALLBACK, ...value }}>{children}</PreferencesContext.Provider>
}
