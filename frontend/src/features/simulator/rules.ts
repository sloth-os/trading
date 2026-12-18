/** The trading rules of an account (commission, slippage, margin, shorting) as form state. Pure functions. */
import { dec, tryDecimal } from '@/lib/format'

export type CommissionKind = 'none' | 'per_share' | 'percent' | 'flat'

export interface RulesState {
  commissionKind: CommissionKind
  /** Per share and flat: money. Percent: a percentage of the order value. */
  commissionRate: string
  commissionMinimum: string
  slippageBps: string
  spreadBps: string
  allowFractional: boolean
  allowShort: boolean
  liquidityGuard: boolean
  limitFill: 'touch' | 'through'
  /** Percentages. */
  initialMargin: string
  maintenanceLong: string
  maintenanceShort: string
  marginRate: string
  borrowRate: string
}

export const DEFAULT_RULES: RulesState = {
  commissionKind: 'none',
  commissionRate: '0',
  commissionMinimum: '0',
  slippageBps: '1',
  spreadBps: '0',
  allowFractional: true,
  allowShort: false,
  liquidityGuard: false,
  limitFill: 'touch',
  initialMargin: '50',
  maintenanceLong: '25',
  maintenanceShort: '30',
  marginRate: '8',
  borrowRate: '1',
}

const text = (value: unknown, fallback: string): string => (typeof value === 'string' && tryDecimal(value) ? value : typeof value === 'number' && Number.isFinite(value) ? String(value) : fallback)

/** `"0.25"` → `"25"`. */
export function fractionToPercent(value: unknown, fallback: string): string {
  const parsed = tryDecimal(text(value, ''))
  return parsed ? dec.toPlainString(dec.stripZeros(dec.mul(parsed, '100'))) : fallback
}

/** `"25"` → `"0.25"`. */
export function percentToFraction(value: string): string {
  const result = dec.div(value.trim() || '0', '100', 10)
  return result ? dec.toPlainString(dec.stripZeros(result)) : '0'
}

const plain = (value: string): string => {
  const parsed = tryDecimal(value.trim())
  return parsed ? dec.toPlainString(parsed) : '0'
}

export function rulesFromSettings(settings: Record<string, unknown> | null | undefined): RulesState {
  const s = settings ?? {}
  const commission = (typeof s.commission === 'object' && s.commission !== null ? s.commission : {}) as Record<string, unknown>
  const kind = (['none', 'per_share', 'percent', 'flat'] as const).find((candidate) => candidate === commission.kind) ?? 'none'
  return {
    commissionKind: kind,
    commissionRate: kind === 'percent' ? fractionToPercent(commission.rate, '0') : text(commission.rate, '0'),
    commissionMinimum: text(commission.minimum, '0'),
    slippageBps: text(s.slippage_bps, DEFAULT_RULES.slippageBps),
    spreadBps: text(s.spread_bps, DEFAULT_RULES.spreadBps),
    allowFractional: s.allow_fractional !== false,
    allowShort: s.allow_short === true,
    liquidityGuard: s.liquidity_guard === true,
    limitFill: s.limit_fill === 'through' ? 'through' : 'touch',
    initialMargin: fractionToPercent(s.initial_margin, DEFAULT_RULES.initialMargin),
    maintenanceLong: fractionToPercent(s.maintenance_long, DEFAULT_RULES.maintenanceLong),
    maintenanceShort: fractionToPercent(s.maintenance_short, DEFAULT_RULES.maintenanceShort),
    marginRate: fractionToPercent(s.margin_rate_apr, DEFAULT_RULES.marginRate),
    borrowRate: fractionToPercent(s.borrow_rate_apr, DEFAULT_RULES.borrowRate),
  }
}

/** The `settings` object of the API for these rules. Margin fields are sent for margin accounts only. */
export function rulesToSettings(rules: RulesState, kind: 'cash' | 'margin'): Record<string, unknown> {
  const settings: Record<string, unknown> = {
    commission: {
      kind: rules.commissionKind,
      rate: rules.commissionKind === 'none' ? '0' : rules.commissionKind === 'percent' ? percentToFraction(rules.commissionRate) : plain(rules.commissionRate),
      minimum: rules.commissionKind === 'none' ? '0' : plain(rules.commissionMinimum),
      max_pct: null,
    },
    slippage_bps: plain(rules.slippageBps),
    spread_bps: plain(rules.spreadBps),
    allow_fractional: rules.allowFractional,
    allow_short: kind === 'margin' && rules.allowShort,
    liquidity_guard: rules.liquidityGuard,
    limit_fill: rules.limitFill,
  }
  if (kind === 'margin') {
    settings.initial_margin = percentToFraction(rules.initialMargin)
    settings.maintenance_long = percentToFraction(rules.maintenanceLong)
    settings.maintenance_short = percentToFraction(rules.maintenanceShort)
    settings.margin_rate_apr = percentToFraction(rules.marginRate)
    settings.borrow_rate_apr = percentToFraction(rules.borrowRate)
  }
  return settings
}
