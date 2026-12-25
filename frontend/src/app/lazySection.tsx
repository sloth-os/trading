/** Settings sections whose code is fetched when they are opened. */
import { lazy, Suspense, useState, type ComponentType, type ReactElement } from 'react'

import { Spinner } from '@/ui'

/** `element: lazySection(async () => (await import('./ProfileSection')).ProfileSection)` */
export function lazySection(load: () => Promise<ComponentType>): ReactElement {
  function Section() {
    // Each visit asks for the code: a browser keeps what it has loaded, and React would keep a failure for good.
    const [Content] = useState(() => lazy(async () => ({ default: await load() })))
    return (
      <Suspense
        fallback={
          <p className="flex items-center gap-2 py-8 text-sm text-muted" role="status">
            <Spinner size={16} /> Loading…
          </p>
        }
      >
        <Content />
      </Suspense>
    )
  }
  return <Section />
}
