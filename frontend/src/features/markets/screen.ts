/** What a screen asks for, how it is written in the page address, and the ready-made examples. */
import type { components } from '@/lib/api/schema'
import { formatDecimal } from '@/lib/format'

type Schemas = components['schemas']
export type ScreenRequest = Schemas['ScreenIn']
export type ScreenResult = Schemas['ScreenOut']
export type ScreenRow = Schemas['ScreenRowOut']
export type ScreenExpression = Schemas['ScreenExpressionOut']
export type SkippedSymbol = Schemas['SkippedSymbolOut']
export type ScreenPreset = Schemas['PresetUniverseIn']['preset']

export const MAX_SYMBOLS = 200
export const MAX_COLUMNS = 6
export const LIMITS = [25, 50, 100, 200] as const
const DEFAULT_LIMIT = 50
const MAX_EXPRESSION = 2000
const MAX_LABEL = 40

export const PRESET_LABELS: Record<ScreenPreset, string> = {
  broad_market: 'Broad market funds',
  sector_funds: 'US sector funds',
  synthetic: 'Synthetic market',
  watchlists: 'All my watchlists',
}

export interface ScreenColumn {
  label: string
  expr: string
}

/** The form's state: everything as the user typed it. */
export interface Screen {
  /** A preset, `watchlist:<id>`, or `symbols` for the typed list. */
  universe: ScreenPreset | 'symbols' | `watchlist:${number}`
  symbols: string
  filter: string
  rank: string
  direction: 'asc' | 'desc'
  columns: ScreenColumn[]
  limit: number
}

export const EMPTY_SCREEN: Screen = { universe: 'broad_market', symbols: '', filter: '', rank: '', direction: 'desc', columns: [], limit: DEFAULT_LIMIT }

export interface ScreenExample {
  id: string
  title: string
  description: string
  screen: Pick<Screen, 'filter' | 'rank' | 'direction' | 'columns'>
}

export const EXAMPLES: readonly ScreenExample[] = [
  {
    id: 'oversold',
    title: 'Oversold',
    description: 'The 14-day relative strength index is below 35; the weakest first.',
    screen: { filter: 'rsi(close, 14) < 35', rank: 'rsi(close, 14)', direction: 'asc', columns: [{ label: '% from 52-week high', expr: '100 * (close / highest(high, 252) - 1)' }] },
  },
  {
    id: 'trend',
    title: 'Uptrend',
    description: 'Above a 50-day average that is itself above the 200-day average; the furthest above first.',
    screen: { filter: 'close > sma(close, 50) and sma(close, 50) > sma(close, 200)', rank: '100 * (close / sma(close, 200) - 1)', direction: 'desc', columns: [{ label: 'RSI 14', expr: 'rsi(close, 14)' }] },
  },
  {
    id: 'momentum',
    title: 'Momentum rank',
    description: 'Every symbol ordered by its change over 126 sessions, about six months.',
    screen: { filter: '', rank: 'roc(close, 126)', direction: 'desc', columns: [{ label: '21-day change %', expr: 'roc(close, 21)' }] },
  },
  {
    id: 'volume',
    title: 'Unusual volume',
    description: 'Volume above 1.5 times its 20-day average; the largest multiple first.',
    screen: { filter: 'volume > 1.5 * sma(volume, 20)', rank: 'volume / sma(volume, 20)', direction: 'desc', columns: [{ label: 'Volume', expr: 'volume' }] },
  },
]

/** `aapl, msft  spy` → `['AAPL', 'MSFT', 'SPY']`, without repetitions. */
export function parseSymbols(text: string): string[] {
  return Array.from(new Set(text.toUpperCase().split(/[\s,;]+/).filter(Boolean)))
}

export function watchlistId(universe: Screen['universe']): number | null {
  return universe.startsWith('watchlist:') ? Number(universe.slice('watchlist:'.length)) : null
}

