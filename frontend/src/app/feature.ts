/**
 * The feature registry. Every directory under `src/features/` may export a route module from `routes.tsx`
 * (`export default defineFeature({...})`); the application discovers these files at build time, so a new
 * slice adds routes, navigation entries, settings sections and a docked side panel without editing the
 * shell. See the README ("Adding a feature") for the rules.
 */
import type { ComponentType, ReactNode } from 'react'
import type { RouteObject } from 'react-router'

import type { IconComponent } from '@/ui'

/** Suggested `order` values for the sidebar, following the design's shell. */
export const NAV_ORDER = {
  dashboard: 10,
  markets: 20,
  trade: 30,
  simulator: 40,
  strategies: 50,
  backtests: 60,
  bots: 70,
  ai: 80,
  settings: 90,
  admin: 100,
} as const

export interface NavEntry {
  id: string
  label: string
  /** Absolute path the entry links to; it is active for every path below it. */
  to: string
  icon: IconComponent
  /** Position in the sidebar (ascending). Use `NAV_ORDER`. */
  order: number
  /** Only administrators see the entry. */
  admin?: boolean
}

export interface SettingsSection {
  id: string
  label: string
  /** Path segment under `/settings`, for example `providers`. */
  path: string
  order: number
  element: ReactNode
  /** Nested routes below the section, if it has any. */
  children?: RouteObject[]
}

export interface SidePanelProps {
  /** Close the docked panel. */
  onClose: () => void
}

export interface SidePanelDefinition {
  id: string
  /** Button label and panel heading, for example "Copilot". */
  title: string
  icon: IconComponent
  /** Rendered in the docked column; read the page's context with `usePageContext()`. May be `lazy()`. */
  component: ComponentType<SidePanelProps>
  /** The panel's full page: the panel is not docked on this path and below it. */
  page?: string
}

export interface FeatureModule {
  /** Unique name of the feature (its directory name). */
  id: string
  /** Pages inside the signed-in shell. Paths are relative to `/` (for example `trade`, `markets/:symbol`). */
  routes?: RouteObject[]
  /** Pages inside the shell that only administrators may open. */
  adminRoutes?: RouteObject[]
  /** Pages for visitors who are not signed in (sign-in, registration). Signed-in users are sent home. */
  publicRoutes?: RouteObject[]
  /** The page of a user who signed in with a temporary password; the only one open until they replace it. */
  passwordChangeRoutes?: RouteObject[]
  /** Sidebar entries. */
  nav?: NavEntry[]
  /** Tabs of the settings area. */
  settings?: SettingsSection[]
  /** A panel docked beside every page (one per application; the first registered wins). */
  sidePanel?: SidePanelDefinition
  /**
   * The feature works with the selected world and account (`useSelection()`): turns on the header's world
   * and account selectors, which load `/worlds` and `/accounts`. Set it in the slices whose backend routes
   * include the simulator.
   */
  usesSelection?: boolean
  /** Where the header's symbol search goes. The search is shown once a feature provides this. */
  symbolPath?: (symbol: string) => string
}

export function defineFeature(feature: FeatureModule): FeatureModule {
  return feature
}

export interface Registry {
  features: readonly FeatureModule[]
  nav: readonly NavEntry[]
  settings: readonly SettingsSection[]
  sidePanel: SidePanelDefinition | null
  symbolPath: ((symbol: string) => string) | null
  /** True when a feature asked for the world and account selection. */
  usesSelection: boolean
}

export function buildRegistry(features: readonly FeatureModule[]): Registry {
  const seen = new Set<string>()
  for (const feature of features) {
    if (seen.has(feature.id)) throw new Error(`Two features are named "${feature.id}"`)
    seen.add(feature.id)
  }
  return {
    features,
    nav: features.flatMap((feature) => feature.nav ?? []).sort((a, b) => a.order - b.order || a.label.localeCompare(b.label)),
    settings: features.flatMap((feature) => feature.settings ?? []).sort((a, b) => a.order - b.order || a.label.localeCompare(b.label)),
    sidePanel: features.find((feature) => feature.sidePanel)?.sidePanel ?? null,
    symbolPath: features.find((feature) => feature.symbolPath)?.symbolPath ?? null,
    usesSelection: features.some((feature) => feature.usesSelection === true),
  }
}
