/** The audit log: who did what to which record, newest first. Read-only. */
import { useState } from 'react'

import { useDebounce } from '@/lib/hooks'
import { Card, DataTable, EmptyState, Input, SearchIcon, Time, useCursorPagination, type Column } from '@/ui'

import { useAudit, type AuditEntry } from './api'

/** Details of an entry as short "key: value" text; the server never stores secrets in it. */
export function auditDetails(meta: Record<string, unknown>): string {
  return Object.entries(meta)
    .map(([key, value]) => `${key}: ${typeof value === 'object' && value !== null ? JSON.stringify(value) : String(value)}`)
    .join(' · ')
}

/** Who did it. A failed sign-in was done by whoever sat there: the entry names the account they tried. */
function Actor({ entry }: { entry: AuditEntry }) {
  if (entry.action === 'user.login_failed') {
    const who = entry.user_id !== null ? `Somebody, as user ${entry.user_id}` : entry.meta.more_addresses ? 'Many addresses' : 'Unknown name'
    return <span className="text-muted">{who}</span>
  }
  return entry.user_id === null ? <span className="text-muted">System</span> : `User ${entry.user_id}`
}

export function AuditPanel() {
  const [text, setText] = useState('')
  const action = useDebounce(text.trim(), 300)
  const pager = useCursorPagination(50)
  const audit = useAudit({ action, cursor: pager.cursor, limit: pager.limit })

  const columns: Column<AuditEntry>[] = [
    { id: 'ts', header: 'When', nowrap: true, times: true, cell: (row) => <Time value={row.ts} seconds /> },
    { id: 'action', header: 'Action', cell: (row) => <span className="font-mono text-xs">{row.action}</span> },
    { id: 'user', header: 'By', nowrap: true, cell: (row) => <Actor entry={row} /> },
    { id: 'target', header: 'Target', hideBelow: 'md', cell: (row) => (row.target_type ? `${row.target_type} ${row.target_id}`.trim() : <span className="text-muted">None</span>) },
    { id: 'details', header: 'Details', hideBelow: 'lg', cell: (row) => <span className="text-xs break-words text-muted">{auditDetails(row.meta)}</span> },
    { id: 'ip', header: 'Address', hideBelow: 'lg', nowrap: true, cell: (row) => (row.ip ? <span className="font-mono text-xs">{row.ip}</span> : <span className="text-muted">None</span>) },
  ]

  return (
    <Card
      title="Audit log"
      description="Sign-ins and failed attempts (counted per account, address and quarter of an hour), account and role changes, provider and settings changes. Entries cannot be edited or removed here."
      actions={
        <div className="w-56">
          <Input aria-label="Filter by action" placeholder="Action, e.g. user.login" prefix={<SearchIcon size={14} />} controlSize="sm" value={text} onChange={(event) => { setText(event.target.value); pager.reset() }} />
        </div>
      }
      flush
    >
      <DataTable
        caption="Audit log"
        columns={columns}
        rows={audit.data?.items}
        rowKey={(row) => row.id}
        loading={audit.isPending}
        refreshing={audit.isFetching && audit.isPlaceholderData}
        error={audit.error}
        onRetry={() => void audit.refetch()}
        empty={<EmptyState compact title={action ? `No entry for “${action}”` : 'Nothing has been recorded yet'} />}
        pagination={pager.bind(audit.data, audit.isFetching)}
      />
    </Card>
  )
}
