import type { ISeriesPrimitive, Time } from 'lightweight-charts'

/** The library's handle on the canvas it paints on (the type of a primitive's `draw` argument). */
type DrawTarget = Parameters<
  NonNullable<ReturnType<ReturnType<NonNullable<ISeriesPrimitive<Time>['timeAxisPaneViews']>>[number]['renderer']>>['draw']
>[0]

/** The centre that keeps a centred label of `width` inside `0…available`; a label that fits stays where it is. */
export function wholeLabelCentre(centre: number, width: number, available: number): number {
  const half = width / 2
  if (width > available || centre - half < 0) return Math.max(centre, half)
  return Math.min(centre, available - half)
}

const adjusted = new WeakSet<CanvasRenderingContext2D>()

/**
 * Keeps the outermost labels of the time axis whole. The library moves only the label of the very first and the
 * very last bar inwards; in a chart that starts later it cuts the first label off at the edge ("ul" for Jul).
 * The time axis has a canvas of its own whose texts are its tick labels, so the texts of that canvas are moved.
 */
export const wholeTimeLabels: ISeriesPrimitive<Time> = {
  timeAxisPaneViews: () => [
    {
      // Below the labels: painted before them, so the very first paint is already right.
      zOrder: () => 'bottom',
      renderer: () => ({
        draw: (target: DrawTarget) =>
          target.useMediaCoordinateSpace(({ context }) => {
            if (adjusted.has(context)) return
            adjusted.add(context)
            const fillText = context.fillText.bind(context)
            context.fillText = (text, x, y) => {
              const available = context.canvas.width / context.getTransform().a
              fillText(text, context.textAlign === 'center' ? wholeLabelCentre(x, context.measureText(text).width, available) : x, y)
            }
          }),
      }),
    },
  ],
}
