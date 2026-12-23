import { useRef, type ReactNode } from 'react'
import { NavLink, resolvePath, useLocation, useResolvedPath } from 'react-router'

import { cn } from '@/lib/cn'
import { useCurrentInView } from '@/lib/hooks/useCurrentInView'
import { usePageTitle } from '@/lib/hooks/usePageTitle'

export interface SectionLink {
  to: string
  label: ReactNode
  /** Mark it as current only on exactly this path. */
  end?: boolean
}

export interface SectionNavProps {
  'aria-label': string
  links: readonly SectionLink[]
  /** The heading above names the whole area: the open tab names the browser tab, too. */
  titled?: boolean
  className?: string
}

/** The tab bar of an area of several pages. Where it is wider than the screen it scrolls, with the current page in view. */
export function SectionNav({ links, titled = false, className, ...rest }: SectionNavProps) {
  const nav = useRef<HTMLElement>(null)
  const { pathname } = useLocation()
  useCurrentInView(nav, '[aria-current=page]', pathname)
  const area = useResolvedPath('.').pathname
  const open = links.find((link) => {
    const path = resolvePath(link.to, area).pathname
    return pathname === path || (!link.end && pathname.startsWith(`${path}/`))
  })
  usePageTitle('section', titled && typeof open?.label === 'string' ? open.label : undefined)
  return (
    <nav ref={nav} aria-label={rest['aria-label']} className={cn('-mb-px flex gap-1 overflow-x-auto border-b border-line', className)}>
      {links.map((link) => (
        <NavLink
          key={link.to}
          to={link.to}
          end={link.end}
          className={({ isActive }) =>
            cn(
              'flex h-9 items-center gap-1.5 border-b-2 px-3 text-sm font-medium whitespace-nowrap outline-offset-[-2px] transition-colors',
              isActive ? 'border-accent text-fg' : 'border-transparent text-muted hover:text-fg',
            )
          }
        >
          {link.label}
        </NavLink>
      ))}
    </nav>
  )
}
