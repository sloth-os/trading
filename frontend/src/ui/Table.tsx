/** Table primitives, DataTable (sorting, cursor pagination, row actions, states) and Pagination. */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type HTMLAttributes, type ReactNode, type TdHTMLAttributes, type ThHTMLAttributes } from 'react'

import { cn } from '@/lib/cn'
import { isSameClock, zoneLabel } from '@/lib/format/datetime'
import { useKept } from '@/lib/kept'
import { usePreferences } from '@/lib/preferences'

import { Button, IconButton } from './Button'
import { EmptyState, ErrorState, Skeleton, ZoneNamedContext } from './Display'
import { ArrowDownIcon, ArrowUpIcon, ChevronLeftIcon, ChevronRightIcon, ChevronsUpDownIcon, MoreIcon } from './icons'
import { Select } from './Input'
import { keepPlace } from './keepPlace'
import { DropdownMenu, type MenuItem } from './Overlays'
import { RefreshLine } from './RefreshFailed'

export type Align = 'left' | 'right' | 'center'
const ALIGN: Record<Align, string> = { left: 'text-left', right: 'text-right', center: 'text-center' }

export function Table({ className, children, ...rest }: HTMLAttributes<HTMLTableElement>) {
  return (
    <div className="relative w-full min-w-0 overflow-x-auto">
      <table className={cn('w-full border-collapse text-sm', className)} {...rest}>
        {children}
      </table>
    </div>
  )
}
export function THead({ className, ...rest }: HTMLAttributes<HTMLTableSectionElement>) {
  return <thead className={cn('bg-surface-2 text-xs text-muted', className)} {...rest} />
}
export function TBody(props: HTMLAttributes<HTMLTableSectionElement>) {
  return <tbody {...props} />
}
export function Tr({ className, ...rest }: HTMLAttributes<HTMLTableRowElement>) {
  return <tr className={cn('border-b border-line last:border-b-0', className)} {...rest} />
}
export function Th({ align = 'left', className, scope = 'col', ...rest }: ThHTMLAttributes<HTMLTableCellElement> & { align?: Align }) {
  return <th scope={scope} className={cn('h-8 px-3 font-medium whitespace-nowrap', ALIGN[align], className)} {...rest} />
}
export function Td({ align = 'left', className, ...rest }: TdHTMLAttributes<HTMLTableCellElement> & { align?: Align }) {
  return <td className={cn('px-3 py-2 align-middle', ALIGN[align], align === 'right' && 'tnum', className)} {...rest} />
}

export type SortDirection = 'asc' | 'desc'
export interface SortState {
  columnId: string
  direction: SortDirection
}

export interface Column<T> {
  id: string
  header: ReactNode
  /** Plain-text name when `header` is not text (used for the sort button's label). */
  headerLabel?: string
  /** Long names need no class of their own: the table lets a word break where it would be too wide for its card otherwise. */
  cell: (row: T, index: number) => ReactNode
  align?: Align
  /** Client-side sorting: return the value to compare. Makes the column sortable. */
  sortValue?: (row: T) => string | number | bigint | boolean | null | undefined
  /** Server-side sorting: mark sortable without `sortValue` and handle `onSortChange`. */
  sortable?: boolean
  /** CSS width, for example `8rem`. */
  width?: string
  /** Hide the column while the table is narrow: `md` in the phone layout (see `phoneBelow`), `lg` below 56rem of table width, `xl` below 63rem. */
  hideBelow?: 'md' | 'lg' | 'xl'
  /** A second line of the cell in the phone layout: what the columns hidden there would say. */
  narrow?: (row: T) => ReactNode
  /** Do not wrap the cell content. */
  nowrap?: boolean
  /**
   * The cells are times of day: the header names their zone when it is not the exchange's, in a second line where the
   * column is narrow. In the phone layout the time may stand below the date.
   */
  times?: boolean
}

