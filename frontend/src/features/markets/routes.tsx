import { defineFeature, NAV_ORDER } from '@/app/feature'
import { CandlesIcon } from '@/ui'

import { PageLoading } from '../trade/PageLoading'

export default defineFeature({
  id: 'markets',
  usesSelection: true,
  symbolPath: (symbol) => `/markets/${encodeURIComponent(symbol)}`,
  routes: [
    { path: 'markets', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./MarketsPage')).MarketsPage }) },
    { path: 'markets/screener', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./ScreenerPage')).ScreenerPage }) },
    { path: 'markets/:symbol', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./SymbolPage')).SymbolPage }) },
  ],
  nav: [{ id: 'markets', label: 'Markets', to: '/markets', icon: CandlesIcon, order: NAV_ORDER.markets }],
})
