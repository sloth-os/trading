import { screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { ReplayBanner } from '@/app/shell/Selectors'
import { StaticSelectionProvider } from '@/app/selection'
import type { WorldSummary } from '@/lib/api/types'
import { renderWithProviders } from '@/test/render'

import { DataTable, Time } from './index'

/** The close of New York in winter and in summer. */
const WINTER = '2024-01-23T21:00:00Z'
const SUMMER = '2024-07-23T20:00:00Z'

/** As it is read: the spaces that keep a date or a time together look like any other. */
const shown = (element: Element | null) => element?.textContent.replaceAll('\u00a0', ' ')

describe('the zone of a time of day', () => {
  it('is named when the exchange shows another time, and only then', () => {
    const { unmount } = renderWithProviders(<><Time value={WINTER} /><Time value={SUMMER} /><Time value="2024-01-23" /><Time value={WINTER} format="date" /></>, { preferences: { timeZone: 'Europe/Berlin' } })
    expect([...document.querySelectorAll('time')].map(shown)).toEqual(['Jan 23, 2024, 22:00 GMT+1', 'Jul 23, 2024, 22:00 GMT+2', 'Jan 23, 2024', 'Jan 23, 2024'])
    unmount()
    renderWithProviders(<Time value={WINTER} />, { preferences: { timeZone: 'America/Detroit' } })
    expect(document.querySelector('time')).toHaveTextContent(/^Jan 23, 2024, 16:00$/)
  })

  it('is named once in the header of a column, not in every row', () => {
    const table = (timeZone: string) =>
      renderWithProviders(<DataTable caption="Fills" rows={[WINTER, SUMMER]} rowKey={(row) => row} columns={[{ id: 'ts', header: 'Time', times: true, sortValue: (row) => row, cell: (row) => <Time value={row} /> }]} />, { preferences: { timeZone } })
    const { unmount } = table('Europe/Berlin')
    expect(screen.getByRole('columnheader', { name: /^Time \(Berlin time\)/ })).toBeInTheDocument()
    expect(screen.getAllByRole('cell').map(shown)).toContain('Jan 23, 2024, 22:00')
    unmount()
    table('America/New_York')
    expect(screen.getByRole('columnheader', { name: /^Time/ })).not.toHaveTextContent('York')
  })

  it.each([
    ['Europe/Berlin', 'Jan 23, 2024, 16:00 EST (22:00 GMT+1 on your clock)'],
    ['Asia/Shanghai', 'Jan 23, 2024, 16:00 EST (Jan 24, 2024, 05:00 GMT+8 on your clock)'],
    ['America/New_York', 'Jan 23, 2024, 16:00 EST'],
  ])('is given for both clocks in the notice of a replay world (%s)', (timeZone, text) => {
    const world = { id: 3, kind: 'replay', name: 'Crash', now_ts: WINTER } as unknown as WorldSummary
    renderWithProviders(<StaticSelectionProvider value={{ world, isReplay: true }}><ReplayBanner /></StaticSelectionProvider>, { preferences: { timeZone } })
    expect(document.querySelector('time')).toHaveTextContent(text)
    expect(shown(document.querySelector('time'))).toBe(text)
  })
})
