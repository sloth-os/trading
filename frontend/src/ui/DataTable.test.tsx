import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError } from '@/lib/api/errors'
import { renderWithProviders } from '@/test/render'

import { EmptyState, Time } from './Display'
import { DataTable, Pagination, type Column, type PaginationProps } from './Table'

interface Row {
  id: number
  symbol: string
  qty: number
}

const ROWS: Row[] = [
  { id: 1, symbol: 'MSFT', qty: 5 },
  { id: 2, symbol: 'AAPL', qty: 20 },
  { id: 3, symbol: 'NVDA', qty: 10 },
]

const COLUMNS: Column<Row>[] = [
  { id: 'symbol', header: 'Symbol', cell: (row) => row.symbol, sortValue: (row) => row.symbol },
  { id: 'qty', header: 'Quantity', align: 'right', cell: (row) => String(row.qty), sortValue: (row) => row.qty },
]

function symbols(): string[] {
  return screen
    .getAllByRole('row')
    .slice(1)
    .map((row) => within(row).getAllByRole('cell')[0]?.textContent ?? '')
}

it('breaks a time stamp between date and time where the table is narrow, and shows the line for narrow tables only there', () => {
  render(<DataTable caption="Fills" rows={['2024-01-23T21:00:00Z']} rowKey={(row) => row} columns={[{ id: 'ts', header: 'Time', nowrap: true, times: true, cell: (row) => <Time value={row} />, narrow: () => 'Buy 5' }]} />)
  const cell = screen.getByRole('cell')
  // The one space that is not a no-break space is where the line may end.
  expect(cell.querySelector('time')?.textContent.split(' ')).toEqual(['Jan\u00a023,\u00a02024,', expect.stringMatching(/^\d\d:\d\d$/)])
  expect(cell).toHaveClass('@min-[35rem]:whitespace-nowrap')
  expect(cell).not.toHaveClass('whitespace-nowrap')
  expect(screen.getByText('Buy 5')).toHaveClass('@min-[35rem]:hidden')
})

it('keeps the layout for narrow tables longer where the table asks for it', () => {
  render(<DataTable caption="Fills" phoneBelow={42} rows={[1]} rowKey={(row) => row} columns={[{ id: 'symbol', header: 'Symbol', cell: () => 'AAPL', narrow: () => 'Buy 5' }, { id: 'qty', header: 'Quantity', hideBelow: 'md', cell: () => '5' }]} />)
  expect(screen.getByText('Buy 5')).toHaveClass('@min-[42rem]:hidden')
  for (const cell of [screen.getByRole('columnheader', { name: 'Quantity' }), screen.getByRole('cell', { name: '5' })]) expect(cell).toHaveClass('hidden', '@min-[42rem]:table-cell')
})

it('hides the placeholders of a column together with its header', () => {
  const columns: Column<Row>[] = [{ id: 'symbol', header: 'Symbol', cell: (row) => row.symbol }, { id: 'qty', header: 'Quantity', hideBelow: 'md', cell: (row) => row.qty }, { id: 'fee', header: 'Fee', hideBelow: 'xl', cell: () => '1' }]
  render(<DataTable caption="Fills" phoneBelow={40} columns={columns} rows={undefined} loading rowKey={(row) => row.id} rowActions={() => []} rowLabel={(row) => row.symbol} skeletonRows={1} />)
  const hiding = (cells: HTMLElement[]) => cells.map((cell) => /(\S+):table-cell/.exec(cell.className)?.[1])
  expect(hiding(within(screen.getByTestId('skeleton-row')).getAllByRole('cell'))).toEqual([undefined, '@min-[40rem]', '@min-[63rem]', undefined])
  expect(hiding(screen.getAllByRole('columnheader'))).toEqual([undefined, '@min-[40rem]', '@min-[63rem]', undefined])
})

