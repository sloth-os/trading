/** The frame of the simulator area: heading and section navigation. */
import { Outlet } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { useSelection } from '@/app/selection'
import { SectionNav } from '@/app/shell/SectionNav'
import { PageHeader } from '@/ui'

const SECTIONS = [
  { to: 'accounts', label: 'Accounts' },
  { to: 'worlds', label: 'Worlds' },
  { to: 'competitions', label: 'Competitions' },
  { to: 'performance', label: 'Performance' },
  { to: 'leaderboard', label: 'Leaderboard' },
]

export function SimulatorLayout() {
  const { accountId, worldId } = useSelection()
  useProvidePageContext({ page: 'Simulator', accountId: accountId ?? undefined, worldId: worldId ?? undefined })
  return (
    <>
      <PageHeader title="Simulator" description="Paper accounts, the worlds they live in, competitions, performance and the leaderboard. All money is simulated." className="mb-3" />
      <SectionNav titled aria-label="Simulator sections" links={SECTIONS} className="mb-4" />
      <Outlet />
    </>
  )
}
