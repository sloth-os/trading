/** The frame of the simulator area: heading and section navigation. */
import { NavLink, Outlet } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { cn } from '@/lib/cn'
import { PageHeader } from '@/ui'

const SECTIONS = [
  { to: 'accounts', label: 'Accounts' },
  { to: 'worlds', label: 'Worlds' },
  { to: 'performance', label: 'Performance' },
  { to: 'leaderboard', label: 'Leaderboard' },
]

export function SimulatorLayout() {
  const { accountId, worldId } = useSelection()
  useProvidePageContext({ page: 'Simulator', accountId: accountId ?? undefined, worldId: worldId ?? undefined })
  return (
    <>
      <PageHeader title="Simulator" description="Paper accounts, the worlds they live in, their performance and the leaderboard. All money is simulated." className="mb-3" />
      <nav aria-label="Simulator sections" className="mb-4 flex gap-1 overflow-x-auto border-b border-line">
        {SECTIONS.map((section) => (
          <NavLink
            key={section.to}
            to={section.to}
            className={({ isActive }) => cn('-mb-px flex h-9 items-center border-b-2 px-3 text-sm font-medium whitespace-nowrap transition-colors', isActive ? 'border-accent text-fg' : 'border-transparent text-muted hover:text-fg')}
          >
            {section.label}
          </NavLink>
        ))}
      </nav>
      <Outlet />
    </>
  )
}
