import { useEffect, useRef, type ReactNode } from 'react'
import { NavLink, useLocation } from 'react-router'

import { cn } from '@/lib/cn'

export interface SectionLink {
  to: string
  label: ReactNode
  /** Mark it as current only on exactly this path. */
  end?: boolean
}

export interface SectionNavProps {
  'aria-label': string
  links: readonly SectionLink[]
  className?: string
}

/** The tab bar of an area of several pages. Where it is wider than the screen it scrolls, with the current page in view. */
export function SectionNav({ links, className, ...rest }: SectionNavProps) {
  const nav = useRef<HTMLElement>(null)
  const { pathname } = useLocation()
  useEffect(() => {
    const bar = nav.current
    const current = bar?.querySelector<HTMLElement>('[aria-current=page]')
    if (!bar || !current) return
    const [outer, inner] = [bar.getBoundingClientRect(), current.getBoundingClientRect()]
    if (inner.left < outer.left) bar.scrollLeft += inner.left - outer.left
    else if (inner.right > outer.right) bar.scrollLeft += inner.right - outer.right
  }, [pathname])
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
