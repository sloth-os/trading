import { defineFeature } from '@/app/feature'
import { lazySection } from '@/app/lazySection'

/** Settings > Model providers (between Appearance and Password and sessions). */
export default defineFeature({
  id: 'providers',
  settings: [{ id: 'providers', label: 'Model providers', path: 'providers', order: 30, element: lazySection(async () => (await import('./ProvidersSection')).ProvidersSection) }],
})
