/**
 * Event-stream rules of the simulator: which queries an event makes stale. Registered once, when the route
 * modules are discovered. (`account` and `world` events already refresh the `accounts` and `worlds`
 * prefixes: the application providers register those.)
 */
import { accountKeys, competitionKeys, marketKeys, worldKeys } from '@/lib/query'
import { eventStream } from '@/lib/stream/eventStream'

import { tradeKeys } from './api'
import { LIVE_WORLD_ID } from './types'

let registered = false

export function registerSimulatorStreamRules(): void {
  if (registered) return
  registered = true
  eventStream.invalidateOn('order', (event) => [tradeKeys.account(event.account_id), accountKeys.lists()])
  eventStream.invalidateOn('fill', (event) => [tradeKeys.account(event.account_id), accountKeys.lists()])
  // A replay world that moved has new prices, new valuations and possibly new fills.
  eventStream.invalidateOn('world', (event) => (event.world_id === LIVE_WORLD_ID ? [] : [marketKeys.scope('world', event.world_id), accountKeys.all]))
  // While a competition's clock plays its page asks at intervals; every stop and the end are followed at once.
  eventStream.invalidateOn('world', (event) => (event.world_id === LIVE_WORLD_ID || event.status === 'running' ? [] : [competitionKeys.all]))
  eventStream.invalidateOn('notification', (event) => (event.kind.startsWith('competition_') ? [competitionKeys.all, worldKeys.all, accountKeys.all] : []))
}
