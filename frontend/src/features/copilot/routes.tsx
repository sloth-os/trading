import { Navigate } from 'react-router'

import { defineFeature, NAV_ORDER } from '@/app/feature'
import { SparklesIcon } from '@/ui'

import { PageLoading } from '../trade/PageLoading'
import { registerCopilotStreamRules } from './api'
import { CopilotPanel } from './CopilotPanel'

registerCopilotStreamRules()

/** The AI area's entry in the sidebar, the copilot pages, the proposals inbox and the docked panel. */
export default defineFeature({
  id: 'copilot',
  routes: [
    { path: 'ai', element: <Navigate to="/ai/copilot" replace /> },
    { path: 'ai/copilot', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./CopilotPage')).CopilotPage }) },
    { path: 'ai/copilot/:threadId', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./CopilotPage')).CopilotPage }) },
    { path: 'ai/proposals', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./ProposalsPage')).ProposalsPage }) },
  ],
  nav: [{ id: 'ai', label: 'AI', to: '/ai', icon: SparklesIcon, order: NAV_ORDER.ai }],
  sidePanel: { id: 'copilot', title: 'Copilot', icon: SparklesIcon, component: CopilotPanel },
  usesSelection: true,
})
