import { Navigate } from 'react-router'

import { defineFeature, NAV_ORDER } from '@/app/feature'
import { FlaskIcon } from '@/ui'

import { PageLoading } from '../trade/PageLoading'

export default defineFeature({
  id: 'simulator',
  usesSelection: true,
  routes: [
    {
      path: 'simulator',
      hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./SimulatorLayout')).SimulatorLayout }),
      children: [
        { index: true, element: <Navigate to="accounts" replace /> },
        { path: 'accounts', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./AccountsPage')).AccountsPage }) },
        { path: 'accounts/:accountId', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./AccountPage')).AccountPage }) },
        { path: 'worlds', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./WorldsPage')).WorldsPage }) },
        { path: 'competitions', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./CompetitionsPage')).CompetitionsPage }) },
        { path: 'competitions/:competitionId', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./CompetitionPage')).CompetitionPage }) },
        { path: 'performance', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./PerformancePage')).PerformancePage }) },
        { path: 'leaderboard', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./LeaderboardPage')).LeaderboardPage }) },
      ],
    },
  ],
  nav: [{ id: 'simulator', label: 'Simulator', to: '/simulator', icon: FlaskIcon, order: NAV_ORDER.simulator }],
})
