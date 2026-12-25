import { useEffect, useState, type ReactNode } from 'react'

import { Button } from '@/ui'

/** A little longer than the time in which two clicks count as a double click on most systems (half a second). */
const PAUSE_MS = 600

/**
 * Closes a dialog that shows a secret only once. The dialog comes up under the pointer of whoever has just pressed the
 * button that made the secret, so this one takes no clicks in the first moment: they were meant for that button.
 */
export function DoneButton({ onDone, children = 'Done' }: { onDone: () => void; children?: ReactNode }) {
  const [ready, setReady] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setReady(true), PAUSE_MS)
    return () => clearTimeout(timer)
  }, [])
  return (
    <Button variant="primary" disabled={!ready} onClick={onDone}>
      {children}
    </Button>
  )
}
