import { Link, useLocation } from 'react-router'

import { usePageTitle } from '@/lib/hooks/usePageTitle'
import { buttonClasses, EmptyState, SearchIcon } from '@/ui'

/** Shown for an address no feature owns. `bare` adds page chrome when it is rendered outside the shell. */
export function NotFoundPage({ bare = false }: { bare?: boolean }) {
  const location = useLocation()
  usePageTitle('page', 'Page not found')
  const content = (
    <EmptyState
      icon={<SearchIcon size={28} />}
      title="Page not found"
      description={
        <>
          Nothing lives at <code className="font-mono break-all">{location.pathname}</code>. The link may be old, or the page may belong to a part of the application this server does not run.
        </>
      }
      action={
        <Link to="/" className={buttonClasses('primary')}>
          Go to the start page
        </Link>
      }
    />
  )
  if (!bare) return content
  return <main className="flex min-h-dvh items-center justify-center bg-bg p-6">{content}</main>
}
