import { defineFeature } from '@/app/feature'

import { PageLoading } from '../trade/PageLoading'

/** Optimizations live under "Backtests" in the navigation: no entry of their own. */
export default defineFeature({
  id: 'optimizations',
  routes: [
    { path: 'backtests/optimizations', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./OptimizationsPage')).OptimizationsPage }) },
    { path: 'backtests/optimizations/new', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./NewOptimizationPage')).NewOptimizationPage }) },
    { path: 'backtests/optimizations/:optimizationId', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./OptimizationPage')).OptimizationPage }) },
  ],
})
