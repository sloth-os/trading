import { useMemo } from 'react'

import { usePreferences } from '@/lib/preferences'

import { CHART_PALETTES, type ChartPalette, type ChartThemeName } from './palette'

export interface ChartTheme extends ChartPalette {
  name: ChartThemeName
  /** Colours for rising and falling marks under the user's convention. */
  up: string
  down: string
  /** Diverging arms for positive and negative values under the user's convention. */
  positiveRamp: readonly string[]
  negativeRamp: readonly string[]
  fontFamily: string
}

export const CHART_FONT = "system-ui, -apple-system, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif"

export function buildChartTheme(name: ChartThemeName, redUp: boolean): ChartTheme {
  const palette = CHART_PALETTES[name]
  return {
    ...palette,
    name,
    up: redUp ? palette.gainB : palette.gainA,
    down: redUp ? palette.gainA : palette.gainB,
    positiveRamp: redUp ? palette.divergingB : palette.divergingA,
    negativeRamp: redUp ? palette.divergingA : palette.divergingB,
    fontFamily: CHART_FONT,
  }
}

/** The chart colours for the current theme and up / down convention. */
export function useChartTheme(): ChartTheme {
  const { resolvedTheme, colorConvention } = usePreferences()
  return useMemo(() => buildChartTheme(resolvedTheme, colorConvention === 'red_up'), [resolvedTheme, colorConvention])
}