/** What keeps the screen from running, or null. */
export function screenProblem(screen: Screen): { field: 'symbols' | 'filter' | 'columns'; message: string } | null {
  if (screen.universe === 'symbols') {
    const count = parseSymbols(screen.symbols).length
    if (count === 0) return { field: 'symbols', message: 'Enter at least one symbol.' }
    if (count > MAX_SYMBOLS) return { field: 'symbols', message: `At most ${MAX_SYMBOLS} symbols can be screened at once; this list has ${count}.` }
  }
  if (!screen.filter.trim() && !screen.rank.trim()) return { field: 'filter', message: 'Enter a filter, a rank or both.' }
  if (screen.columns.some((column) => !column.expr.trim())) return { field: 'columns', message: 'Every extra column needs an expression.' }
  return null
}

export function toRequest(screen: Screen, worldId: number): ScreenRequest {
  const list = watchlistId(screen.universe)
  return {
    world_id: worldId,
    universe:
      list !== null
        ? { kind: 'watchlist', watchlist_id: list }
        : screen.universe === 'symbols'
          ? { kind: 'symbols', symbols: parseSymbols(screen.symbols) }
          : { kind: 'preset', preset: screen.universe as ScreenPreset },
    filter: screen.filter.trim() || null,
    rank: screen.rank.trim() || null,
    direction: screen.direction,
    columns: screen.columns.map((column) => ({ label: column.label.trim() || column.expr.trim().slice(0, MAX_LABEL), expr: column.expr.trim() })),
    limit: screen.limit,
  }
}

/** The screen as query parameters; `label` and `column` repeat in step. */
export function toSearchParams(screen: Screen): URLSearchParams {
  const params = new URLSearchParams({ universe: screen.universe })
  if (screen.universe === 'symbols') params.set('symbols', parseSymbols(screen.symbols).join(','))
  if (screen.filter.trim()) params.set('filter', screen.filter.trim())
  if (screen.rank.trim()) params.set('rank', screen.rank.trim())
  if (screen.direction === 'asc') params.set('order', 'asc')
  if (screen.limit !== DEFAULT_LIMIT) params.set('limit', String(screen.limit))
  for (const column of screen.columns) {
    params.append('label', column.label.trim())
    params.append('column', column.expr.trim())
  }
  return params
}

function isUniverse(value: string | null): value is Screen['universe'] {
  return value !== null && (value === 'symbols' || Object.hasOwn(PRESET_LABELS, value) || /^watchlist:\d{1,15}$/.test(value))
}

/** The screen an address describes; null when it describes none that can run. */
export function fromSearchParams(params: URLSearchParams): Screen | null {
  const universe = params.get('universe')
  const labels = params.getAll('label')
  const limit = Number(params.get('limit') ?? DEFAULT_LIMIT)
  const screen: Screen = {
    universe: isUniverse(universe) ? universe : EMPTY_SCREEN.universe,
    symbols: parseSymbols(params.get('symbols') ?? '').join(', '),
    filter: (params.get('filter') ?? '').slice(0, MAX_EXPRESSION),
    rank: (params.get('rank') ?? '').slice(0, MAX_EXPRESSION),
    direction: params.get('order') === 'asc' ? 'asc' : 'desc',
    columns: params
      .getAll('column')
      .slice(0, MAX_COLUMNS)
      .map((expr, index) => ({ label: (labels[index] ?? '').slice(0, MAX_LABEL), expr: expr.slice(0, MAX_EXPRESSION) })),
    limit: LIMITS.find((value) => value === limit) ?? DEFAULT_LIMIT,
  }
  return screenProblem(screen) ? null : screen
}

/** An expression's value: about four significant digits, more for large numbers. */
export function formatValue(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  const size = Math.abs(value)
  if (size < 0.1) return formatDecimal(value.toFixed(8), { maxDecimals: 6 })
  const decimals = size >= 1000 ? 0 : size >= 10 ? 2 : 3
  return formatDecimal(value.toFixed(8), { minDecimals: decimals, maxDecimals: decimals })
}
