import type { ReactNode } from 'react'

import { cn } from '@/lib/cn'
import { usePageTitle } from '@/lib/hooks/usePageTitle'

export interface PageHeaderProps {
  title: ReactNode
  /** The title for the browser tab: where `title` is more than text, or does not say what kind of thing it names. */
  name?: string
  description?: ReactNode
  /** Buttons on the right. */
  actions?: ReactNode
  /** Small line above the title (a back link, a breadcrumb). */
  eyebrow?: ReactNode
  className?: string
}

/** The heading of a page: one `h1`, which names the browser tab as well, an optional description and the page's main actions. */
export function PageHeader({ title, name, description, actions, eyebrow, className }: PageHeaderProps) {
  usePageTitle('page', name ?? (typeof title === 'string' ? title : undefined))
  return (
    <header className={cn('mb-5 flex flex-wrap items-start justify-between gap-x-6 gap-y-3', className)}>
      <div className="min-w-0">
        {eyebrow ? <div className="mb-1 text-xs text-muted">{eyebrow}</div> : null}
        <h1 className="text-xl leading-7 font-semibold text-fg">{title}</h1>
        {description ? <p className="mt-1 max-w-3xl text-sm text-muted">{description}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  )
}
