/** The report of a walk-forward analysis: verdict, joined out-of-sample curve, windows and parameter paths. */
import { Fragment, useMemo, type ReactNode } from 'react'

import { TimeSeriesChart } from '@/charts'
import { counted, formatDate, formatDecimal, formatNumber, formatPercent, shortHistoryReason } from '@/lib/format'
import { Badge, Button, Callout, Card, Change, DataTable, NotGiven, StatTile, type Column } from '@/ui'

import { DrawdownSection } from '../backtests/ResultSections'
import { equitySeries } from '../backtests/result'
import { againstLuck, TriesCard, type Tries } from '../backtests/TriesCard'
import { paramsLabel } from './search'
import { isPercentObjective, objectiveLabel, type OptimizationSummary, type WalkForwardFigures, type WalkForwardReport, type WalkForwardWindow } from './types'
import { movementOf, parameterSteps, verdictOf } from './walkForward'

const count = (value: number) => formatNumber(value, { decimals: 0 })
const ratio = (value: number | null) => (value === null ? '—' : formatNumber(value, { decimals: 2 }))
const share = (value: number | null) => (value === null ? '—' : formatPercent(value, { decimals: 0 }))

function Tiles({ figures }: { figures: WalkForwardFigures }) {
  const { efficiency, in_sample_annual_return: trained, out_of_sample_annual_return: tested } = figures
  const noYear = 'Too few unseen sessions to project a yearly return'
  const noEfficiency = trained === null ? 'No parameter set could be chosen' : trained <= 0 ? 'There was no gain in training to compare with' : noYear
  return (
    <section aria-label="Key figures" className="grid grid-cols-2 gap-3 page-md:grid-cols-4">
      <StatTile label="Walk-forward efficiency" value={efficiency === null ? <NotGiven reason={noEfficiency} /> : share(efficiency)} hint="Yearly return on unseen data divided by the yearly return in training. Above 50% is a good sign." />
      <StatTile
        label="Return a year, unseen data"
        value={tested === null ? <NotGiven reason={noYear} /> : <Change value={tested} kind="percent" />}
        delta={<Change value={trained} kind="percent" noArrow />}
        deltaLabel="in training"
      />
      <StatTile label="Total return, unseen data" value={<Change value={figures.total_return} kind="percent" />} delta={figures.benchmark_return === null ? undefined : <Change value={figures.benchmark_return} kind="percent" noArrow />} deltaLabel={figures.benchmark_return === null ? undefined : 'benchmark'} />
      <StatTile label="Stability of the parameters" value={share(figures.stability)} hint="100%: the same choice every time. 0%: from one end of the range to the other each time." />
      <StatTile label="Sharpe ratio" value={ratio(figures.sharpe)} />
      <StatTile label="Max drawdown" value={<Change value={figures.max_drawdown} kind="percent" noArrow />} />
      <StatTile label="Closed trades" value={count(figures.trades)} />
      <StatTile label="Windows" value={count(figures.windows)} hint={`${count(figures.train_bars)} sessions of training${figures.anchored ? ' or more (anchored)' : ''}, ${count(figures.test_bars)} of testing`} />
    </section>
  )
}

/** Two dates that wrap between them, never inside one. */
function Period({ start, end }: { start: string; end: string }) {
  return (
    <span className="tnum">
      <span className="whitespace-nowrap">{formatDate(start)}</span> to <span className="whitespace-nowrap">{formatDate(end)}</span>
    </span>
  )
}

/** A column title on two lines: the table has ten columns. */
function Heading({ name, part }: { name: string; part: 'training' | 'test' }) {
  return (
    <>
      {name},<br />
      {part}
    </>
  )
}

function WindowParameters({ window }: { window: WalkForwardWindow }) {
  if (window.params === null) return <Badge title="No parameter set had been found yet: the account stayed in cash.">In cash</Badge>
  return (
    <>
      <span className="font-mono text-xs">
        {Object.entries(window.params).map(([name, value], index) => (
          <Fragment key={name}>
            {index > 0 ? ', ' : null}
            <span className="whitespace-nowrap">{paramsLabel({ [name]: value })}</span>
          </Fragment>
        ))}
      </span>
      {window.chosen ? null : (
        <Badge className="ml-2" title="No parameter set made enough trades in this training part: the choice of the window before stayed in force.">
          Kept
        </Badge>
      )}
    </>
  )
}

/** Objectives that need a minimum number of daily returns. */
const RETURN_RATIOS = new Set(['sharpe', 'sortino', 'calmar', 'cagr'])

