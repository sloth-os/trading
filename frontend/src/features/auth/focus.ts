/** What a user has to see when a form was refused, and where the keyboard goes when the control that had the focus is gone. */
import { useEffect, useRef, type RefObject } from 'react'

/**
 * Takes the user to the first field of a refused form that says what is wrong: its message can be out of sight when
 * the button is pressed. `fields` are the messages of the form, an object of its own after every refusal.
 *
 *   const form = useRefusedFocus(fields)
 *   <form ref={form} …>
 */
export function useRefusedFocus(fields: Record<string, string>): RefObject<HTMLFormElement | null> {
  const form = useRef<HTMLFormElement>(null)
  useEffect(() => {
    if (Object.keys(fields).length > 0) form.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus()
  }, [fields])
  return form
}

/**
 * For the message about a whole form, as its `ref`. It stands in front of the button that was pressed, not above the
 * fields, which can be out of sight by then; where the window ends right below the button it is brought into view.
 */
export function showMessage(node: HTMLElement | null): void {
  node?.scrollIntoView({ block: 'nearest' })
}

const CONTROLS = 'a[href], button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled)'

/**
 * Keeps the keyboard at its place in a list whose controls go away with what they did: the menu of a notification that
 * was marked as read, the row of a token that was revoked. The control that took the place gets the focus; the browser
 * alone would start again at the top of the page.
 *
 *   const list = useKeptFocus<HTMLDivElement>()
 *   <div ref={list}><DataTable … /></div>
 */
export function useKeptFocus<T extends HTMLElement>(): RefObject<T | null> {
  const area = useRef<T>(null)
  useEffect(() => {
    const element = area.current
    if (!element) return
    const controls = () => [...element.querySelectorAll<HTMLElement>(CONTROLS)]
    let last: HTMLElement | null = null
    let place = 0
    const note = (event: FocusEvent) => {
      last = event.target as HTMLElement
      place = controls().indexOf(last)
    }
    const observer = new MutationObserver(() => {
      if (!last) return
      if (last.isConnected) {
        place = controls().indexOf(last)
        return
      }
      last = null
      if (document.activeElement && document.activeElement !== document.body) return
      const left = controls()
      const next = left[place] ?? left.at(-1)
      next?.focus()
    })
    element.addEventListener('focusin', note)
    observer.observe(element, { childList: true, subtree: true })
    return () => {
      element.removeEventListener('focusin', note)
      observer.disconnect()
    }
  }, [])
  return area
}
