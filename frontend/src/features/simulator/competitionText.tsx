/** How competitions are described: their state, market, window and rules. */
import { formatMoney, formatPrice, formatQty } from '@/lib/format'
import { Badge, Time, type KeyValueItem, type Tone } from '@/ui'

import type { Competition } from '../trade/types'
import { rulesFromSettings, type RulesState } from './rules'

export const MARKET_LABEL: Record<Competition['market'], string> = {
  live: 'Live market',
  history: 'Real history',
  generated: 'Generated market',
}

const STATE: Record<Competition['state'], { label: string; tone: Tone }> = {
  scheduled: { label: 'Not started', tone: 'neutral' },
  running: { label: 'Running', tone: 'info' },
  settling: { label: 'Closing', tone: 'warning' },
  finished: { label: 'Finished', tone: 'success' },
}

export function CompetitionState({ state }: { state: Competition['state'] }) {
  return <Badge tone={STATE[state].tone}>{STATE[state].label}</Badge>
}

/** Whether a user who does not take part could join now. The server decides; this explains the button. */
export function joinState(competition: Competition): { offered: boolean; reason: string | null } {
  if (competition.is_member) return { offered: false, reason: null }
  if (competition.state === 'settling' || competition.state === 'finished') return { offered: false, reason: null }
  if (competition.state === 'running' && !competition.rules.late_join) return { offered: false, reason: 'It has started and takes no more members.' }
  if (competition.members >= competition.max_members) return { offered: false, reason: 'It is full.' }
  return { offered: competition.visibility === 'public' || competition.is_organizer, reason: null }
}

export function CompetitionWindow({ competition }: { competition: Competition }) {
  if (competition.market === 'live') {
    return (
      <>
        <Time value={competition.start_at} /> to <Time value={competition.end_at} />
      </>
    )
  }
  return (
    <>
      <Time value={competition.first_session} format="date" /> to <Time value={competition.final_session} format="date" />
    </>
  )
}

const yesNo = (value: boolean): string => (value ? 'Allowed' : 'Not allowed')

const usd = (value: string): string => formatPrice(value, { currency: 'USD', exact: true })

function commission(rules: RulesState): string {
  if (rules.commissionKind === 'none') return 'None'
  if (rules.commissionKind === 'flat') return `${usd(rules.commissionRate)} per order`
  const minimum = Number(rules.commissionMinimum) > 0 ? `, at least ${usd(rules.commissionMinimum)} per order` : ''
  if (rules.commissionKind === 'percent') return `${rules.commissionRate}% of the order value${minimum}`
  return `${usd(rules.commissionRate)} per share${minimum}${rules.commissionCap ? `, at most ${rules.commissionCap}% of the order value` : ''}`
}

/**
 * What an order costs and how it fills: the same rows in every market, with what holds there. A replay fills on daily bars, which
 * have no spread. Live, a limit order fills when a quote reaches its limit, whatever the volume.
 */
function fillRules(rules: RulesState, live: boolean): KeyValueItem[] {
  const spread = live && Number(rules.spreadBps) > 0
  return [
    { label: 'Commission', value: commission(rules) },
    { label: 'Slippage', value: `${rules.slippageBps} bps, coins ${rules.cryptoSlippageBps} bps`, hint: 'Against you on market and stop orders. 1 bp = 0.01%.' },
    { label: 'Spread', value: spread ? `${rules.spreadBps} bps on each side of the price` : 'None', hint: spread ? 'For quotes without a bid and an ask price.' : live ? undefined : 'Daily prices have no bid and ask.' },
    { label: 'Limit orders', value: `Fill when the price ${rules.limitFill === 'through' && !live ? 'trades through' : 'touches'} the limit` },
    { label: "Share of a day's volume", value: rules.maxParticipation && !live ? `At most ${rules.maxParticipation}% per order` : 'No limit' },
  ]
}

function marginRules(rules: RulesState): KeyValueItem[] {
  const maintenance = rules.allowShort ? `${rules.maintenanceLong}% of long positions, ${rules.maintenanceShort}% of short positions` : `${rules.maintenanceLong}%`
  return [
    { label: 'Initial margin', value: `${rules.initialMargin}%` },
    { label: 'Maintenance margin', value: maintenance, hint: 'Less equity than that is a margin call.' },
    { label: 'Margin interest', value: `${rules.marginRate}% a year`, hint: 'On negative cash.' },
    ...(rules.allowShort ? [{ label: 'Borrow fee', value: `${rules.borrowRate}% a year`, hint: 'On short positions.' }] : []),
  ]
}

/** What an order in the competition has to keep to, in words. Shown in the ticket and among the rules. */
export function positionRule(share: number): string {
  return `At most ${formatQty(share * 100)}% of the equity in one instrument`
}

/** The rules every account of the competition trades under. */
export function competitionRules(competition: Competition): KeyValueItem[] {
  const { rules } = competition
  const settings = rulesFromSettings(rules.settings)
  const margin = rules.account_kind === 'margin'
  return [
    { label: 'Starting cash', value: formatMoney(rules.starting_cash) },
    { label: 'Account type', value: margin ? 'Margin' : 'Cash' },
    { label: 'Instruments', value: rules.symbols === null ? 'All of the market' : rules.symbols.join(', ') },
    ...(competition.calendar ? [{ label: 'Sessions', value: competition.calendar === '24x7' ? 'Every day' : 'The trading days of the New York Stock Exchange' }] : []),
    {
      label: 'Largest position',
      value: rules.max_position_pct === null ? 'No limit' : positionRule(rules.max_position_pct),
      hint: rules.max_position_pct === null ? undefined : 'When an order is placed, working orders included. A position that grows beyond it through its price is not cut.',
    },
    { label: 'Lowest share price', value: rules.min_price === null ? 'No limit' : usd(rules.min_price), hint: rules.min_price === null ? undefined : 'Below it nothing can be bought or sold short. Coins are exempt.' },
    {
      label: 'Trades needed for a rank',
      value: rules.min_trades === 0 ? 'None' : `${rules.min_trades}`,
      hint: rules.min_trades === 0 ? undefined : 'Filled orders. Members with fewer are listed after all others, without a rank.',
    },
    { label: 'Ranked by', value: rules.rank_by === 'excess_return' ? 'Difference to the benchmark since joining' : 'Return on the starting cash' },
    ...fillRules(settings, competition.market === 'live'),
    { label: 'Fractional quantities', value: yesNo(settings.allowFractional) },
    { label: 'Liquidity guard', value: settings.liquidityGuard ? 'On' : 'Off', hint: settings.liquidityGuard ? 'No position above 10% of the average daily volume, and no purchase or short sale below a price of 1.00.' : undefined },
    { label: 'Short selling', value: yesNo(margin && settings.allowShort) },
    ...(margin ? marginRules(settings) : []),
    { label: 'Working orders', value: `At most ${settings.maxOpenOrders || 200} at once, bracket exits included` },
    { label: 'Bots and API orders', value: yesNo(rules.allow_bots) },
    { label: 'AI agents', value: yesNo(rules.allow_agents) },
    { label: 'Joining after the start', value: yesNo(rules.late_join) },
  ]
}

/** What the choice of market means for fairness. Shown before joining and while creating. */
export function fairness(market: Competition['market']): string {
  if (market === 'live') return 'Everybody trades the same live prices at the same time. Nobody can know what comes next.'
  if (market === 'history') return 'Real history is public. A member can look up what came next, or play the same period in a world of their own first. Play it with people you trust, or choose the generated market.'
  return 'The prices are generated for this competition alone, from a secret that nobody is shown. Nobody can look ahead, not even the organizer.'
}