it('lets the name of a zone in a header, and the second line of a cell, take several lines', () => {
  const columns: Column<number>[] = [
    { id: 'symbol', header: 'Symbol', nowrap: true, cell: () => 'AAPL', narrow: () => 'Buy 5 for $1,234.50' },
    { id: 'ts', header: 'World time', nowrap: true, times: true, sortValue: (row) => row, cell: () => <Time value="2024-01-23T21:00:00Z" /> },
  ]
  renderWithProviders(<DataTable caption="Fills" rows={[1]} rowKey={(row) => row} columns={columns} />, { preferences: { timeZone: 'America/Los_Angeles' } })
  expect(screen.getByRole('columnheader', { name: /World time \(Los Angeles time\)/ })).not.toHaveClass('whitespace-nowrap')
  expect(screen.getByRole('columnheader', { name: 'Symbol' })).toHaveClass('whitespace-nowrap')
  expect(screen.getByRole('cell', { name: /AAPL/ })).toHaveClass('whitespace-nowrap')
  expect(screen.getByText('Buy 5 for $1,234.50')).toHaveClass('whitespace-normal')
})

describe('a table with long names', () => {
  /** jsdom has no layout: here a table is as wide as the longest text that must not break, with 10 px for a character. */
  function layOut(card: number) {
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(card)
    vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockImplementation(function (this: HTMLElement) {
      const whole = [...this.querySelectorAll('td, td *')].filter((element) => !element.hasAttribute('data-long-word'))
      const words = whole.flatMap((element) => [...element.childNodes].filter((node) => node instanceof Text).flatMap((node) => node.data.split(/[\s-]/)))
      return Math.max(card, ...words.map((word) => word.length * 10))
    })
  }
  const NAMES = ['momentum_strategy_long_only_2026', 'Schwarzenberger', 'Anna']
  const table = (names: string[]) => (
    <DataTable
      caption="Accounts"
      rows={names}
      rowKey={(name) => name}
      columns={[{ id: 'name', header: 'Name', cell: (name) => <strong>{name}</strong> }, { id: 'cash', header: 'Cash', cell: () => '$1,234,567.89' }]}
    />
  )
  const broken = () => [...document.querySelectorAll('[data-long-word]')].map((element) => element.textContent)
  afterEach(() => vi.restoreAllMocks())

  it('keeps every word whole while it fits', () => {
    layOut(400)
    render(table(NAMES))
    expect(broken()).toEqual([])
  })

  it('breaks the longest words first, and only as many as it needs to', () => {
    layOut(200)
    const { rerender } = render(table(NAMES))
    expect(broken()).toEqual(['momentum_strategy_long_only_2026'])
    rerender(table(NAMES.slice(1)))
    expect(broken()).toEqual([])
  })

  it('breaks ordinary words only where nothing else helps, and figures never', () => {
    layOut(140)
    const { rerender } = render(table(NAMES))
    expect(broken()).toEqual(['momentum_strategy_long_only_2026', 'Schwarzenberger'])
    // The amount alone is wider than the card: breaking a name would not help.
    layOut(100)
    rerender(table(NAMES.slice()))
    expect(broken()).toEqual(['momentum_strategy_long_only_2026'])
  })
})