export interface RowAction {
  label: string
  icon?: ReactNode
  onSelect: () => void
  tone?: 'default' | 'danger'
  disabled?: boolean
}

export interface PaginationProps {
  hasPrevious: boolean
  hasNext: boolean
  onPrevious: () => void
  onNext: () => void
  /** 1-based page number, when known. */
  page?: number
  pageSize?: number
  pageSizeOptions?: readonly number[]
  onPageSizeChange?: (size: number) => void
  /** Rows on the current page, for the summary. */
  count?: number
  busy?: boolean
  className?: string
}

/** Previous / next for the API's cursor pagination (total counts are not available by design). */
export function Pagination({ hasPrevious, hasNext, onPrevious, onNext, page, pageSize, pageSizeOptions = [25, 50, 100, 200], onPageSizeChange, count, busy = false, className }: PaginationProps) {
  const previous = useRef<HTMLButtonElement>(null)
  const next = useRef<HTMLButtonElement>(null)
  // Arrived at the first or the last page: the button that led there is disabled and would drop the keyboard focus.
  useLayoutEffect(() => {
    if (!hasNext && document.activeElement === next.current) previous.current?.focus()
    if (!hasPrevious && document.activeElement === previous.current) next.current?.focus()
  }, [hasPrevious, hasNext])
  // The last row of a later page is gone (a canceled order, a deleted bot): an empty page would say that there is nothing at all.
  const emptied = page !== undefined && page > 1 && count === 0 && !busy
  useLayoutEffect(() => {
    if (emptied) onPrevious()
  }, [emptied, onPrevious])
  /** While a page loads a button takes no clicks but stays focusable, for the same reason. */
  const turn = (possible: boolean, onClick: () => void) => ({ disabled: !possible, 'aria-disabled': busy || undefined, onClick: busy ? undefined : onClick })
  const sizes = pageSize === undefined || pageSizeOptions.includes(pageSize) ? pageSizeOptions : [...pageSizeOptions, pageSize].sort((a, b) => a - b)
  return (
    <nav aria-label="Pagination" className={cn('flex flex-wrap items-center justify-between gap-x-4 gap-y-2 text-xs text-muted', className)}>
      <div className="flex items-center gap-3">
        {page !== undefined ? (
          <span aria-live="polite">
            Page {page}
            {count !== undefined ? ` · ${count} ${count === 1 ? 'row' : 'rows'}` : ''}
          </span>
        ) : null}
        {onPageSizeChange && pageSize !== undefined ? (
          <label className="flex items-center gap-1.5">
            <span className="whitespace-nowrap">Rows per page</span>
            <Select
              className="w-20"
              controlSize="sm"
              value={String(pageSize)}
              onValueChange={(value) => onPageSizeChange(Number(value))}
              options={sizes.map((size) => ({ value: String(size), label: String(size) }))}
            />
          </label>
        ) : null}
      </div>
      <div className="flex items-center gap-2">
        <Button ref={previous} size="sm" {...turn(hasPrevious, onPrevious)} leftIcon={<ChevronLeftIcon size={14} />}>
          Previous
        </Button>
        <Button ref={next} size="sm" {...turn(hasNext, onNext)} rightIcon={<ChevronRightIcon size={14} />}>
          Next
        </Button>
      </div>
    </nav>
  )
}

export interface CursorPager {
  /** Cursor of the page to request (undefined for the first page). */
  cursor: string | undefined
  limit: number
  /** 1-based. */
  page: number
  setLimit: (limit: number) => void
  /** Back to the first page (call when filters change). */
  reset: () => void
  /** Props for `Pagination` / `DataTable`, given the page that was loaded. */
  bind: (loaded: { items: readonly unknown[]; next_cursor?: string | null } | undefined, busy?: boolean) => PaginationProps
}

