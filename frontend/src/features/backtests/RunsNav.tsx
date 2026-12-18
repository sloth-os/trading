/** The two kinds of runs under "Backtests": single backtests and parameter optimizations. */
import { NavLink } from 'react-router'

import { cn } from '@/lib/cn'

const LINKS = [
  { to: '/backtests', label: 'Backtests', end: true },
  { to: '/backtests/optimizations', label: 'Optimizations', end: false },
]

export function RunsNav() {
  return (
    <nav aria-label="Runs" className="mb-4 flex gap-1 border-b border-line">
      {LINKS.map((link) => (
        <NavLink
          key={link.to}
          to={link.to}
          end={link.end}
          className={({ isActive }) => cn('-mb-px flex h-9 items-center border-b-2 px-3 text-sm font-medium whitespace-nowrap transition-colors', isActive ? 'border-accent text-fg' : 'border-transparent text-muted hover:text-fg')}
        >
          {link.label}
        </NavLink>
      ))}
    </nav>
  )
}
