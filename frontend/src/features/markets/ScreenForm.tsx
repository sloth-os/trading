/** The screen's question: which symbols, which condition, which order and which extra columns. */
import type { FormEvent } from 'react'

import { Button, Card, CloseIcon, Field, IconButton, Input, PlayIcon, PlusIcon, SegmentedControl, Select, Textarea, keepPlace } from '@/ui'

import { ExpressionInput } from '../strategies/ExpressionInput'
import type { Watchlist } from '../trade/types'
import { LIMITS, MAX_COLUMNS, PRESET_LABELS, screenProblem, watchlistId, type Screen, type ScreenColumn, type ScreenExpression, type ScreenPreset } from './screen'

/** The server's message about an expression, as long as the field still holds the text it is about. */
function expressionError(reports: readonly ScreenExpression[], role: ScreenExpression['role'], expr: string, index = 0): string | undefined {
  const report = reports.filter((item) => item.role === role)[index]
  if (!report || report.ok || report.expr !== expr.trim()) return undefined
  const message = report.error?.message ?? 'This expression could not be evaluated.'
  return typeof report.error?.position === 'number' ? `${message} (at character ${report.error.position + 1})` : message
}

export interface ScreenFormProps {
  screen: Screen
  onChange: (next: Screen) => void
  onRun: () => void
  running: boolean
  disabled: boolean
  watchlists: readonly Watchlist[]
  /** Synthetic worlds know only the generated instruments. */
  synthetic: boolean
  reports: readonly ScreenExpression[]
}

export function ScreenForm({ screen, onChange, onRun, running, disabled, watchlists, synthetic, reports }: ScreenFormProps) {
  const set = (changes: Partial<Screen>) => onChange({ ...screen, ...changes })
  const setColumn = (index: number, changes: Partial<ScreenColumn>) => set({ columns: screen.columns.map((column, at) => (at === index ? { ...column, ...changes } : column)) })
  const problem = screenProblem(screen)

  const presets = (Object.keys(PRESET_LABELS) as ScreenPreset[]).filter((preset) => preset === screen.universe || !(synthetic ? preset === 'sector_funds' : preset === 'synthetic'))
  const chosenList = watchlistId(screen.universe)
  const universes: { value: Screen['universe']; label: string }[] = [
    ...presets.map((preset) => ({ value: preset, label: PRESET_LABELS[preset] })),
    ...watchlists.map((list) => ({ value: `watchlist:${list.id}` as const, label: `Watchlist: ${list.name}` })),
    // Keeps an address with a deleted (or not yet loaded) list readable; the server says what is wrong with it.
    ...(chosenList !== null && !watchlists.some((list) => list.id === chosenList) ? [{ value: screen.universe, label: `Watchlist ${chosenList}` }] : []),
    { value: 'symbols', label: 'Symbols I enter' },
  ]

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!problem && !disabled) onRun()
  }

  return (
    <Card title="Screen">
      <form aria-label="Screen" onSubmit={submit} className="flex flex-col gap-4">
        <div className="grid gap-4 md:grid-cols-[16rem_minmax(0,1fr)]">
          <Field label="Universe">
            <Select value={screen.universe} onValueChange={(universe) => set({ universe })} options={universes} />
          </Field>
          {screen.universe === 'symbols' ? (
            <Field label="Symbols" hint="Separated by commas or spaces, at most 200." error={problem?.field === 'symbols' && screen.symbols.trim() ? problem.message : undefined}>
              <Textarea rows={2} value={screen.symbols} onChange={(event) => set({ symbols: event.target.value })} placeholder={synthetic ? 'SYN-ALFA, SYN-INDEX' : 'AAPL, MSFT, SPY'} spellCheck={false} />
            </Field>
          ) : null}
        </div>
        <Field label="Filter" labelAside="optional" hint="A condition on the last completed daily bar. Only symbols for which it holds are shown." error={expressionError(reports, 'filter', screen.filter)}>
          <ExpressionInput value={screen.filter} onValueChange={(filter) => set({ filter })} maxLength={2000} placeholder="close > sma(close, 200)" />
        </Field>
        <div className="grid items-start gap-4 md:grid-cols-[minmax(0,1fr)_auto_7rem]">
          <Field label="Rank by" labelAside="optional" hint="A number to order the symbols by." error={expressionError(reports, 'rank', screen.rank)}>
            <ExpressionInput value={screen.rank} onValueChange={(rank) => set({ rank })} maxLength={2000} placeholder="roc(close, 126)" />
          </Field>
          <Field label="Order">
            <SegmentedControl
              aria-label="Order"
              value={screen.direction}
              onValueChange={(direction) => set({ direction })}
              options={[
                { value: 'desc', label: 'Highest first' },
                { value: 'asc', label: 'Lowest first' },
              ]}
            />
          </Field>
          <Field label="Rows">
            <Select value={String(screen.limit)} onValueChange={(value) => set({ limit: Number(value) })} options={LIMITS.map((limit) => ({ value: String(limit), label: `${limit}` }))} />
          </Field>
        </div>
        {screen.columns.length > 0 ? (
          <fieldset className="flex flex-col gap-2">
            <legend className="mb-1 text-xs font-medium text-muted">Extra columns</legend>
            {screen.columns.map((column, index) => (
              <div key={index} className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-2 md:grid-cols-[14rem_minmax(0,1fr)_auto]">
                <Field label={`Heading of column ${index + 1}`} hideLabel className="col-span-2 md:col-span-1">
                  <Input value={column.label} onChange={(event) => setColumn(index, { label: event.target.value })} maxLength={40} placeholder="Heading" />
                </Field>
                <Field label={`Expression of column ${index + 1}`} hideLabel error={expressionError(reports, 'column', column.expr, index)}>
                  <ExpressionInput value={column.expr} onValueChange={(expr) => setColumn(index, { expr })} maxLength={2000} placeholder="rsi(close, 14)" />
                </Field>
                <IconButton ref={keepPlace} label={`Remove column ${index + 1}`} icon={<CloseIcon size={14} />} onClick={() => set({ columns: screen.columns.filter((_, at) => at !== index) })} />
              </div>
            ))}
          </fieldset>
        ) : null}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <Button type="submit" variant="primary" leftIcon={<PlayIcon size={14} />} loading={running} disabled={disabled || problem !== null}>
            Run screen
          </Button>
          <Button leftIcon={<PlusIcon size={14} />} disabled={screen.columns.length >= MAX_COLUMNS} onClick={() => set({ columns: [...screen.columns, { label: '', expr: '' }] })}>
            Add a column
          </Button>
          {problem ? <span className="text-xs text-muted">{problem.message}</span> : null}
        </div>
      </form>
    </Card>
  )
}
