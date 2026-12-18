import { NavLink } from 'react-router'

import { cn } from '@/lib/cn'
import { useSession } from '@/lib/session'

import type { NavEntry } from '../feature'

export interface SidebarNavProps {
  entries: readonly NavEntry[]
  /** `rail`: icons with labels from the large breakpoint up. `full`: always labelled (the drawer). */
  variant: 'rail' | 'full'
  onNavigate?: () => void
}

/** The primary navigation. Entries come from the feature registry; admin entries need the admin role. */
export function SidebarNav({ entries, variant, onNavigate }: SidebarNavProps) {
  const { isAdmin } = useSession()
  const visible = entries.filter((entry) => !entry.admin || isAdmin)
  return (
    <nav aria-label="Main">
      <ul className="flex flex-col gap-0.5 p-2">
        {visible.map((entry) => {
          const Icon = entry.icon
          return (
            <li key={entry.id}>
              <NavLink
                to={entry.to}
                onClick={onNavigate}
                title={variant === 'rail' ? entry.label : undefined}
                className={({ isActive }) =>
                  cn(
                    'flex h-9 items-center gap-2.5 rounded-md px-2.5 text-sm font-medium outline-offset-[-2px] transition-colors',
                    variant === 'rail' && 'justify-center lg:justify-start',
                    isActive ? 'bg-accent-soft text-accent-text' : 'text-muted hover:bg-surface-2 hover:text-fg',
                  )
                }
              >
                <Icon size={18} className="shrink-0" />
                <span className={cn('truncate', variant === 'rail' && 'sr-only lg:not-sr-only')}>{entry.label}</span>
              </NavLink>
            </li>
          )
        })}
      </ul>
    </nav>
  )
}
