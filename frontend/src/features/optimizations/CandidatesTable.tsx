/**
 * The top candidates of a search, in-sample beside out-of-sample. Parameters are chosen on the in-sample
 * part only; the out-of-sample columns show how each set did on data the search never saw.
 */
import { formatNumber, formatPercent } from '@/lib/format'
import { Badge, Button, Change, EmptyState, Table, TBody, Td, Th, THead, Tr } from '@/ui'

import { paramsLabel, weakerOutOfSample } from './search'
import { isPercentObjective, objectiveLabel, type SampleStats, type Trial } from './types'

export interface CandidatesTableProps {
  rows: readonly Trial[]
  objective: string | undefined
  /** The two periods as `[start, end]`, for the group headers. */
  inSample?: readonly [string, string] | null
  outOfSample?: readonly [string, string] | null
  benchmark?: { in_sample?: number | null; out_of_sample?: number | null } | null
  /** Apply the set at this rank (0 = best) to the strategy. */
  onApply?: (rank: number, trial: Trial) => void
}

const ratio = (value: number | null | undefined) => (typeof value === 'number' && Number.isFinite(value) ? formatNumber(value, { decimals: 2 }) : '—')

function SampleCells({ stats, lead }: { stats: SampleStats | null | undefined; lead?: boolean }) {
  const border = lead ? 'border-l border-line' : undefined
  if (!stats) {
    return (
      <Td colSpan={4} className={border}>
        <span className="text-muted">Not evaluated</span>
      </Td>
    )
  }
  return (
    <>
      <Td align="right" className={border}>
        <Change value={stats.total_return} kind="percent" />
      </Td>
      <Td align="right">{ratio(stats.sharpe)}</Td>
      <Td align="right">
        <Change value={stats.max_drawdown} kind="percent" noArrow />
      </Td>
      <Td align="right">{typeof stats.trades === 'number' ? formatNumber(stats.trades, { decimals: 0 }) : '—'}</Td>
    </>
  )
}

const period = (range: readonly [string, string] | null | undefined) => (range ? `${range[0]} to ${range[1]}` : '')

export function CandidatesTable({ rows, objective, inSample, outOfSample, benchmark, onApply }: CandidatesTableProps) {
  if (rows.length === 0) return <EmptyState compact title="No candidate" description="No parameter set made enough trades to be ranked. Lower the minimum number of trades or widen the period." />
  const objectiveText = (value: number | null) => (value === null ? '—' : isPercentObjective(objective) ? formatPercent(value, { sign: 'always' }) : formatNumber(value, { decimals: 2 }))
  // Sharpe and total return already have a column in each sample: a separate objective column would repeat it.
  const showObjective = objective !== 'sharpe' && objective !== 'total_return'
  const hasBenchmark = typeof benchmark?.in_sample === 'number' || typeof benchmark?.out_of_sample === 'number'
  return (
    <Table>
      <caption className="sr-only">In-sample and out-of-sample results of the top candidates</caption>
      <THead>
        <Tr>
          <Th rowSpan={2} scope="col">
            Rank
          </Th>
          <Th rowSpan={2} scope="col">
            Parameters
          </Th>
          {showObjective ? (
            <Th rowSpan={2} scope="col" align="right">
              {objectiveLabel(objective)} (in sample)
            </Th>
          ) : null}
          <Th colSpan={4} scope="colgroup" align="center" className="border-l border-line">
            In sample <span className="font-normal text-subtle">{period(inSample)}</span>
          </Th>
          <Th colSpan={4} scope="colgroup" align="center" className="border-l border-line">
            Out of sample <span className="font-normal text-subtle">{period(outOfSample)}</span>
          </Th>
          {onApply ? (
            <Th rowSpan={2} scope="col">
              <span className="sr-only">Actions</span>
            </Th>
          ) : null}
        </Tr>
        <Tr>
          {['in', 'out'].map((part) => (
            <SampleHeaders key={part} />
          ))}
        </Tr>
      </THead>
      <TBody>
        {rows.map((trial, index) => (
          <Tr key={index}>
            <Td>
              <span className="tnum">{index + 1}</span>
              {index === 0 ? (
                <Badge tone="success" className="ml-2">
                  Best
                </Badge>
              ) : null}
            </Td>
            <Td>
              <span className="font-mono text-xs">{paramsLabel(trial.params)}</span>
              {weakerOutOfSample(trial) ? (
                <Badge tone="warning" icon className="ml-2">
                  Weaker out of sample
                </Badge>
              ) : null}
              {!trial.eligible ? <Badge className="ml-2">Too few trades</Badge> : null}
            </Td>
            {showObjective ? <Td align="right">{objectiveText(trial.objective)}</Td> : null}
            <SampleCells stats={trial.in_sample} lead />
            <SampleCells stats={trial.out_of_sample} lead />
            {onApply ? (
              <Td align="right">
                <Button size="sm" onClick={() => onApply(index, trial)} aria-label={`Apply ${paramsLabel(trial.params)}`}>
                  Apply
                </Button>
              </Td>
            ) : null}
          </Tr>
        ))}
        {hasBenchmark ? (
          <Tr>
            <Td colSpan={showObjective ? 3 : 2} className="text-muted">
              Benchmark, bought and held
            </Td>
            <Td align="right" className="border-l border-line">
              <Change value={benchmark?.in_sample} kind="percent" />
            </Td>
            <Td colSpan={3} />
            <Td align="right" className="border-l border-line">
              <Change value={benchmark?.out_of_sample} kind="percent" />
            </Td>
            <Td colSpan={onApply ? 4 : 3} />
          </Tr>
        ) : null}
      </TBody>
    </Table>
  )
}

function SampleHeaders() {
  return (
    <>
      <Th scope="col" align="right" className="border-l border-line">
        Return
      </Th>
      <Th scope="col" align="right">
        Sharpe
      </Th>
      <Th scope="col" align="right">
        Max drawdown
      </Th>
      <Th scope="col" align="right">
        Trades
      </Th>
    </>
  )
}
