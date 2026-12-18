import { Suspense } from 'react'
import { NavLink, Outlet } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { cn } from '@/lib/cn'
import { PageHeader, Spinner } from '@/ui'

const TABS = [
  { to: '/admin', label: 'Overview', end: true },
  { to: '/admin/users', label: 'Users' },
  { to: '/admin/invites', label: 'Invites' },
  { to: '/admin/settings', label: 'Registration and limits' },
  { to: '/admin/providers', label: 'Model providers' },
  { to: '/admin/market-data', label: 'Market data' },
  { to: '/admin/jobs', label: 'Jobs' },
  { to: '/admin/audit', label: 'Audit log' },
] as const

/** The administration area: one tab per concern. Only administrators reach it. */
export function AdminLayout() {
  useProvidePageContext({ page: 'Administration' })
  return (
    <div className="flex flex-col gap-4">
      <PageHeader title="Administration" description="Users, access, shared model providers and the health of this server." />
      <nav aria-label="Administration sections" className="-mb-px flex gap-1 overflow-x-auto border-b border-line">
        {TABS.map((tab) => (
          <NavLink key={tab.to} to={tab.to} end={'end' in tab} className={({ isActive }) => cn('flex h-9 items-center border-b-2 px-3 text-sm font-medium whitespace-nowrap outline-offset-[-2px] transition-colors', isActive ? 'border-accent text-fg' : 'border-transparent text-muted hover:text-fg')}>
            {tab.label}
          </NavLink>
        ))}
      </nav>
      <Suspense
        fallback={
          <p className="flex items-center gap-2 py-8 text-sm text-muted" role="status">
            <Spinner size={16} /> Loading…
          </p>
        }
      >
        <Outlet />
      </Suspense>
    </div>
  )
}
