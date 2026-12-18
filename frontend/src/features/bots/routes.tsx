import { defineFeature, NAV_ORDER } from '@/app/feature'
import { BotIcon } from '@/ui'

import { PageLoading } from '../trade/PageLoading'
import { registerBotStreamRules } from './api'

registerBotStreamRules()

export default defineFeature({
  id: 'bots',
  routes: [
    { path: 'bots', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./BotsPage')).BotsPage }) },
    { path: 'bots/:botId', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./BotPage')).BotPage }) },
  ],
  nav: [{ id: 'bots', label: 'Bots', to: '/bots', icon: BotIcon, order: NAV_ORDER.bots }],
})
