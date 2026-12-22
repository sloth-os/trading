import { useCallback, useSyncExternalStore } from 'react'

/** The width from which the shell has room for one line of header controls and the navigation rail (`md`). */
export const WIDE_SCREEN = '(min-width: 48rem)'

/** Whether a CSS media query matches, kept up to date. For layout that CSS alone cannot express. */
export function useMediaQuery(query: string): boolean {
  const subscribe = useCallback(
    (notify: () => void) => {
      const list = window.matchMedia(query)
      list.addEventListener('change', notify)
      return () => list.removeEventListener('change', notify)
    },
    [query],
  )
  return useSyncExternalStore(subscribe, () => window.matchMedia(query).matches)
}
