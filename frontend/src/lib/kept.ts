/**
 * What a page remembers of itself for Back and Forward: the page of a list, its filter, what was typed into its search field, how far
 * it was scrolled. All of it belongs to one entry of the browser's history, so a link that opens the page once more starts afresh. It
 * lives in the memory of this tab only: a reload forgets it, and so does the tab when its user leaves (`ForgetPlaces`).
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type Dispatch, type RefObject, type SetStateAction } from 'react'
import { useLocation, useNavigationType } from 'react-router'

const MOST_ENTRIES = 100
/** How long a page may take to become as long as it was. */
const PATIENCE = 3000

const kept = new Map<string, Map<string, unknown>>()

export function forgetKept(): void {
  kept.clear()
}

function keep(entry: string, name: string, value: unknown): void {
  const values = kept.get(entry) ?? new Map<string, unknown>()
  // Used last, so it goes last.
  kept.delete(entry)
  kept.set(entry, values.set(name, value))
  for (const oldest of kept.keys()) {
    if (kept.size <= MOST_ENTRIES) break
    kept.delete(oldest)
  }
}

/** The entry of the history that is shown. Entries that the router has not made (the first one, a link to "#main") share one key. */
function useEntry(): { entry: string; pathname: string; back: boolean } {
  const { key, pathname } = useLocation()
  return { entry: `${key} ${pathname}`, pathname, back: useNavigationType() === 'POP' }
}

/**
 * `useState` for a part of a page that Back should bring back. `name` tells it from the others on the page, and names what it belongs to
 * when the address does not say so (the selected account): with another name it begins anew. Without a name nothing is kept.
 */
export function useKept<T>(name: string | null, initial: T): [T, Dispatch<SetStateAction<T>>] {
  const { entry, back } = useEntry()
  const recall = (otherwise: T): T => {
    const values = kept.get(entry)
    return name !== null && values?.has(name) ? (values.get(name) as T) : otherwise
  }
  const [value, setValue] = useState<T>(() => recall(initial))
  // From one entry to another one of the same page: the component stays, and takes over what was there.
  const [shown, setShown] = useState({ entry, name })
  if (shown.entry !== entry || shown.name !== name) {
    setShown({ entry, name })
    if (shown.name !== name) setValue(recall(initial))
    else if (back) setValue(recall(value))
  }
  useEffect(() => {
    if (name !== null) keep(entry, name, value)
  }, [entry, name, value])
  return [value, setValue]
}

/**
 * Where `box` is scrolled to: a new page begins at the top, and Back and Forward return to the place where the reader was. What a page
 * loads may come later, so it is tried again until the page is long enough or the reader scrolls. Returns the listener for its scrolling.
 */
export function useKeptPlace(box: RefObject<HTMLElement | null>): () => void {
  const { entry, pathname, back } = useEntry()
  const shown = useRef({ entry, pathname })
  const returning = useRef(false)
  useLayoutEffect(() => {
    const element = box.current
    const turned = shown.current.pathname !== pathname
    shown.current = { entry, pathname }
    if (!element) return
    const place = back ? kept.get(entry)?.get('place') : undefined
    if (typeof place !== 'number' || place === 0) {
      if (turned) element.scrollTop = 0
      return
    }
    const go = () => {
      element.scrollTop = place
      return element.scrollTop >= place - 1
    }
    if (go()) return
    returning.current = true
    const observer = new ResizeObserver(() => {
      if (go()) stop()
    })
    const stop = () => {
      returning.current = false
      observer.disconnect()
      clearTimeout(timer)
      for (const event of ['wheel', 'touchstart', 'pointerdown', 'keydown']) window.removeEventListener(event, stop, true)
    }
    const timer = setTimeout(stop, PATIENCE)
    for (const child of element.children) observer.observe(child)
    for (const event of ['wheel', 'touchstart', 'pointerdown', 'keydown']) window.addEventListener(event, stop, { capture: true, passive: true })
    return stop
  }, [box, entry, pathname, back])
  return useCallback(() => {
    if (box.current && !returning.current) keep(shown.current.entry, 'place', box.current.scrollTop)
  }, [box])
}
