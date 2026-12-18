import { defineFeature, NAV_ORDER } from '@/app/feature'
import { HistoryIcon } from '@/ui'

import { PageLoading } from '../trade/PageLoading'

export default defineFeature({
  id: 'backtests',
  routes: [
    { path: 'backtests', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./BacktestsPage')).BacktestsPage }) },
    { path: 'backtests/new', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./NewBacktestPage')).NewBacktestPage }) },
    { path: 'backtests/:backtestId', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./BacktestPage')).BacktestPage }) },
  ],
  nav: [{ id: 'backtests', label: 'Backtests', to: '/backtests', icon: HistoryIcon, order: NAV_ORDER.backtests }],
})
