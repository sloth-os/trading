/**
 * Pure helpers of the strategy editor: the two-way mapping between the spec object and its JSON text,
 * JSON paths of validation issues, and small immutable updates of the spec. No React here.
 */
import { formatPercent } from '@/lib/format'

import type { IndicatorDef, Issue, Language, ParamSpec, StrategySpec } from './types'

export const STARTER_SPEC: StrategySpec = {
  schema_version: 1,
  name: 'New strategy',
  description: '',
  mode: 'signals',
  timeframe: '1d',
  universe: [],
  params: {},
  indicators: {},
  signals: { long_entry: null, long_exit: null, short_entry: null, short_exit: null, rank_by: null },
  sizing: { method: 'percent_equity', value: 0.1, max_positions: 5 },
  risk: {},
  plots: [],
}

export function specToText(spec: StrategySpec): string {
  return JSON.stringify(spec, null, 2)
}

export interface ParseFailure {
  message: string
  /** 1-based position of the problem when the parser reports one. */
  line: number | null
  column: number | null
}

export type ParseResult = { ok: true; spec: StrategySpec } | { ok: false; error: ParseFailure }

function locate(text: string, message: string): { line: number | null; column: number | null } {
  const lineColumn = /line (\d+) column (\d+)/i.exec(message)
  if (lineColumn) return { line: Number(lineColumn[1]), column: Number(lineColumn[2]) }
  const position = /position (\d+)/i.exec(message)
  if (!position) return { line: null, column: null }
  const before = text.slice(0, Number(position[1]))
  const lines = before.split('\n')
  return { line: lines.length, column: (lines[lines.length - 1]?.length ?? 0) + 1 }
}

/** Parse the JSON view. A spec must be a JSON object; anything else is a parse failure with a position. */
export function parseSpecText(text: string): ParseResult {
  if (text.trim() === '') return { ok: false, error: { message: 'The document is empty. A strategy is a JSON object.', line: null, column: null } }
  let value: unknown
  try {
    value = JSON.parse(text)
  } catch (error) {
    const message = error instanceof Error ? error.message : 'The text is not valid JSON.'
    return { ok: false, error: { message, ...locate(text, message) } }
  }
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    return { ok: false, error: { message: 'A strategy must be a JSON object ({ … }).', line: 1, column: 1 } }
  }
  return { ok: true, spec: value as StrategySpec }
}

/* ---- Editor state: one spec, two representations ---- */

export interface EditorState {
  /** The last spec that parsed; the form view edits this. */
  spec: StrategySpec
  /** The JSON view's text. Equals `specToText(spec)` unless the user is in the middle of an invalid edit. */
  text: string
  parseError: ParseFailure | null
}

export type EditorAction =
  | { type: 'form'; update: (spec: StrategySpec) => StrategySpec }
  | { type: 'text'; text: string }
  | { type: 'replace'; spec: StrategySpec }
  | { type: 'format' }

export function initEditor(spec: StrategySpec): EditorState {
  return { spec, text: specToText(spec), parseError: null }
}

export function editorReducer(state: EditorState, action: EditorAction): EditorState {
  switch (action.type) {
    case 'form': {
      const spec = action.update(state.spec)
      return spec === state.spec ? state : initEditor(spec)
    }
    case 'replace':
      return initEditor(action.spec)
    case 'text': {
      const parsed = parseSpecText(action.text)
      // While the text does not parse, the form keeps showing the last spec that did.
      return parsed.ok ? { spec: parsed.spec, text: action.text, parseError: null } : { spec: state.spec, text: action.text, parseError: parsed.error }
    }
    case 'format':
      return state.parseError ? state : initEditor(state.spec)
  }
}

/** Order-insensitive comparison would hide a reordering the user made: compare the canonical text. */
export function sameSpec(a: StrategySpec, b: StrategySpec): boolean {
  return JSON.stringify(a) === JSON.stringify(b)
}

export interface SpecChange {
  path: string
  /** Undefined where the document does not have the value. */
  from: unknown
  to: unknown
}

/** What differs between two documents, value by value. A list counts as one value, and null as a missing one. */
export function specChanges(from: unknown, to: unknown, path = '$'): SpecChange[] {
  const isObject = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value)
  if (isObject(from) && isObject(to)) return [...new Set([...Object.keys(from), ...Object.keys(to)])].flatMap((key) => specChanges(from[key], to[key], `${path}.${key}`))
  return JSON.stringify(from ?? null) === JSON.stringify(to ?? null) ? [] : [{ path, from: from ?? undefined, to: to ?? undefined }]
}

/* ---- JSON paths ---- */

