/** The page of what a notification is about. */
import type { Notification } from '@/lib/api/types'

const PAGES: Record<string, (id: string) => string> = {
  account: (id) => `/simulator/accounts/${id}`,
  competition: (id) => `/simulator/competitions/${id}`,
  deployment: (id) => `/bots/${id}`,
  agent: (id) => `/ai/agents/${id}`,
  agent_trial: (id) => `/ai/agents/trials/${id}`,
  proposal: () => '/ai/proposals',
  analysis: (id) => `/ai/analyst/${id}`,
  backtest: (id) => `/backtests/${id}`,
  optimization: (id) => `/backtests/optimizations/${id}`,
}

/** Where to read on, or null: the notice names no subject, or says that the subject was deleted. */
export function subjectPath({ kind, ref_type, ref_id }: Pick<Notification, 'kind' | 'ref_type' | 'ref_id'>): string | null {
  if (ref_type === 'market_data') return '/admin/market-data'
  if (!ref_id || kind === 'competition_deleted') return null
  const path = PAGES[ref_type]?.(encodeURIComponent(ref_id)) ?? null
  // What a forced liquidation sold is among the orders of the account.
  return path && kind === 'liquidation' ? `${path}?tab=orders` : path
}
