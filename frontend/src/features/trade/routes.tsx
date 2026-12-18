import { defineFeature, NAV_ORDER } from '@/app/feature'
import { TradeIcon } from '@/ui'

import { PageLoading } from './PageLoading'

import { registerSimulatorStreamRules } from './stream'

registerSimulatorStreamRules()

export default defineFeature({
  id: 'trade',
  usesSelection: true,
  routes: [{ path: 'trade', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./TradePage')).TradePage }) }],
  nav: [{ id: 'trade', label: 'Trade', to: '/trade', icon: TradeIcon, order: NAV_ORDER.trade }],
})
