import { defineFeature, NAV_ORDER } from '@/app/feature'
import { HomeIcon } from '@/ui'

import { PageLoading } from '../trade/PageLoading'

export default defineFeature({
  id: 'dashboard',
  usesSelection: true,
  routes: [{ index: true, hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./DashboardPage')).DashboardPage }) }],
  nav: [{ id: 'dashboard', label: 'Dashboard', to: '/', icon: HomeIcon, order: NAV_ORDER.dashboard }],
})
