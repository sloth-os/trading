/** A page with a long form asks before what was typed is lost: with the tab, by a reload, or on the way to another page. */
import { useEffect, useRef, type RefObject } from 'react'
import { useBlocker } from 'react-router'

import { useConfirm } from '@/ui'

/**
 * `description` says what would be lost. The returned ref is for the page's own way out, after saving or deleting:
 * set it to true before navigating, and nothing is asked.
 */
export function useUnsavedGuard(unsaved: boolean, description: string): RefObject<boolean> {
  const confirm = useConfirm()
  const leaving = useRef(false)
  useEffect(() => {
    if (!unsaved) return
    const warn = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [unsaved])
  const blocker = useBlocker(({ currentLocation, nextLocation }) => unsaved && !leaving.current && currentLocation.pathname !== nextLocation.pathname)
  useEffect(() => {
    if (blocker.state !== 'blocked') return
    void confirm({ title: 'Discard the unsaved changes?', description, confirmLabel: 'Discard changes', cancelLabel: 'Keep editing', tone: 'danger' }).then((ok) => (ok ? blocker.proceed() : blocker.reset()))
  }, [blocker, confirm, description])
  return leaving
}
