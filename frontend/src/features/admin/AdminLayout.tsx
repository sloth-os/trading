import { Suspense } from 'react'
import { Outlet } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { SectionNav } from '@/app/shell/SectionNav'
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
      <SectionNav titled aria-label="Administration sections" links={TABS} />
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
