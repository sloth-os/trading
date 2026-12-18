import { defineFeature, NAV_ORDER } from '@/app/feature'
import { CodeIcon } from '@/ui'

import { PageLoading } from '../trade/PageLoading'

export default defineFeature({
  id: 'strategies',
  routes: [
    { path: 'strategies', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./StrategiesPage')).StrategiesPage }) },
    { path: 'strategies/:strategyId', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./StrategyEditorPage')).StrategyEditorPage }) },
  ],
  nav: [{ id: 'strategies', label: 'Strategies', to: '/strategies', icon: CodeIcon, order: NAV_ORDER.strategies }],
})
