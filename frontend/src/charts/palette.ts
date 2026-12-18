/**
 * Chart colours as tokens. Canvas charts cannot read CSS variables, so the palette lives here as plain
 * values per theme; `src/styles/tokens.css` carries the same values for SVG and CSS (a unit test keeps the
 * two in step).
 *
 * Every palette was checked with the data-visualization palette validator against the card surface of its
 * theme (light #ffffff, dark #171a1f):
 * - categorical (8 slots, fixed order, adjacent pairs): passes lightness band, chroma floor, colour-vision
 *   separation (worst adjacent ΔE 11.8 light / 10.1 dark) and the normal-vision floor. In light mode four
 *   slots sit under 3:1 against the surface, so every chart ships a legend, a tooltip and a table view.
 * - overlay (4 slots for indicator lines drawn over candles): blue, yellow, violet, magenta — hues kept
 *   away from both candle colours; adjacent ΔE ≥ 15.5 in both themes.
 * - up / down: a teal and a red that stay apart for red-green colour-blind readers (ΔE 10.3 light, 12.1
 *   dark). Direction is also always carried by a sign and an arrow.
 * - sequential: one blue hue, more is darker in light mode and lighter in dark mode.
 * - diverging: the up and down hues around a neutral grey midpoint, four steps per arm.
 */
export type ChartThemeName = 'light' | 'dark'

export interface ChartPalette {
  surface: string
  text: string
  textMuted: string
  grid: string
  axis: string
  crosshair: string
  /** De-emphasis / "other" series. */
  other: string
  /** The cool gain/loss hue (up under the green-up convention). */
  gainA: string
  /** The warm gain/loss hue (down under the green-up convention). */
  gainB: string
  /** Fixed-order categorical slots. Assign in order; never cycle past the end. */
  categorical: readonly string[]
  /** Indicator lines over a candlestick chart. */
  overlay: readonly string[]
  /** One hue, low → high. */
  sequential: readonly string[]
  /** Diverging arms from the midpoint outwards: `a` is the cool hue, `b` the warm hue. */
  divergingA: readonly string[]
  divergingB: readonly string[]
  divergingMid: string
}

export const CHART_PALETTES: Record<ChartThemeName, ChartPalette> = {
  light: {
    surface: '#ffffff',
    text: '#15171a',
    textMuted: '#555c66',
    grid: '#e7e9ed',
    axis: '#c2c7ce',
    crosshair: '#868e99',
    other: '#9aa1ab',
    gainA: '#12a594',
    gainB: '#e5484d',
    categorical: ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647'],
    overlay: ['#257de0', '#f2a600', '#6a4ce2', '#ee7fac'],
    sequential: ['#cce3fd', '#9dc8f7', '#6aabf1', '#338ced', '#2370cd', '#1757ac', '#0e3d7e'],
    divergingA: ['#bdd2ce', '#8cb6ae', '#589a90', '#0b7f72'],
    divergingB: ['#eac3c0', '#e19793', '#d56a66', '#c4343a'],
    divergingMid: '#efefef',
  },
  dark: {
    surface: '#171a1f',
    text: '#eceef1',
    textMuted: '#a3aab4',
    grid: '#262b33',
    axis: '#454c57',
    crosshair: '#6b7380',
    other: '#6f7782',
    gainA: '#0eb3a3',
    gainB: '#dc4a4a',
    categorical: ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef', '#eb6263'],
    overlay: ['#338ced', '#d28e05', '#9887ef', '#e24d8b'],
    sequential: ['#0e3d7e', '#1757ac', '#2370cd', '#338ced', '#6aabf1', '#9dc8f7', '#cce3fd'],
    divergingA: ['#405a55', '#437d75', '#3ea296', '#2cc9b8'],
    divergingB: ['#644645', '#915351', '#c05f5e', '#f06a6a'],
    divergingMid: '#383838',
  },
}

/** Most categorical series one chart may carry; fold the rest into "Other". */
export const MAX_CATEGORICAL_SERIES = 8
export const MAX_OVERLAY_SERIES = 4

/** The colour of categorical slot `index` (0-based). Slots past the palette get the de-emphasis grey. */
export function categoricalColor(palette: ChartPalette, index: number): string {
  return palette.categorical[index] ?? palette.other
}

export function overlayColor(palette: ChartPalette, index: number): string {
  return palette.overlay[index] ?? palette.other
}

function luminance(hex: string): number {
  const channel = (offset: number) => {
    const value = parseInt(hex.slice(offset, offset + 2), 16) / 255
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4
  }
  return 0.2126 * channel(1) + 0.7152 * channel(3) + 0.0722 * channel(5)
}

/** Text colour for a label inside a coloured cell: white or near-black, whichever contrasts more. */
export function inkOn(fill: string): string {
  const l = luminance(fill)
  const white = 1.05 / (l + 0.05)
  const black = (l + 0.05) / 0.0537
  return white >= black ? '#ffffff' : '#0b0b0b'
}

/** Pick a step from a ramp for a 0..1 position. */
export function rampColor(ramp: readonly string[], t: number): string {
  if (ramp.length === 0) return 'transparent'
  const clamped = Number.isFinite(t) ? Math.min(1, Math.max(0, t)) : 0
  return ramp[Math.min(ramp.length - 1, Math.floor(clamped * ramp.length))] as string
}