describe('DataTable', () => {
  it('renders rows under a named table', () => {
    render(<DataTable caption="Positions" columns={COLUMNS} rows={ROWS} rowKey={(row) => row.id} />)
    expect(screen.getByRole('table', { name: 'Positions' })).toBeInTheDocument()
    expect(symbols()).toEqual(['MSFT', 'AAPL', 'NVDA'])
  })

  it('sorts ascending, descending and back to the server order', async () => {
    const user = userEvent.setup()
    render(<DataTable caption="Positions" columns={COLUMNS} rows={ROWS} rowKey={(row) => row.id} />)
    const header = screen.getByRole('columnheader', { name: /Quantity/ })
    expect(header).toHaveAttribute('aria-sort', 'none')
    await user.click(within(header).getByRole('button'))
    expect(symbols()).toEqual(['MSFT', 'NVDA', 'AAPL'])
    expect(header).toHaveAttribute('aria-sort', 'ascending')
    await user.click(within(header).getByRole('button'))
    expect(symbols()).toEqual(['AAPL', 'NVDA', 'MSFT'])
    expect(header).toHaveAttribute('aria-sort', 'descending')
    await user.click(within(header).getByRole('button'))
    expect(symbols()).toEqual(['MSFT', 'AAPL', 'NVDA'])
  })

  it('leaves the order to the server when sorting is controlled', async () => {
    const user = userEvent.setup()
    const onSortChange = vi.fn()
    render(<DataTable caption="Positions" columns={COLUMNS} rows={ROWS} rowKey={(row) => row.id} sort={null} onSortChange={onSortChange} />)
    await user.click(screen.getByRole('button', { name: /Symbol/ }))
    expect(onSortChange).toHaveBeenCalledWith({ columnId: 'symbol', direction: 'asc' })
    expect(symbols()).toEqual(['MSFT', 'AAPL', 'NVDA'])
  })

  it('shows skeleton rows while loading, then the empty state', () => {
    const { rerender } = render(<DataTable caption="Positions" columns={COLUMNS} rows={undefined} loading rowKey={(row) => row.id} skeletonRows={3} />)
    expect(screen.getAllByTestId('skeleton-row')).toHaveLength(3)
    expect(screen.getByRole('table')).toHaveAttribute('aria-busy', 'true')
    rerender(<DataTable caption="Positions" columns={COLUMNS} rows={[]} rowKey={(row) => row.id} empty={<EmptyState title="No positions yet" description="Place an order to open one." />} />)
    expect(screen.queryByTestId('skeleton-row')).not.toBeInTheDocument()
    expect(screen.getByText('No positions yet')).toBeInTheDocument()
  })

  it('keeps the loaded rows when refreshing them failed, and says so', () => {
    const error = new ApiError({ status: 503, code: 'market_data_unavailable', message: 'The market data source is not answering.' })
    render(<DataTable caption="Positions" columns={COLUMNS} rows={ROWS} error={error} onRetry={() => {}} rowKey={(row) => row.id} />)
    expect(symbols()).toEqual(['MSFT', 'AAPL', 'NVDA'])
    expect(screen.getByText('Could not refresh positions')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /try again|retry/i })).toBeInTheDocument()
  })

  it('keeps an empty table when refreshing it failed, and says so', () => {
    render(<DataTable caption="Positions" columns={COLUMNS} rows={[]} error={new Error('offline')} onRetry={() => {}} rowKey={(row) => row.id} empty={<EmptyState title="No positions yet" />} />)
    expect(screen.getByText('No positions yet')).toBeInTheDocument()
    expect(screen.getByText('Could not refresh positions')).toBeInTheDocument()
    expect(screen.queryByText('Could not load positions')).not.toBeInTheDocument()
  })

  it('shows the server message and error code with a retry', async () => {
    const user = userEvent.setup()
    const onRetry = vi.fn()
    const error = new ApiError({ status: 503, code: 'market_data_unavailable', message: 'The market data source is not answering.' })
    render(<DataTable caption="Positions" columns={COLUMNS} rows={undefined} error={error} onRetry={onRetry} rowKey={(row) => row.id} />)
    expect(screen.getByText('The market data source is not answering.')).toBeInTheDocument()
    expect(screen.getByText('market_data_unavailable')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    expect(onRetry).toHaveBeenCalledTimes(1)
  })

  it('offers row actions in a menu', async () => {
    const user = userEvent.setup()
    const close = vi.fn()
    render(
      <DataTable
        caption="Positions"
        columns={COLUMNS}
        rows={ROWS}
        rowKey={(row) => row.id}
        rowLabel={(row) => row.symbol}
        rowActions={(row) => [{ label: 'Close position', tone: 'danger', onSelect: () => close(row.symbol) }]}
      />,
    )
    await user.click(screen.getByRole('button', { name: 'Actions: AAPL' }))
    await user.click(await screen.findByRole('menuitem', { name: 'Close position' }))
    expect(close).toHaveBeenCalledWith('AAPL')
  })

  it.each([
    { gone: 'MSFT', next: 'AAPL' },
    { gone: 'AAPL', next: 'NVDA' },
    { gone: 'NVDA', next: 'AAPL' }, // there is none behind the last row
  ])('goes on with the next row when the row goes whose menu was used: $gone', async ({ gone, next }) => {
    const user = userEvent.setup()
    function Positions() {
      const [rows, setRows] = useState(ROWS)
      return <DataTable caption="Positions" columns={COLUMNS} rows={rows} rowKey={(row) => row.id} rowLabel={(row) => row.symbol} rowActions={(row) => [{ label: 'Close position', onSelect: () => setTimeout(() => setRows(rows.filter((other) => other !== row)), 50) }]} />
    }
    render(<Positions />)
    const menu = screen.getByRole('button', { name: `Actions: ${gone}` })
    menu.focus()
    await user.keyboard('{Enter}')
    await user.click(await screen.findByRole('menuitem', { name: 'Close position' }))
    await waitFor(() => expect(menu).toHaveFocus())
    await waitFor(() => expect(menu).not.toBeInTheDocument())
    expect(screen.getByRole('row', { name: new RegExp(`^${next}`) })).toHaveFocus()
    await user.tab()
    expect(screen.getByRole('button', { name: `Actions: ${next}` })).toHaveFocus()
  })

  it('offers the page size in use even when it is not one of the usual ones', () => {
    render(<Pagination hasPrevious={false} hasNext onPrevious={vi.fn()} onNext={vi.fn()} pageSize={20} onPageSizeChange={vi.fn()} />)
    const select = screen.getByLabelText('Rows per page')
    expect(select).toHaveValue('20')
    expect(within(select).getAllByRole('option').map((option) => option.textContent)).toEqual(['20', '25', '50', '100', '200'])
  })

  it('pages with the cursor controls', async () => {
    const user = userEvent.setup()
    const pagination: PaginationProps = { hasPrevious: false, hasNext: true, onPrevious: vi.fn(), onNext: vi.fn(), page: 1 }
    render(<DataTable caption="Positions" columns={COLUMNS} rows={ROWS} rowKey={(row) => row.id} pagination={pagination} />)
    expect(screen.getByRole('button', { name: /Previous/ })).toBeDisabled()
    await user.click(screen.getByRole('button', { name: /Next/ }))
    expect(pagination.onNext).toHaveBeenCalledTimes(1)
  })

  it.each([
    { page: 2, count: 0, busy: false, turned: 1 },
    { page: 2, count: 0, busy: true, turned: 0 }, // the rows are on their way
    { page: 2, count: undefined, busy: false, turned: 0 },
    { page: 2, count: 1, busy: false, turned: 0 },
    { page: 1, count: 0, busy: false, turned: 0 },
  ])('goes back when a later page has lost its last row: $count rows on page $page, busy: $busy', ({ page, count, busy, turned }) => {
    const onPrevious = vi.fn()
    render(<Pagination hasPrevious={page > 1} hasNext={false} onPrevious={onPrevious} onNext={vi.fn()} page={page} count={count} busy={busy} />)
    expect(onPrevious).toHaveBeenCalledTimes(turned)
  })

  it('keeps the keyboard focus on the button while the page loads, and turns one page only', async () => {
    const user = userEvent.setup()
    const onNext = vi.fn()
    const pages = (busy: boolean, hasNext = true) => <Pagination hasPrevious hasNext={hasNext} onPrevious={vi.fn()} onNext={onNext} busy={busy} />
    const { rerender } = render(pages(false))
    const next = screen.getByRole('button', { name: /Next/ })
    next.focus()
    await user.keyboard('{Enter}')
    rerender(pages(true))
    // Browsers take the focus from a button that gets disabled; the test environment does not.
    expect(next).toBeEnabled()
    expect(next).toHaveAttribute('aria-disabled', 'true')
    await user.keyboard('{Enter}')
    expect(onNext).toHaveBeenCalledTimes(1)
    rerender(pages(false))
    await user.keyboard('{Enter}')
    expect(onNext).toHaveBeenCalledTimes(2)
    // On the last page there is no next one: the way back gets the focus.
    rerender(pages(false, false))
    expect(screen.getByRole('button', { name: /Previous/ })).toHaveFocus()
  })

  it('opens a row with the keyboard when rows are clickable', async () => {
    const user = userEvent.setup()
    const open = vi.fn()
    render(<DataTable caption="Positions" columns={COLUMNS} rows={ROWS} rowKey={(row) => row.id} onRowClick={open} rowLabel={(row) => `Open ${row.symbol}`} />)
    screen.getByRole('row', { name: 'Open AAPL' }).focus()
    await user.keyboard('{Enter}')
    expect(open).toHaveBeenCalledWith(ROWS[1])
  })
})