/** `$.signals.long_entry` → `['signals', 'long_entry']`; `$.universe[2]` → `['universe', '2']`. */
export function pathSegments(path: string): string[] {
  const segments: string[] = []
  const pattern = /\.([^.[\]]+)|\[(?:'([^']*)'|"([^"]*)"|(\d+))\]/g
  const rest = path.startsWith('$') ? path.slice(1) : `.${path}`
  for (let match = pattern.exec(rest); match; match = pattern.exec(rest)) {
    segments.push(match[1] ?? match[2] ?? match[3] ?? match[4] ?? '')
  }
  return segments
}

export function joinPath(...segments: readonly (string | number)[]): string {
  return segments.reduce<string>((path, segment) => `${path}.${segment}`, '$')
}

/** True when `issuePath` is `fieldPath` or lies below it. */
export function isAtOrBelow(issuePath: string, fieldPath: string): boolean {
  const issue = pathSegments(issuePath)
  const field = pathSegments(fieldPath)
  return field.length <= issue.length && field.every((segment, index) => issue[index] === segment)
}

/** Issues shown at a form field: those on the path itself and, unless `exact`, those below it. */
export function issuesAt(issues: readonly Issue[], path: string, exact = false): Issue[] {
  return issues.filter((issue) => (exact ? pathSegments(issue.path).join('\u0000') === pathSegments(path).join('\u0000') : isAtOrBelow(issue.path, path)))
}

/** The section of the form an issue belongs to, for the issue list. */
export function sectionOf(path: string): string {
  const [head] = pathSegments(path)
  switch (head) {
    case 'universe':
      return 'Universe'
    case 'params':
      return 'Parameters'
    case 'indicators':
    case 'plots':
      return 'Indicators'
    case 'signals':
      return 'Entry and exit rules'
    case 'rebalance':
      return 'Rebalance'
    case 'sizing':
      return 'Sizing'
    case 'risk':
      return 'Risk'
    default:
      return 'General'
  }
}

/** Readable form of a path: `$.signals.long_entry` → `signals › long_entry`. */
export function pathLabel(path: string): string {
  const segments = pathSegments(path)
  return segments.length === 0 ? 'strategy' : segments.join(' \u203A ')
}

/** Fields that hold a fraction and are shown and typed as a percentage. */
const FRACTION = /_pct$|^\$\.rebalance\.(max_weight|cash_buffer|drift_threshold|weights\.)/

/** A value of the document as a person reads it. */
export function valueText(path: string, value: unknown): string {
  if (typeof value === 'number') return FRACTION.test(path) ? formatPercent(value) : String(value)
  if (Array.isArray(value)) return value.join(', ')
  return typeof value === 'string' ? value : JSON.stringify(value)
}

export function countIssues(issues: readonly Issue[]): { errors: number; warnings: number } {
  const errors = issues.filter((issue) => issue.level === 'error').length
  return { errors, warnings: issues.length - errors }
}

/* ---- Immutable updates ---- */

type Dict<T> = Record<string, T>

/** Set a key of one block (`sizing`, `risk`, `signals`, `rebalance`); `undefined` removes the key. */
export function setIn<K extends 'sizing' | 'risk' | 'signals' | 'rebalance'>(spec: StrategySpec, block: K, key: string, value: unknown): StrategySpec {
  const current = { ...((spec[block] ?? {}) as Dict<unknown>) }
  if (value === undefined) delete current[key]
  else current[key] = value
  return { ...spec, [block]: current }
}

/** Rename a key of a dictionary keeping its position; returns the same object when the name is taken. */
export function renameKey<T>(dict: Dict<T>, from: string, to: string): Dict<T> {
  if (from === to || to === '' || to in dict) return dict
  return Object.fromEntries(Object.entries(dict).map(([key, value]) => [key === from ? to : key, value]))
}

export function removeKey<T>(dict: Dict<T>, key: string): Dict<T> {
  const copy = { ...dict }
  delete copy[key]
  return copy
}

/** A name that is not used yet: `base`, `base_2`, `base_3`, … */
export function freeName(taken: Iterable<string>, base: string): string {
  const names = new Set(taken)
  if (!names.has(base)) return base
  for (let index = 2; ; index += 1) if (!names.has(`${base}_${index}`)) return `${base}_${index}`
}

export const IDENTIFIER = /^[A-Za-z_][A-Za-z0-9_]*$/

export function indicatorExpr(value: string | IndicatorDef | undefined): string {
  return typeof value === 'string' ? value : (value?.expr ?? '')
}

