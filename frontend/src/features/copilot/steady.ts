/** Protection against a click that was meant for what stood under the pointer a moment ago. */
import { useEffect, useLayoutEffect, useState, useSyncExternalStore } from 'react'

/** The usual time of a double click. Whoever clicks this soon after a change has not seen it. */
const NOTICE_MS = 500
const NOTHING_YET = Symbol('nothing yet')

/**
 * False for half a second after `shows` changed: another item moved up under the pointer, or a button got another
 * meaning. With `fromStart` also for the first half second of the component. A button that decides, sends, starts or
 * stops something takes no click meanwhile: give it `aria-disabled`, which keeps the keyboard focus.
 */
export function useSteady(shows: unknown, fromStart = false): boolean {
  const [noticed, setNoticed] = useState<unknown>(() => (fromStart ? NOTHING_YET : shows))
  const steady = Object.is(noticed, shows)
  useEffect(() => {
    if (steady) return
    const timer = setTimeout(() => setNoticed(() => shows), NOTICE_MS)
    return () => clearTimeout(timer)
  }, [steady, shows])
  return steady
}

/** Counts what moves the items that wait for a decision, wherever on the page they are. */
let moves = 0
const listeners = new Set<() => void>()

function moved(): void {
  moves += 1
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/**
 * The same for one item among others that each wait for a decision: false also after any of them came, went or changed
 * its `state`, because the others move with that.
 */
export function useSteadyAmong(state: string): boolean {
  useLayoutEffect(() => {
    moved()
    return moved
  }, [state])
  return useSteady(useSyncExternalStore(subscribe, () => moves), true)
}
