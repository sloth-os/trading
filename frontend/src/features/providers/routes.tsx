import { lazy, Suspense } from 'react'

import { defineFeature } from '@/app/feature'
import { Spinner } from '@/ui'

const ProvidersSection = lazy(async () => ({ default: (await import('./ProvidersSection')).ProvidersSection }))

function Loading() {
  return (
    <p className="flex items-center gap-2 py-8 text-sm text-muted" role="status">
      <Spinner size={16} /> Loading…
    </p>
  )
}

/** Settings > Model providers (between Appearance and Password and sessions). */
export default defineFeature({
  id: 'providers',
  settings: [
    {
      id: 'providers',
      label: 'Model providers',
      path: 'providers',
      order: 30,
      element: (
        <Suspense fallback={<Loading />}>
          <ProvidersSection />
        </Suspense>
      ),
    },
  ],
})
