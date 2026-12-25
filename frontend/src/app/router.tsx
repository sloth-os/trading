/** Composes the route tree from the feature registry. */
import { createBrowserRouter, Navigate, type RouteObject } from 'react-router'

import { PageError, RouteError } from './ErrorBoundary'
import { discoverFeatures } from './discover'
import { buildRegistry, type FeatureModule, type Registry } from './feature'
import { RequireAdmin, RequireAnonymous, RequireAuth, RequireTemporaryPassword } from './guards'
import { NotFoundPage } from './NotFoundPage'
import { AppShell } from './shell/AppShell'
import { SettingsLayout } from './shell/SettingsLayout'

function HomeRedirect({ registry }: { registry: Registry }) {
  const first = registry.nav.find((entry) => !entry.admin)
  return <Navigate to={first?.to ?? '/settings'} replace />
}

/**
 * The pages of one level behind an error page: what stands around them, the navigation or the tabs of a section, stays. It is a
 * route of its own, because the router goes on waiting for a page whose code cannot be loaded.
 */
function contained(routes: RouteObject[]): RouteObject[] {
  return [{ errorElement: <PageError />, children: routes.map((route) => (route.children ? { ...route, children: contained(route.children) } : route)) }]
}

export function buildRoutes(features: readonly FeatureModule[]): { routes: RouteObject[]; registry: Registry } {
  const registry = buildRegistry(features)
  const featureRoutes = features.flatMap((feature) => feature.routes ?? [])
  const adminRoutes = features.flatMap((feature) => feature.adminRoutes ?? [])
  const publicRoutes = features.flatMap((feature) => feature.publicRoutes ?? [])
  const passwordChangeRoutes = features.flatMap((feature) => feature.passwordChangeRoutes ?? [])
  // A feature that registers an index route owns the start page; until then the first navigation entry is it.
  const hasIndex = featureRoutes.some((route) => route.index === true)
  const firstSection = registry.settings[0]

  const shellChildren: RouteObject[] = [
    ...(hasIndex ? [] : [{ index: true, element: <HomeRedirect registry={registry} /> } satisfies RouteObject]),
    ...featureRoutes,
    {
      path: 'settings',
      element: <SettingsLayout sections={registry.settings} />,
      children: [
        ...(firstSection ? [{ index: true, element: <Navigate to={firstSection.path} replace /> } satisfies RouteObject] : []),
        ...registry.settings.map<RouteObject>((section) => ({ path: section.path, element: section.element, children: section.children })),
        { path: '*', element: <NotFoundPage /> },
      ],
    },
    ...(adminRoutes.length > 0 ? [{ element: <RequireAdmin />, children: adminRoutes } satisfies RouteObject] : []),
    { path: '*', element: <NotFoundPage /> },
  ]

  const routes: RouteObject[] = [
    {
      errorElement: <RouteError />,
      children: [
        { element: <RequireAnonymous />, children: publicRoutes },
        { element: <RequireTemporaryPassword />, children: passwordChangeRoutes },
        { element: <RequireAuth />, children: [{ path: '/', element: <AppShell registry={registry} />, children: contained(shellChildren) }] },
      ],
    },
  ]
  return { routes, registry }
}

export function createAppRouter() {
  return createBrowserRouter(buildRoutes(discoverFeatures()).routes)
}
