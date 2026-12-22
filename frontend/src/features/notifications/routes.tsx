import { defineFeature } from '@/app/feature'

import { PageLoading } from '../trade/PageLoading'

export default defineFeature({
  id: 'notifications',
  routes: [{ path: 'notifications', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./NotificationsPage')).NotificationsPage }) }],
})
