/** The tabs of the AI area and the page frame they share. */
import type { ReactNode } from 'react'

import { SectionNav } from '@/app/shell/SectionNav'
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
  const links = TABS.map((tab) =>
    tab.to === '/ai/proposals' && count > 0
      ? {
          to: tab.to,
          label: (
            <>
              {tab.label}
              <Badge tone="warning" aria-label={`${count} waiting`}>
                {count}
                {pending.data?.next_cursor ? '+' : ''}
              </Badge>
            </>
          ),
        }
      : tab,
  )
  return <SectionNav aria-label="AI sections" links={links} />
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
