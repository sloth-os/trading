/** The day of a session is that of the exchange, whatever the clock of the reader shows: in a text as on a chart. */
import { DEFAULT_EXCHANGE_ZONE, toIsoDate, type DateInput } from '@/lib/format'
import { Time } from '@/ui'

/** `YYYY-MM-DD` of the session that a value was recorded in. */
export const sessionDay = (ts: DateInput): string => toIsoDate(ts, DEFAULT_EXCHANGE_ZONE)

export function SessionDate({ value, world }: { value: DateInput; /** The time is simulated. */ world?: boolean }) {
  return <Time value={sessionDay(value)} format="date" world={world} />
}
