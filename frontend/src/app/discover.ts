/**
 * Build-time discovery of the route modules. Kept apart from `feature.ts`, which the route modules import:
 * a module that imports its own importers would be evaluated before its constants exist.
 */
import type { FeatureModule } from './feature'

/** Collect the route modules of `src/features/<name>/routes.tsx`, in directory order. */
export function discoverFeatures(): FeatureModule[] {
  const modules = import.meta.glob<{ default?: FeatureModule }>('../features/*/routes.tsx', { eager: true })
  return Object.keys(modules)
    .sort()
    .map((path) => modules[path]?.default)
    .filter((feature): feature is FeatureModule => Boolean(feature && typeof feature.id === 'string'))
}
