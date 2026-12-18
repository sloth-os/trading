/** The tabs of the AI area and the page frame they share. */
import type { ReactNode } from 'react'
import { NavLink } from 'react-router'

import { cn } from '@/lib/cn'
import { Badge } from '@/ui'

import { useProposals } from './api'

const TABS = [
  { to: '/ai/copilot', label: 'Copilot' },
  { to: '/ai/analyst', label: 'Analyst' },
  { to: '/ai/agents', label: 'Trading agents' },
  { to: '/ai/proposals', label: 'Trade proposals' },
] as const

export function AiNav() {
  const pending = useProposals({ status: 'pending', limit: 50 })
  const count = pending.data?.items.length ?? 0
  return (
    <nav aria-label="AI sections" className="-mb-px flex gap-1 overflow-x-auto border-b border-line">
      {TABS.map((tab) => (
        <NavLink
          key={tab.to}
          to={tab.to}
          className={({ isActive }) => cn('flex h-9 items-center gap-1.5 border-b-2 px-3 text-sm font-medium whitespace-nowrap outline-offset-[-2px] transition-colors', isActive ? 'border-accent text-fg' : 'border-transparent text-muted hover:text-fg')}
        >
          {tab.label}
          {tab.to === '/ai/proposals' && count > 0 ? (
            <Badge tone="warning" aria-label={`${count} waiting`}>
              {count}
              {pending.data?.next_cursor ? '+' : ''}
            </Badge>
          ) : null}
        </NavLink>
      ))}
    </nav>
  )
}

/** Every page of the AI area: the tabs, then the page. */
export function AiPage({ children, fill = false }: { children: ReactNode; fill?: boolean }) {
  return (
    <div className={cn('flex flex-col gap-4', fill && 'min-h-0 flex-1')}>
      <AiNav />
      {children}
    </div>
  )
}