export function WindowsTable({ windows, objective }: { windows: readonly WalkForwardWindow[]; objective: string | undefined }) {
  const percent = isPercentObjective(objective)
  const objectiveText = (value: number | null, sessions: number) => (value === null ? <NotGiven reason={RETURN_RATIOS.has(objective ?? 'sharpe') ? shortHistoryReason(sessions) : null} /> : percent ? formatPercent(value, { sign: 'always' }) : formatNumber(value, { decimals: 2 }))
  const name = objectiveLabel(objective)
  const columns: Column<WalkForwardWindow>[] = [
    { id: 'number', header: 'Window', hideBelow: 'md', cell: (_window, index) => <span className="tnum">{index + 1}</span> },
    {
      id: 'training',
      header: 'Training part',
      hideBelow: 'lg',
      cell: (window) => (
        <span className="text-xs text-muted">
          <Period start={window.train_start} end={window.train_end} />
        </span>
      ),
    },
    {
      id: 'test',
      header: 'Test part',
      cell: (window) => (
        <span className="text-xs">
          <Period start={window.test_start} end={window.test_end} />
          {window.partial ? (
            <Badge className="ml-2" title={`The data ends here: only ${counted(window.test_bars, 'session')}.`}>
              Shorter
            </Badge>
          ) : null}
        </span>
      ),
    },
    { id: 'params', header: 'Parameters', cell: (window) => <WindowParameters window={window} /> },
    { id: 'in-objective', header: <Heading name={name} part="training" />, headerLabel: `${name}, training`, align: 'right', hideBelow: 'lg', cell: (window) => objectiveText(window.in_sample_objective, window.train_bars) },
    { id: 'out-objective', header: <Heading name={name} part="test" />, headerLabel: `${name}, test`, align: 'right', hideBelow: 'lg', cell: (window) => objectiveText(window.out_of_sample_objective, window.test_bars) },
    { id: 'in-return', header: <Heading name="Return" part="training" />, headerLabel: 'Return, training', align: 'right', hideBelow: 'md', cell: (window) => <Change value={window.in_sample?.total_return} kind="percent" /> },
    { id: 'out-return', header: <Heading name="Return" part="test" />, headerLabel: 'Return, test', align: 'right', cell: (window) => <Change value={window.out_of_sample.total_return} kind="percent" /> },
    { id: 'benchmark', header: <Heading name="Benchmark" part="test" />, headerLabel: 'Benchmark, test', align: 'right', hideBelow: 'xl', cell: (window) => <Change value={window.benchmark_return} kind="percent" /> },
    { id: 'trades', header: <Heading name="Trades" part="test" />, headerLabel: 'Trades, test', align: 'right', hideBelow: 'md', cell: (window) => count(window.out_of_sample.trades) },
  ]
  return <DataTable caption="Windows of the walk-forward analysis" columns={columns} rows={windows} rowKey={(window) => window.test_start} dense />
}

function ParameterPaths({ report }: { report: WalkForwardReport }) {
  return (
    <section aria-label="Path of each parameter" className="grid gap-4 page-lg:grid-cols-2">
      {report.parameters.map((parameter) => (
        <TimeSeriesChart
          key={parameter.name}
          title={`Path of ${parameter.name}`}
          description={`${movementOf(parameter)} A steady line means the best value depends little on the period; a jumping one that it follows chance.`}
          series={[{ id: parameter.name, name: parameter.name, data: parameterSteps(report.curve.t, report.windows, parameter.name) }]}
          formatValue={(value) => formatDecimal(value, { maxDecimals: 4 })}
          height={180}
        />
      ))}
    </section>
  )
}

export interface WalkForwardResultProps {
  summary: OptimizationSummary & { walk_forward: WalkForwardFigures }
  report: WalkForwardReport
  benchmark: string | null
  tries?: Tries | null
  /** Apply the parameters of the last window; absent when it found none. */
  onApplyBest?: () => void
  /** The search of the last window in detail. */
  children?: ReactNode
}

export function WalkForwardResult({ summary, report, benchmark, tries, onApplyBest, children }: WalkForwardResultProps) {
  const figures = summary.walk_forward
  const verdict = verdictOf(figures, againstLuck(tries))
  const warnings = summary.warnings ?? []
  const series = useMemo(() => equitySeries({ ...report.curve, benchmark: report.curve.benchmark ?? undefined }, benchmark), [report.curve, benchmark])
  return (
    <div className="flex flex-col gap-4">
      <Callout tone={verdict.tone} title={verdict.title}>
        {verdict.text}
      </Callout>
      <Tiles figures={figures} />
      <TriesCard tries={tries} kind="walk_forward" />
      {warnings.length > 0 ? (
        <Callout tone="warning" title={warnings.length === 1 ? 'One remark on the reliability of this result' : `${warnings.length} remarks on the reliability of this result`}>
          <ul className="mt-1 list-disc space-y-1 pl-4" aria-label="Optimization warnings">
            {warnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        </Callout>
      ) : null}
      <TimeSeriesChart
        title="Unseen data only: the joined test parts"
        description="One account over all test parts, each traded with parameters chosen before it began. Open positions are carried from one part to the next. Both lines start at 100."
        series={series}
        baseline={100}
        formatValue={(value) => formatNumber(value, { decimals: 1 })}
        height={300}
      />
      <DrawdownSection equity={{ ...report.curve, benchmark: undefined }} />
      <Card title="Windows" description="In each window the search saw the training part only; its best set then traded the test part. Good training figures are expected, because the best of many sets was picked: the test columns are the ones that count." flush>
        <WindowsTable windows={report.windows} objective={summary.objective} />
      </Card>
      <ParameterPaths report={report} />
      <Card
        title="Parameters to use now"
        description="The analysis judges the method of searching again and again, not one parameter set. The set of the last window is the most recent choice; whoever trades like this searches again after every test part."
        actions={
          onApplyBest ? (
            <Button variant="primary" onClick={onApplyBest}>
              Apply the last window’s parameters
            </Button>
          ) : null
        }
      >
        <p className="text-sm text-fg">{summary.best_params ? <span className="font-mono">{paramsLabel(summary.best_params)}</span> : 'The last window found no usable parameter set.'}</p>
      </Card>
      {children}
    </div>
  )
}