/**
 * State for the API's cursor envelope (`{items, next_cursor}`): remembers the cursors already visited so
 * "Previous" works. With a name, which no other list of the page has, Back returns to the page that was shown (`useKept`).
 *
 *   const pager = useCursorPagination('orders', 50)
 *   const query = useQuery({ queryKey: keys.list({ cursor: pager.cursor, limit: pager.limit }), ... })
 *   <DataTable rows={query.data?.items} pagination={pager.bind(query.data, query.isFetching)} ... />
 */
export function useCursorPagination(name: string | null, initialLimit = 50): CursorPager {
  const [limit, setLimitState] = useKept(name && `${name}: rows`, initialLimit)
  const [stack, setStack] = useKept<string[]>(name && `${name}: page`, [])
  const reset = useCallback(() => setStack([]), [setStack])
  const setLimit = useCallback(
    (next: number) => {
      setLimitState(next)
      setStack([])
    },
    [setLimitState, setStack],
  )
  return useMemo(
    () => ({
      cursor: stack[stack.length - 1],
      limit,
      page: stack.length + 1,
      setLimit,
      reset,
      bind: (loaded, busy = false) => ({
        hasPrevious: stack.length > 0,
        hasNext: Boolean(loaded?.next_cursor),
        onPrevious: () => setStack((current) => current.slice(0, -1)),
        onNext: () => {
          const next = loaded?.next_cursor
          if (next) setStack((current) => [...current, next])
        },
        page: stack.length + 1,
        pageSize: limit,
        onPageSizeChange: setLimit,
        count: loaded?.items.length,
        busy,
      }),
    }),
    [stack, limit, setLimit, setStack, reset],
  )
}

function compareValues(a: unknown, b: unknown): number {
  const emptyA = a === null || a === undefined || a === ''
  const emptyB = b === null || b === undefined || b === ''
  if (emptyA || emptyB) return emptyA === emptyB ? 0 : emptyA ? 1 : -1
  if (typeof a === 'string' && typeof b === 'string') return a.localeCompare(b, 'en', { numeric: true, sensitivity: 'base' })
  if (a === b) return 0
  return (a as number) < (b as number) ? -1 : 1
}

/** How many letters a word needs to be broken in a table that is too wide: the longest ones go first, short ones never. */
const LONG_WORDS = [Infinity, 20, 12, 8]

/** Allow a break anywhere in the words of `limit` and more letters, and in no others. Figures and dates have no letters and stay whole. */
function breakWords(box: HTMLElement, limit: number): void {
  for (const element of box.querySelectorAll('[data-long-word]')) element.removeAttribute('data-long-word')
  if (limit === Infinity) return
  const long = new RegExp(`(?=[^\\s-]*\\p{L})[^\\s-]{${limit},}`, 'u')
  const texts = document.createTreeWalker(box, NodeFilter.SHOW_TEXT)
  while (texts.nextNode()) if (long.test(texts.currentNode.nodeValue ?? '')) texts.currentNode.parentElement?.setAttribute('data-long-word', '')
}

/**
 * One name without a place to break makes a table wider than its card, with the menu of every row out of sight. A style sheet
 * can only let all words break or none, and a column that may break everywhere is squeezed until ordinary words are broken as
 * well. So the rows are measured, and words break only where the table would not fit otherwise.
 */
function useFittingWords() {
  const box = useRef<HTMLTableSectionElement>(null)
  const fit = () => {
    const card = box.current?.closest('table')?.parentElement
    if (!box.current || !card) return
    const fits = (limit: number) => {
      breakWords(box.current as HTMLElement, limit)
      return card.scrollWidth - card.clientWidth <= 1
    }
    // Too wide because of its figures: broken words would not help.
    if (!LONG_WORDS.some(fits)) breakWords(box.current, 20)
  }
  useLayoutEffect(fit)
  useEffect(() => {
    const table = box.current?.closest('table')
    if (!table?.parentElement) return
    // The next frame: a row that gets higher while sizes are reported would be reported once more, as an error.
    const observer = new ResizeObserver(() => requestAnimationFrame(fit))
    observer.observe(table)
    observer.observe(table.parentElement)
    return () => observer.disconnect()
  }, [])
  return box
}

