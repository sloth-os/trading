import { NavLink, Outlet } from 'react-router'

import { cn } from '@/lib/cn'
import { EmptyState, PageHeader } from '@/ui'

import type { SettingsSection } from '../feature'

/** The settings area: one tab per section registered by the features. */
export function SettingsLayout({ sections }: { sections: readonly SettingsSection[] }) {
  return (
    <div className="flex flex-col gap-4">
      <PageHeader title="Settings" description="Your profile, appearance, security and access for scripts." />
      {sections.length === 0 ? (
        <EmptyState title="No settings available" />
      ) : (
        <>
          <nav aria-label="Settings sections" className="-mb-px flex gap-1 overflow-x-auto border-b border-line">
            {sections.map((section) => (
              <NavLink
                key={section.id}
                to={section.path}
                className={({ isActive }) =>
                  cn(
                    'flex h-9 items-center border-b-2 px-3 text-sm font-medium whitespace-nowrap outline-offset-[-2px] transition-colors',
                    isActive ? 'border-accent text-fg' : 'border-transparent text-muted hover:text-fg',
                  )
                }
              >
                {section.label}
              </NavLink>
            ))}
          </nav>
          <Outlet />
        </>
      )}
    </div>
  )
}
