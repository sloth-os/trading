import { useCallback, useSyncExternalStore } from 'react'

/** The width from which the shell has room for one line of header controls and the navigation rail (`md`). */
export const WIDE_SCREEN = '(min-width: 48rem)'
/** The width from which the side panel stands beside the page (`xl`); below it covers a part of the page. */
export const ROOM_FOR_PANEL = '(min-width: 80rem)'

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