/*
 * Widths are those of the table's own container, not the screen: the same table sits in full-width and in half-width
 * cards. The class names are written out because the style sheet is made from the names it finds here.
 */
const HIDE = { lg: 'hidden @min-[56rem]:table-cell', xl: 'hidden @min-[63rem]:table-cell' }
const PHONE = {
  35: { hide: 'hidden @min-[35rem]:table-cell', only: '@min-[35rem]:hidden', nowrap: '@min-[35rem]:whitespace-nowrap' },
  40: { hide: 'hidden @min-[40rem]:table-cell', only: '@min-[40rem]:hidden', nowrap: '@min-[40rem]:whitespace-nowrap' },
  42: { hide: 'hidden @min-[42rem]:table-cell', only: '@min-[42rem]:hidden', nowrap: '@min-[42rem]:whitespace-nowrap' },
  45: { hide: 'hidden @min-[45rem]:table-cell', only: '@min-[45rem]:hidden', nowrap: '@min-[45rem]:whitespace-nowrap' },
}

/** A row that has a menu or can be opened needs a name: a screen reader tells the rows and their menus apart by it. */
type NamedRows<T> =
  | { rowActions?: undefined; onRowClick?: undefined; rowLabel?: undefined }
  | {
      /** Per-row actions, shown in a menu at the end of the row. */
      rowActions?: (row: T) => readonly RowAction[]
      /** Makes rows clickable (also reachable with the keyboard). */
      onRowClick?: (row: T) => void
      /** What the row is called: "order 345, buy AAPL". */
      rowLabel: (row: T) => string
    }

export type DataTableProps<T> = NamedRows<T> & {
  columns: readonly Column<T>[]
  /** Undefined while the first load is in flight. */
  rows: readonly T[] | undefined
  rowKey: (row: T, index: number) => string | number
  /** Names the table for assistive technology (rendered as a visually hidden caption). */
  caption: string
  loading?: boolean
  /** Pass the query error. It takes the place of rows that never loaded; what did load stays, also an empty list, with a line below. */
  error?: unknown
  onRetry?: () => void
  /** Shown when there are no rows: explain what to do next. */
  empty?: ReactNode
  /** Controlled sorting (server-side): pair with `onSortChange`. */
  sort?: SortState | null
  onSortChange?: (sort: SortState | null) => void
  /** Initial sort when uncontrolled (client-side). */
  defaultSort?: SortState
  pagination?: PaginationProps
  /**
   * The table has its phone layout, without the `md` columns and with the second lines, up to this width in rem (35 if
   * not given). A table whose `md` columns need more room says so here.
   */
  phoneBelow?: keyof typeof PHONE
  dense?: boolean
  /** Dim the rows while a background refetch takes long: tables that follow the prices would blink with every answer. */
  refreshing?: boolean
  skeletonRows?: number
  className?: string
}

