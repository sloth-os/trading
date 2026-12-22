import { defineFeature } from '@/app/feature'

import { PageLoading } from '../trade/PageLoading'
import { registerAgentStreamRules } from './api'
import { registerTrialStreamRules } from './trials/api'

registerAgentStreamRules()
registerTrialStreamRules()

/** AI > Trading agents. */
export default defineFeature({
  id: 'agents',
  routes: [
    { path: 'ai/agents', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./AgentsPage')).AgentsPage }) },
    { path: 'ai/agents/new', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./AgentEditPage')).NewAgentPage }) },
    { path: 'ai/agents/trials', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./trials/Trials')).TrialsPage }) },
    { path: 'ai/agents/trials/:trialId', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./trials/TrialPage')).TrialPage }) },
    { path: 'ai/agents/:agentId/trials/new', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./trials/NewTrialPage')).NewTrialPage }) },
    { path: 'ai/agents/:agentId', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./AgentPage')).AgentPage }) },
    { path: 'ai/agents/:agentId/edit', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./AgentEditPage')).EditAgentPage }) },
    { path: 'ai/agents/:agentId/runs/:runId', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./AgentRunPage')).AgentRunPage }) },
  ],
})
