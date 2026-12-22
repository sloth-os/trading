import type { IChartApi, ISeriesApi, SeriesType, Time } from 'lightweight-charts'

import { timeToSeconds } from './time'

/** Whether the oldest bar is out of sight, for example because the user zoomed in. */
export function hidesOldest(chart: IChartApi, series: ISeriesApi<SeriesType>): boolean {
  const view = chart.timeScale().getVisibleRange()
  const oldest = series.data()[0]
  return Boolean(view && oldest && timeToSeconds(view.from) > timeToSeconds(oldest.time))
}

/**
 * Keep the user's view across a replacement of the data: call it before the new data is set, and the returned
 * function afterwards. A view of everything stays a view of everything; a view that ends at the newest bar
 * follows the new bars at the same zoom; any other view keeps showing the same period.
 */
export function rememberView(chart: IChartApi, series: ISeriesApi<SeriesType>): () => void {
  const scale = chart.timeScale()
  const view = scale.getVisibleRange()
  const bars = series.data()
  const [first, last] = [bars[0], bars[bars.length - 1]]
  if (!view || !first || !last) return () => {}
  const seconds = (time: Time) => timeToSeconds(time)
  const fromStart = seconds(view.from) <= seconds(first.time)
  if (seconds(view.to) >= seconds(last.time)) {
    // The library itself keeps the distance to the newest bar.
    return fromStart ? () => scale.fitContent() : () => {}
  }
  return () => {
    const now = scale.getVisibleRange()
    const oldest = series.data()[0]
    if (!now || !oldest || seconds(oldest.time) > seconds(view.from)) return
    if (seconds(now.from) !== seconds(view.from) || seconds(now.to) !== seconds(view.to)) scale.setVisibleRange(view)
  }
}