export function DataTable<T>({
  columns,
  rows,
  rowKey,
  caption,
  loading = false,
  error,
  onRetry,
  empty,
  sort,
  onSortChange,
  defaultSort,
  rowActions,
  onRowClick,
  rowLabel,
  pagination,
  phoneBelow = 35,
  dense = false,
  refreshing = false,
  skeletonRows = 5,
  className,
}: DataTableProps<T>) {
  const { timeZone } = usePreferences()
  const controlled = sort !== undefined
  const [localSort, setLocalSort] = useState<SortState | null>(defaultSort ?? null)
  const activeSort = controlled ? sort : localSort

  const toggleSort = (column: Column<T>) => {
    const current = activeSort?.columnId === column.id ? activeSort.direction : null
    const next: SortState | null = current === null ? { columnId: column.id, direction: 'asc' } : current === 'asc' ? { columnId: column.id, direction: 'desc' } : null
    if (!controlled) setLocalSort(next)
    onSortChange?.(next)
  }

  const sortedRows = useMemo(() => {
    if (!rows) return rows
    // Controlled sorting means the server already ordered the rows.
    if (controlled || !activeSort) return rows
    const column = columns.find((candidate) => candidate.id === activeSort.columnId)
    if (!column?.sortValue) return rows
    const factor = activeSort.direction === 'asc' ? 1 : -1
    const accessor = column.sortValue
    return rows
      .map((row, index) => ({ row, index }))
      .sort((a, b) => compareValues(accessor(a.row), accessor(b.row)) * factor || a.index - b.index)
      .map((entry) => entry.row)
  }, [rows, columns, activeSort, controlled])

  const failed = Boolean(error) && rows === undefined
  const what = caption.charAt(0).toLowerCase() + caption.slice(1)
  const showSkeleton = (loading || rows === undefined) && !error && (rows === undefined || rows.length === 0)
  const isEmpty = !showSkeleton && sortedRows !== undefined && sortedRows.length === 0
  const phone = PHONE[phoneBelow]
  const hide = (column: Column<T>) => column.hideBelow && (column.hideBelow === 'md' ? phone.hide : HIDE[column.hideBelow])
  // On a small phone a few pixels decide whether the last column is cut off: only the edge of the card keeps its distance.
  const first = columns.find((column) => !column.hideBelow)
  const last = rowActions ? undefined : columns.findLast((column) => !column.hideBelow)
  const sidePad = (column?: Column<T>) => cn('px-1 @min-[22rem]:px-2', dense ? '@min-[24rem]:px-2.5' : '@min-[24rem]:px-3', column && column === first && '@max-[22rem]:pl-2', column && column === last && '@max-[22rem]:pr-2')
  const linePad = dense ? 'py-1' : 'py-2'

  const body = useFittingWords()

  return (
    <div className={cn('@container min-w-0', className)}>
      <div className="relative w-full overflow-x-auto">
        <table className="w-full border-collapse text-sm" aria-busy={loading || refreshing || undefined}>
          <caption className="sr-only">{caption}</caption>
          <thead className="bg-surface-2 text-xs text-muted">
            <tr className="border-b border-line">
              {columns.map((column) => {
                const sortable = Boolean(column.sortValue) || column.sortable === true
                const direction = activeSort?.columnId === column.id ? activeSort.direction : null
                const align = column.align ?? 'left'
                const header = column.times && !isSameClock(timeZone) ? <>{column.header} <span className="font-normal">({zoneLabel(timeZone)})</span></> : column.header
                return (
                  <th
                    key={column.id}
                    scope="col"
                    aria-sort={sortable ? (direction === 'asc' ? 'ascending' : direction === 'desc' ? 'descending' : 'none') : undefined}
                    style={column.width ? { width: column.width } : undefined}
                    className={cn('h-8 font-medium', column.times ? 'py-1' : 'whitespace-nowrap', sidePad(column), ALIGN[align], hide(column))}
                  >
                    {sortable ? (
                      <button
                        type="button"
                        onClick={() => toggleSort(column)}
                        className={cn('inline-flex items-center gap-1 rounded-xs font-medium hover:text-fg', ALIGN[align], align === 'right' && 'flex-row-reverse', direction && 'text-fg')}
                      >
                        <span>{header}</span>
                        {direction === 'asc' ? <ArrowUpIcon size={12} /> : direction === 'desc' ? <ArrowDownIcon size={12} /> : <ChevronsUpDownIcon size={12} className="opacity-60" />}
                        <span className="sr-only">{direction === 'asc' ? ', sorted ascending' : direction === 'desc' ? ', sorted descending' : ', not sorted'}</span>
                      </button>
                    ) : (
                      header
                    )}
                  </th>
                )
              })}
              {rowActions ? (
                <th scope="col" className="h-8 w-10 px-2">
                  <span className="sr-only">Actions</span>
                </th>
              ) : null}
            </tr>
          </thead>
          <tbody ref={body} className={cn('[&_[data-long-word]]:wrap-anywhere [&_td_*]:[overflow-wrap:inherit]', refreshing && 'opacity-60 transition-opacity delay-400')}>
            {showSkeleton
              ? Array.from({ length: skeletonRows }, (_, rowIndex) => (
                  <tr key={`s${rowIndex}`} className="border-b border-line last:border-b-0" data-testid="skeleton-row">
                    {(rowActions ? [...columns, undefined] : columns).map((column, cellIndex) => (
                      <td key={cellIndex} className={cn(sidePad(column), linePad, column && hide(column))}>
                        <Skeleton className="h-3.5" style={{ width: `${55 + ((rowIndex * 7 + cellIndex * 13) % 40)}%` }} />
                      </td>
                    ))}
                  </tr>
                ))
              : null}
            {!showSkeleton && !failed
              ? sortedRows?.map((row, index) => {
                  const actions = rowActions?.(row) ?? []
                  const clickable = Boolean(onRowClick)
                  return (
                    <tr
                      key={rowKey(row, index)}
                      className={cn('border-b border-line last:border-b-0', clickable && 'cursor-pointer hover:bg-surface-2')}
                      onClick={clickable ? () => onRowClick?.(row) : undefined}
                      onKeyDown={
                        clickable
                          ? (event) => {
                              if (event.target === event.currentTarget && (event.key === 'Enter' || event.key === ' ')) {
                                event.preventDefault()
                                onRowClick?.(row)
                              }
                            }
                          : undefined
                      }
                      tabIndex={clickable ? 0 : undefined}
                      aria-label={clickable ? rowLabel?.(row) : undefined}
                    >
                      {columns.map((column) => {
                        const align = column.align ?? 'left'
                        return (
                          <td key={column.id} className={cn(sidePad(column), linePad, 'align-middle', ALIGN[align], align === 'right' && 'tnum', column.nowrap && (column.times ? phone.nowrap : 'whitespace-nowrap'), hide(column))}>
                            {column.times ? <ZoneNamedContext value>{column.cell(row, index)}</ZoneNamedContext> : column.cell(row, index)}
                            {column.narrow ? <span className={cn('block text-xs whitespace-normal text-muted', phone.only)}>{column.narrow(row)}</span> : null}
                          </td>
                        )
                      })}
                      {rowActions ? (
                        <td className={cn(dense ? 'px-1.5 py-0.5' : 'px-2 py-1', 'text-right')} onClick={(event) => event.stopPropagation()} onKeyDown={(event) => event.stopPropagation()}>
                          {actions.length > 0 ? (
                            <DropdownMenu
                              trigger={<IconButton ref={keepPlace} label={`Actions: ${rowLabel?.(row) ?? ''}`} icon={<MoreIcon size={16} />} size="sm" />}
                              items={actions.map<MenuItem>((action) => ({ label: action.label, icon: action.icon, onSelect: action.onSelect, tone: action.tone, disabled: action.disabled }))}
                            />
                          ) : null}
                        </td>
                      ) : null}
                    </tr>
                  )
                })
              : null}
          </tbody>
        </table>
      </div>
      {failed ? <ErrorState error={error} onRetry={onRetry} title={`Could not load ${what}`} compact /> : null}
      {error && !failed ? (
        <RefreshLine onRetry={onRetry} retrying={refreshing} className="border-t border-line px-3 py-1">
          {`Could not refresh ${what}`}
        </RefreshLine>
      ) : null}
      {isEmpty ? (empty ?? <EmptyState title="Nothing here yet" compact />) : null}
      {pagination && !failed && (pagination.hasNext || pagination.hasPrevious || pagination.onPageSizeChange) ? (
        <Pagination {...pagination} className={cn('border-t border-line px-3 py-2', pagination.className)} />
      ) : null}
    </div>
  )
}
