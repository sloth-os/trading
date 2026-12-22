import { defineFeature } from '@/app/feature'

import { PageLoading } from '../trade/PageLoading'
import { registerAnalystStreamRules } from './api'

registerAnalystStreamRules()

/** AI > Analyst. `/ai/analyst?symbol=AAPL` opens the request form for a symbol ("Analyze with AI"). */
export default defineFeature({
  id: 'analyst',
  routes: [
    { path: 'ai/analyst', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./AnalystPage')).AnalystPage }) },
    { path: 'ai/analyst/scorecard', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./ScorecardPage')).ScorecardPage }) },
    { path: 'ai/analyst/:analysisId', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./AnalysisPage')).AnalysisPage }) },
  ],
})
