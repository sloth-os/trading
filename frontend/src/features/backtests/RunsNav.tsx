/** The two kinds of runs under "Backtests": single backtests and parameter optimizations. */
import { SectionNav } from '@/app/shell/SectionNav'

const LINKS = [
  { to: '/backtests', label: 'Backtests', end: true },
  { to: '/backtests/optimizations', label: 'Optimizations', end: false },
]

export function RunsNav() {
  return <SectionNav aria-label="Runs" links={LINKS} className="mb-4" />
}
