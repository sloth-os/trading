/**
 * The signed-in frame: header (brand, symbol search, data labels, world and account, notifications, user),
 * sidebar navigation, the page, an optional docked side panel and the footer disclaimer.
 */
import { Suspense, useEffect, useRef, useState, type MouseEvent } from 'react'
import { Link, matchPath, Outlet, useLocation, useNavigate } from 'react-router'

import { NotificationBell } from '@/features/notifications'
import { cn } from '@/lib/cn'
import { useLocalSetting } from '@/lib/hooks/useLocalSetting'
import { ROOM_FOR_PANEL, useMediaQuery, WIDE_SCREEN } from '@/lib/hooks/useMediaQuery'
import { useKeptPlace } from '@/lib/kept'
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
  const frame = useRef<HTMLDivElement>(null)
  const main = useRef<HTMLElement>(null)
  const wide = useMediaQuery(WIDE_SCREEN)
  // Beside the page the panel stays as the user left it. Where there is no room for that it covers the page, so it opens only on demand.
  const beside = useMediaQuery(ROOM_FOR_PANEL)
  const [docked, setDocked] = useLocalSetting<boolean>('sidePanel.open', false, { userId: user?.id })
  const [covering, setCovering] = useState(false)
  const [panelOpen, setPanelOpen] = beside ? [docked, setDocked] : [covering, setCovering]
  // The panel would only repeat its own full page (and cover it on a small screen).
  const panelPage = registry.sidePanel?.page
  const panel = panelPage && matchPath(`${panelPage}/*`, location.pathname) ? null : registry.sidePanel
  const Panel = panel?.component
  const PanelIcon = panel?.icon
  const side = useRef<HTMLElement>(null)
  const panelButton = useRef<HTMLButtonElement>(null)
  const panelClose = useRef<HTMLButtonElement>(null)
  /** For the controls of the panel: they go away with it, so the focus returns to the button in the header. */
  const closePanel = () => {
    setPanelOpen(false)
    panelButton.current?.focus()
  }

  const inFront = covering && !beside && panel !== null
  useEffect(() => {
    if (!inFront) return
    // The button that opened the panel is under it now: the keyboard goes on in the panel.
    panelClose.current?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      // A menu, a dialog or a list of suggestions takes the key first.
      if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing) return
      if (side.current?.contains(document.activeElement)) panelButton.current?.focus()
      setCovering(false)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [inFront])

  // After a navigation, start reading at the top of the new page (`useKeptPlace`), with nothing in front of it.
  const onScroll = useKeptPlace(main)
  useEffect(() => {
    setNavOpen(false)
    setCovering(false)
  }, [location.pathname])

  // The keyboard goes on in the new page when the control that led there went away with the old one, and after a link outside the
  // page (in the navigation, in a menu), where the keys that scroll do nothing. Any other control that is still there keeps the focus.
  // Signing in and registering lead here as well: this shell is new then, and their button has gone.
  const shown = useRef(navigator.userActivation?.hasBeenActive ? null : location)
  const outside = useRef(false)
  useEffect(() => {
    // What is in front of the page holds the focus: this runs again when it is closed.
    if (shown.current === location || navOpen || inFront) return
    // A menu gives the focus back to its button first.
    const timer = setTimeout(() => {
      const turned = shown.current?.pathname !== location.pathname
      const byLink = outside.current
      shown.current = location
      outside.current = false
      // Before the first key or click no control led here: the address that was opened leads on by itself (`/settings`).
      if (navigator.userActivation?.hasBeenActive === false) return
      const active = document.activeElement
      const gone = turned && (!active || active === document.body)
      if (gone || (byLink && frame.current?.contains(active) && !main.current?.contains(active))) main.current?.focus({ preventScroll: true })
    })
    return () => clearTimeout(timer)
  }, [location, navOpen, inFront])
  const noteLink = (event: MouseEvent) => {
    const link = (event.target as Element).closest('a')
    outside.current = link !== null && !main.current?.contains(link)
  }

  return (
    <SelectionProvider enabled={registry.usesSelection}>
      <PageContextProvider>
        <div ref={frame} onClickCapture={noteLink} className="flex h-dvh min-h-0 flex-col bg-bg text-fg">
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
                ref={panelButton}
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
            <main id="main" ref={main} tabIndex={-1} onScroll={onScroll} className="relative flex min-w-0 flex-1 flex-col overflow-y-auto outline-none">
              {wide ? null : <DataModeBadges className="px-4 pt-3" />}
              <div className="@container/page mx-auto w-full max-w-[90rem] flex-1 p-4 lg:p-6">
                <ErrorBoundary resetKey={location.key}>
                  <Outlet />
                </ErrorBoundary>
              </div>
              <Footer className="mx-auto w-full max-w-[90rem] px-4 pb-4 lg:px-6" />
            </main>
            {panel && Panel && panelOpen ? (
              <aside ref={side} aria-label={panel.title} className="fixed inset-y-0 right-0 z-30 flex w-[min(24rem,100vw)] flex-col border-l border-line bg-surface shadow-lg xl:static xl:z-auto xl:w-96 xl:shrink-0 xl:shadow-none">
                <div className="flex h-10 shrink-0 items-center justify-between border-b border-line pr-1 pl-3">
                  <h2 className="text-sm font-semibold">{panel.title}</h2>
                  <IconButton ref={panelClose} label={`Close ${panel.title}`} icon={<CloseIcon size={16} />} size="sm" onClick={closePanel} />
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
                      <Panel onClose={closePanel} />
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
