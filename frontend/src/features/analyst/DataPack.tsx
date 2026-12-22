/**
 * "Data used": the data pack the platform prepared and the model saw, shown section by section. Values are
 * platform data; text marked untrusted came from outside (names, descriptions, headlines) and is shown as
 * plain text, never as markup.
 */
import { createContext, useContext } from 'react'

import { CodeBlock, Table, TBody, Td, Th, THead, Time, Tr } from '@/ui'

type Json = unknown

function isRecord(value: Json): value is Record<string, Json> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isUntrusted(value: Json): value is { untrusted: true; text: string } {
  return isRecord(value) && value.untrusted === true && typeof value.text === 'string'
}

function isTable(value: Json): value is { columns: string[]; rows: Json[][] } {
  return isRecord(value) && Array.isArray(value.columns) && Array.isArray(value.rows)
}

export function humanize(key: string): string {
  return key.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase())
}

export function scalarText(value: Json): string {
  if (value === null || value === undefined || value === '') return 'Not available'
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (typeof value === 'number') return Number.isInteger(value) ? String(value) : String(Number(value.toPrecision(6)))
  if (isUntrusted(value)) return value.text
  return typeof value === 'string' ? value : JSON.stringify(value)
}

const INSTANT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})$/

/** The pack belongs to a replay world, whose times are simulated. */
const SimulatedContext = createContext(false)

function Scalar({ value }: { value: Json }) {
  const simulated = useContext(SimulatedContext)
  return typeof value === 'string' && INSTANT.test(value) ? <Time value={value} world={simulated} /> : scalarText(value)
}

/** Flatten nested objects of scalars into dotted rows: `returns.1w`. */
export function flattenRows(value: Record<string, Json>, prefix = ''): { key: string; value: Json }[] {
  const rows: { key: string; value: Json }[] = []
  for (const [key, entry] of Object.entries(value)) {
    const name = prefix ? `${prefix} · ${humanize(key).toLowerCase()}` : humanize(key)
    if (isRecord(entry) && !isUntrusted(entry) && !isTable(entry)) rows.push(...flattenRows(entry, name))
    else if (!isTable(entry) && !(Array.isArray(entry) && entry.some((item) => isRecord(item)))) rows.push({ key: name, value: Array.isArray(entry) ? entry.map(scalarText).join(', ') || 'None' : entry })
  }
  return rows
}

function Rows({ value }: { value: Record<string, Json> }) {
  const rows = flattenRows(value)
  if (rows.length === 0) return null
  return (
    <dl className="grid grid-cols-1 gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
      {rows.map((row) => (
        <div key={row.key} className="flex min-w-0 justify-between gap-3 border-b border-line py-1">
          <dt className="text-muted">{row.key}</dt>
          <dd className="min-w-0 text-right break-words tabular-nums">
            <Scalar value={row.value} />
            {isUntrusted(row.value) ? <span className="ml-1 text-xs text-muted">(external text)</span> : null}
          </dd>
        </div>
      ))}
    </dl>
  )
}

function Grid({ caption, columns, rows }: { caption: string; columns: string[]; rows: Json[][] }) {
  return (
    <div className="max-h-72 overflow-auto rounded-md border border-line">
      <Table>
        <caption className="sr-only">{caption}</caption>
        <THead>
          <Tr>
            {columns.map((column, index) => (
              <Th key={column} align={index === 0 ? 'left' : 'right'}>
                {humanize(column)}
              </Th>
            ))}
          </Tr>
        </THead>
        <TBody>
          {rows.map((row, rowIndex) => (
            // oxlint-disable-next-line react/no-array-index-key -- rows of a fixed snapshot
            <Tr key={rowIndex}>
              {columns.map((column, index) => (
                <Td key={column} align={index === 0 ? 'left' : 'right'} className="tabular-nums">
                  <Scalar value={row[index]} />
                </Td>
              ))}
            </Tr>
          ))}
        </TBody>
      </Table>
    </div>
  )
}

function Section({ name, value }: { name: string; value: Json }) {
  let body
  if (isTable(value)) body = <Grid caption={humanize(name)} columns={value.columns} rows={value.rows} />
  else if (Array.isArray(value)) {
    body =
      value.length === 0 ? (
        <p className="text-sm text-muted">None.</p>
      ) : value.every((item) => isRecord(item) && !isUntrusted(item)) ? (
        <ul className="flex flex-col gap-2">
          {value.map((item, index) => (
            // oxlint-disable-next-line react/no-array-index-key -- items of a fixed snapshot
            <li key={index} className="rounded-md border border-line p-2">
              <Rows value={item as Record<string, Json>} />
            </li>
          ))}
        </ul>
      ) : (
        <ul className="list-disc space-y-1 pl-5 text-sm">
          {value.map((item, index) => (
            // oxlint-disable-next-line react/no-array-index-key -- items of a fixed snapshot
            <li key={index} className="break-words">
              <Scalar value={item} />
            </li>
          ))}
        </ul>
      )
  } else if (isRecord(value) && !isUntrusted(value)) {
    const nested = Object.entries(value).filter(([, entry]) => isTable(entry) || (Array.isArray(entry) && entry.some((item) => isRecord(item))))
    body =
      Object.keys(value).length === 0 ? (
        <p className="text-sm text-muted">Not available for this instrument.</p>
      ) : (
        <div className="flex flex-col gap-2">
          <Rows value={value} />
          {nested.map(([key, entry]) => (
            <Section key={key} name={key} value={entry} />
          ))}
        </div>
      )
  } else body = <p className="text-sm break-words"><Scalar value={value} /></p>
  return (
    <section className="flex min-w-0 flex-col gap-1.5">
      <h4 className="text-sm font-semibold">{humanize(name)}</h4>
      {body}
    </section>
  )
}

export function DataPack({ pack, simulated }: { pack: Record<string, unknown>; simulated: boolean }) {
  const entries = Object.entries(pack)
  if (entries.length === 0) return <p className="text-sm text-muted">The data pack is stored when the analysis starts running.</p>
  return (
    <div className="flex flex-col gap-5">
      <SimulatedContext value={simulated}>
        {entries.map(([key, value]) => (
          <Section key={key} name={key} value={value} />
        ))}
      </SimulatedContext>
      <details className="rounded-md border border-line px-3 py-2">
        <summary className="cursor-pointer text-sm font-medium">Raw data pack (JSON)</summary>
        <div className="mt-2">
          <CodeBlock code={JSON.stringify(pack, null, 2)} language="json" maxHeight="24rem" />
        </div>
      </details>
    </div>
  )
}
