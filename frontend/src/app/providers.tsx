/**
 * Application-wide providers, outermost first: server state, the session, preferences (theme, up / down
 * colours, time zone), toasts and confirmations. The router is rendered inside them.
 */
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query'
import { useEffect, useState, type ReactNode } from 'react'

import { applyWorld } from '@/lib/lists'
import { PreferencesProvider } from '@/lib/preferences'
import { accountKeys, competitionKeys, createQueryClient, notificationKeys, worldKeys } from '@/lib/query'
import { SessionProvider } from '@/lib/session'
import { eventStream } from '@/lib/stream/eventStream'
import { ConfirmProvider, ToastProvider } from '@/ui'

/** Which queries the foundation's resources refresh on which server event. Features register their own. */
export function registerCoreInvalidations(): () => void {
  const off = [
    eventStream.invalidateOn('notification', () => [notificationKeys.all]),
    eventStream.invalidateOn('world', (event, client) => (applyWorld(client, event) ? [] : [worldKeys.all])),
    // The lists are on every page, but only for names and states. A page that shows values asks for them itself.
    eventStream.invalidateOn('account', (event) => [accountKeys.scope('of', event.account_id), { queryKey: accountKeys.lists(), later: event.listed === false }]),
    eventStream.invalidateOn('lists', () => [worldKeys.all, accountKeys.lists(), competitionKeys.all]),
    // Every price, valuation and standing on the screen may be of another kind now: the empty key matches all.
    eventStream.invalidateOn('market_mode', () => [[]]),
    eventStream.invalidateOn('missed', () => [[]]),
  ]
  return () => off.forEach((remove) => remove())
}

export function AppProviders({ children, queryClient }: { children: ReactNode; queryClient?: QueryClient }) {
  const [client] = useState(() => queryClient ?? createQueryClient())
  useEffect(() => registerCoreInvalidations(), [])
  return (
    <QueryClientProvider client={client}>
      <SessionProvider>
        <PreferencesProvider>
          <ToastProvider>
            <ConfirmProvider>{children}</ConfirmProvider>
          </ToastProvider>
        </PreferencesProvider>
      </SessionProvider>
    </QueryClientProvider>
  )
}
