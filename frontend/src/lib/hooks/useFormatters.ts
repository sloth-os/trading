import { useMemo } from 'react'

import { formatDate, formatDateTime, formatInExchangeZone, formatTime, toIsoDate, type DateInput, type DateTimeOptions } from '../format/datetime'
import { usePreferences } from '../preferences'

/** Date and time formatters bound to the user's time zone. */
export function useFormatters() {
  const { timeZone } = usePreferences()
  return useMemo(
    () => ({
      timeZone,
      dateTime: (value: DateInput, options?: Omit<DateTimeOptions, 'timeZone'>) => formatDateTime(value, { ...options, timeZone }),
      date: (value: DateInput) => formatDate(value, { timeZone }),
      time: (value: DateInput, options?: Omit<DateTimeOptions, 'timeZone'>) => formatTime(value, { ...options, timeZone }),
      isoDate: (value: DateInput) => toIsoDate(value, timeZone),
      exchangeTitle: (value: DateInput, exchangeZone?: string) => formatInExchangeZone(value, exchangeZone),
    }),
    [timeZone],
  )
}