export function indicatorSymbol(value: string | IndicatorDef | undefined): string {
  return typeof value === 'object' && value !== null ? (value.symbol ?? '') : ''
}

/** The string form when no fixed symbol is given, the object form otherwise. */
export function makeIndicator(expr: string, symbol: string): string | IndicatorDef {
  return symbol.trim() === '' ? expr : { symbol: symbol.trim().toUpperCase(), expr }
}

/** What the server takes for a symbol (`SYMBOL_PATTERN`). */
const SYMBOL = /^[A-Z0-9^][A-Z0-9.\-=^]{0,31}$/

export const isSymbol = (text: string): boolean => SYMBOL.test(text)

/** A typed symbol in the spelling of the server: `BRK/B` is `BRK.B`, `BTC/USD` is `BTC-USD`. */
export function cleanSymbol(text: string): string {
  return text.trim().toUpperCase().replace(/\/(?=USD[TC]?$)/, '-').replace('/', '.')
}

export function addSymbol(universe: readonly string[], symbol: string): string[] {
  const clean = cleanSymbol(symbol)
  return clean === '' || universe.includes(clean) ? [...universe] : [...universe, clean]
}

/** Whether the rules open short positions, which an account has to allow. */
export function sellsShort(spec: StrategySpec | null): boolean {
  return spec?.mode !== 'rebalance' && Boolean(spec?.signals?.short_entry)
}

/** Parameters that declare a complete search range, for the optimizer form. */
export function searchRanges(params: Dict<ParamSpec> | undefined): Dict<{ min: number; max: number; step: number }> {
  const ranges: Dict<{ min: number; max: number; step: number }> = {}
  for (const [name, param] of Object.entries(params ?? {})) {
    if (typeof param?.min === 'number' && typeof param.max === 'number' && typeof param.step === 'number' && param.step > 0 && param.max > param.min) {
      ranges[name] = { min: param.min, max: param.max, step: param.step }
    }
  }
  return ranges
}

/* ---- Expression completion ---- */

export interface Suggestion {
  name: string
  kind: 'function' | 'field' | 'parameter' | 'indicator' | 'keyword'
  /** Text inserted in place of the typed prefix. */
  insert: string
  signature: string
  description: string
}

const KEYWORDS: Suggestion[] = ['and', 'or', 'not', 'True', 'False'].map((name) => ({ name, kind: 'keyword', insert: name, signature: name, description: name === 'True' || name === 'False' ? 'Boolean literal.' : 'Logical operator.' }))

/** Everything that can be named in an expression of this spec: the catalogue plus its parameters and indicators. */
export function buildSuggestions(language: Language | undefined, spec: StrategySpec): Suggestion[] {
  const names: Suggestion[] = []
  for (const [name, param] of Object.entries(spec.params ?? {})) names.push({ name, kind: 'parameter', insert: name, signature: name, description: param?.description || `Parameter (${param?.value ?? '?'})` })
  for (const [name, value] of Object.entries(spec.indicators ?? {})) names.push({ name, kind: 'indicator', insert: name, signature: name, description: indicatorExpr(value) })
  for (const field of language?.fields ?? []) names.push({ name: field.name, kind: 'field', insert: field.name, signature: field.name, description: field.description })
  for (const fn of language?.functions ?? []) names.push({ name: fn.name, kind: 'function', insert: `${fn.name}(`, signature: fn.signature, description: fn.description })
  return [...names, ...KEYWORDS]
}

/** The identifier being typed at the caret: `sma(close, fa|` → `{ start: 11, prefix: 'fa' }`. */
export function wordAt(text: string, caret: number): { start: number; prefix: string } {
  let start = caret
  while (start > 0 && /[A-Za-z0-9_]/.test(text[start - 1] ?? '')) start -= 1
  const prefix = text.slice(start, caret)
  return /^[A-Za-z_]/.test(prefix) ? { start, prefix } : { start: caret, prefix: '' }
}

export function matchSuggestions(all: readonly Suggestion[], prefix: string, limit = 8): Suggestion[] {
  if (prefix === '') return []
  const lower = prefix.toLowerCase()
  const starts = all.filter((item) => item.name.toLowerCase().startsWith(lower) && item.name !== prefix)
  const contains = all.filter((item) => !item.name.toLowerCase().startsWith(lower) && item.name.toLowerCase().includes(lower))
  return [...starts, ...contains].slice(0, limit)
}

export function applySuggestion(text: string, caret: number, suggestion: Suggestion): { text: string; caret: number } {
  const { start } = wordAt(text, caret)
  const next = text.slice(0, start) + suggestion.insert + text.slice(caret)
  return { text: next, caret: start + suggestion.insert.length }
}
