import { Callout } from '@/ui'

import { ProvidersPanel } from '../providers/ProvidersPanel'
import { SharedUsagePanel } from './SharedUsagePanel'

/** Shared model providers: endpoints every user may use, metered by the daily token allowance. */
export function SystemProvidersPanel() {
  return (
    <div className="flex flex-col gap-4">
      <Callout tone="info" title="Shared providers are paid for by this server">
        Every user can pick a shared provider; their prompts, including portfolio details and market data, are sent to the endpoint you configure here. Usage counts against each user's daily token allowance, which you set under Registration and limits and per user under Users.
      </Callout>
      <ProvidersPanel scope="system" />
      <SharedUsagePanel />
    </div>
  )
}
