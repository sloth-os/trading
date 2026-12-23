/**
 * The signed-in frame: header (brand, symbol search, data labels, world and account, notifications, user),
 * sidebar navigation, the page, an optional docked side panel and the footer disclaimer.
 */
import { Suspense, useEffect, useRef, useState } from 'react'
import { Link, matchPath, Outlet, useLocation, useNavigate } from 'react-router'

import { NotificationBell } from '@/features/notifications'
import { cn } from '@/lib/cn'
import { useLocalSetting } from '@/lib/hooks/useLocalSetting'
import { useMediaQuery, WIDE_SCREEN } from '@/lib/hooks/useMediaQuery'
import { useSession } from '@/lib/session'
import { CloseIcon, Drawer, IconButton, LogoMark, MenuIcon, SkeletonText, SymbolInput } from '@/ui'

import { ErrorBoundary } from '../ErrorBoundary'
import type { Registry } from '../feature'
import { PageContextProvider } from '../pageContext'
import { SelectionProvider, useSelection } from '../selection'
import { DataModeBadges } from './DataModeBadges'
import { Footer } from './Footer'
import { ReplayBanner, WorldAccountSelectors } from './Selectors'
import { SidebarNav } from './Sidebar'
import { SourcesNotice } from './SourcesNotice'
import { UserMenu } from './UserMenu'

function HeaderSearch({ symbolPath }: { symbolPath: (symbol: string) => string }) {
  const [term, setTerm] = useState('')
  const navigate = useNavigate()
  const { worldId } = useSelection()
  return (
    <div role="search" className="min-w-0 flex-1 sm:min-w-24 sm:max-w-xs">
      <SymbolInput
        aria-label="Search symbols"
        placeholder="Search symbols"
        value={term}
        onValueChange={setTerm}
        worldId={worldId}
        clearOnSelect
        onSelect={(hit) => navigate(symbolPath(hit.symbol))}
      />
    </div>
  )
}

export function AppShell({ registry }: { registry: Registry }) {
  const { user } = useSession()
  const location = useLocation()
  const [navOpen, setNavOpen] = useState(false)
  const main = useRef<HTMLElement>(null)
  const wide = useMediaQuery(WIDE_SCREEN)
  // Beside the page the panel stays as the user left it. On a phone it covers the page, so it opens only on demand.
  const [docked, setDocked] = useLocalSetting<boolean>('sidePanel.open', false, { userId: user?.id })
  const [covering, setCovering] = useState(false)
  const [panelOpen, setPanelOpen] = wide ? [docked, setDocked] : [covering, setCovering]
  // The panel would only repeat its own full page (and cover it on a small screen).
  const panelPage = registry.sidePanel?.page
  const panel = panelPage && matchPath(`${panelPage}/*`, location.pathname) ? null : registry.sidePanel
  const Panel = panel?.component
  const PanelIcon = panel?.icon

  // After a navigation, start reading at the top of the new page, with nothing in front of it.
  const shown = useRef(location.pathname)
  useEffect(() => {
    main.current?.scrollTo?.({ top: 0 })
    setCovering(false)
    if (shown.current === location.pathname) return
    shown.current = location.pathname
    // The control that led here went away with its page: the keyboard goes on in the new one, not at the start of the document.
    // Before the first key or click no control did: the address that was opened leads on by itself (`/settings`).
    if (navigator.userActivation?.hasBeenActive === false) return
    if (document.activeElement === document.body) main.current?.focus({ preventScroll: true })
  }, [location.pathname])

  return (
    <SelectionProvider enabled={registry.usesSelection}>
      <PageContextProvider>
        <div className="flex h-dvh min-h-0 flex-col bg-bg text-fg">
          <a href="#main" className="sr-only-focusable fixed top-2 left-2 z-[70] rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-fg">
            Skip to content
          </a>
          <header className="flex shrink-0 flex-wrap items-center gap-x-1.5 gap-y-1 border-b border-line bg-surface px-2 py-1.5 sm:h-12 sm:flex-nowrap sm:gap-x-3 sm:px-3 sm:py-0">
            <IconButton label="Open navigation" icon={<MenuIcon size={18} />} className="md:hidden" onClick={() => setNavOpen(true)} />
            <Link to="/" className="flex shrink-0 items-center gap-2 rounded-md px-1 text-sm font-semibold text-fg" aria-label="SlothQuant, start page">
              <LogoMark size={22} />
              <span className="hidden lg:inline">SlothQuant</span>
            </Link>
            {registry.symbolPath ? <HeaderSearch symbolPath={registry.symbolPath} /> : null}
            <div className={cn('min-w-0 flex-1', registry.symbolPath && 'max-sm:hidden')} />
            {wide ? <DataModeBadges /> : null}
            {/* A phone has no room for them beside the other controls: they get the second line. */}
            <WorldAccountSelectors className="max-sm:order-last max-sm:w-full" />
            {panel && PanelIcon ? (
              <IconButton
                label={panelOpen ? `Close ${panel.title}` : `Open ${panel.title}`}
                aria-pressed={panelOpen}
                icon={<PanelIcon size={18} />}
                className={cn(panelOpen && 'bg-accent-soft text-accent-text')}
                onClick={() => setPanelOpen(!panelOpen)}
              />
            ) : null}
            <NotificationBell />
            <UserMenu />
          </header>
          <SourcesNotice />
          <ReplayBanner />
          <div className="flex min-h-0 flex-1">
            <aside className="hidden w-14 shrink-0 overflow-y-auto border-r border-line bg-surface md:block lg:w-52">
              <SidebarNav entries={registry.nav} variant="rail" />
            </aside>
            <main id="main" ref={main} tabIndex={-1} className="relative flex min-w-0 flex-1 flex-col overflow-y-auto outline-none">
              {wide ? null : <DataModeBadges className="px-4 pt-3" />}
              <div className="mx-auto w-full max-w-[90rem] flex-1 p-4 lg:p-6">
                <ErrorBoundary resetKey={location.key}>
                  <Outlet />
                </ErrorBoundary>
              </div>
              <Footer className="mx-auto w-full max-w-[90rem] px-4 pb-4 lg:px-6" />
            </main>
            {panel && Panel && panelOpen ? (
              <aside aria-label={panel.title} className="fixed inset-y-0 right-0 z-30 flex w-[min(24rem,100vw)] flex-col border-l border-line bg-surface shadow-lg xl:static xl:z-auto xl:w-96 xl:shrink-0 xl:shadow-none">
                <div className="flex h-10 shrink-0 items-center justify-between border-b border-line pr-1 pl-3">
                  <h2 className="text-sm font-semibold">{panel.title}</h2>
                  <IconButton label={`Close ${panel.title}`} icon={<CloseIcon size={16} />} size="sm" onClick={() => setPanelOpen(false)} />
                </div>
                <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
                  <ErrorBoundary>
                    <Suspense
                      fallback={
                        <div role="status" aria-label={`Loading ${panel.title}`} className="p-3">
                          <SkeletonText lines={4} />
                        </div>
                      }
                    >
                      <Panel onClose={() => setPanelOpen(false)} />
                    </Suspense>
                  </ErrorBoundary>
                </div>
              </aside>
            ) : null}
          </div>
          <Drawer open={navOpen} onOpenChange={setNavOpen} title="SlothQuant" side="left" widthClass="w-[min(18rem,calc(100vw-3rem))]">
            <SidebarNav entries={registry.nav} variant="full" onNavigate={() => setNavOpen(false)} />
          </Drawer>
        </div>
      </PageContextProvider>
    </SelectionProvider>
  )
}
