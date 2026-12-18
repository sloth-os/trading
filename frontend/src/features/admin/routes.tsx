import { defineFeature, NAV_ORDER } from '@/app/feature'
import { ShieldIcon } from '@/ui'

import { PageLoading } from '../trade/PageLoading'

/** Administration: a tabbed area that only administrators see and reach. */
export default defineFeature({
  id: 'admin',
  adminRoutes: [
    {
      path: 'admin',
      hydrateFallbackElement: <PageLoading />,
      lazy: async () => ({ Component: (await import('./AdminLayout')).AdminLayout }),
      children: [
        { index: true, lazy: async () => ({ Component: (await import('./OverviewPanel')).OverviewPanel }) },
        { path: 'users', lazy: async () => ({ Component: (await import('./UsersPage')).UsersPage }) },
        { path: 'invites', lazy: async () => ({ Component: (await import('./InvitesPanel')).InvitesPanel }) },
        { path: 'settings', lazy: async () => ({ Component: (await import('./SettingsPanel')).SettingsPanel }) },
        { path: 'providers', lazy: async () => ({ Component: (await import('./SystemProvidersPanel')).SystemProvidersPanel }) },
        { path: 'market-data', lazy: async () => ({ Component: (await import('./MarketDataPanel')).MarketDataPanel }) },
        { path: 'jobs', lazy: async () => ({ Component: (await import('./JobsPanel')).JobsPanel }) },
        { path: 'audit', lazy: async () => ({ Component: (await import('./AuditPanel')).AuditPanel }) },
      ],
    },
  ],
  nav: [{ id: 'admin', label: 'Admin', to: '/admin', icon: ShieldIcon, order: NAV_ORDER.admin, admin: true }],
})
