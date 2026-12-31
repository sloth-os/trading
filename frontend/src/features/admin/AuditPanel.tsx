/** The audit log: who did what to which record, newest first. Read-only. */

import { useDebounce } from '@/lib/hooks'
import { useKept } from '@/lib/kept'
import { Card, DataTable, EmptyState, Input, SearchIcon, Time, useCursorPagination, type Column } from '@/ui'

import { useAudit, type AuditEntry } from './api'
import { UserName } from './UserName'

/** Details of an entry as short "key: value" text; the server never stores secrets in it. */
export function auditDetails(meta: Record<string, unknown>): string {
  return Object.entries(meta)
    .map(([key, value]) => `${key}: ${typeof value === 'object' && value !== null ? JSON.stringify(value) : String(value)}`)
    .join(' · ')
}

/** `admin.password_reset`; in a narrow column the line breaks after the dot. */
function Action({ name }: { name: string }) {
  const dot = name.indexOf('.') + 1
  return (
    <span className="font-mono text-xs">
      {name.slice(0, dot)}
      <wbr />
      {name.slice(dot)}
    </span>
  )
}

function Target({ entry }: { entry: AuditEntry }) {
  if (!entry.target_type) return <span className="text-muted">None</span>
  return entry.target_type === 'user' ? <UserName id={entry.target_id} name={entry.target_name} /> : `${entry.target_type} ${entry.target_id}`.trim()
}

/** Who did it. A failed sign-in was done by whoever sat there: the entry names the account they tried. */
function Actor({ entry }: { entry: AuditEntry }) {
  const failed = entry.action === 'user.login_failed'
  if (entry.user_id !== null) {
    const user = <UserName id={entry.user_id} name={entry.username} />
    return failed ? <span className="text-muted">Somebody, as {user}</span> : user
  }
  if (entry.action === 'user.delete') return <Target entry={entry} /> // everybody deletes their own account
  const { more_addresses, unknown_name, command_line } = entry.meta
  // What a user did stays when the user is deleted, but without the number.
  const who = more_addresses ? 'Many addresses' : unknown_name ? 'Unknown name' : command_line ? 'Command line' : failed ? 'Somebody, as a deleted user' : 'Deleted user'
  return <span className="text-muted">{who}</span>
}

export function AuditPanel() {
  const [text, setText] = useKept('audit: action', '')
  const action = useDebounce(text.trim(), 300)
  const pager = useCursorPagination('audit', 50)
  const audit = useAudit({ action, cursor: pager.cursor, limit: pager.limit })

  const columns: Column<AuditEntry>[] = [
    { id: 'ts', header: 'When', nowrap: true, times: true, cell: (row) => <Time value={row.ts} seconds /> },
    { id: 'action', header: 'Action', cell: (row) => <Action name={row.action} />, narrow: (row) => (row.target_type ? <Target entry={row} /> : null) },
    { id: 'user', header: 'By', cell: (row) => <Actor entry={row} /> },
    { id: 'target', header: 'Target', hideBelow: 'md', cell: (row) => <Target entry={row} /> },
    { id: 'details', header: 'Details', hideBelow: 'lg', cell: (row) => <span className="text-xs text-muted">{auditDetails(row.meta)}</span> },
    { id: 'ip', header: 'Address', hideBelow: 'lg', nowrap: true, cell: (row) => (row.ip ? <span className="font-mono text-xs">{row.ip}</span> : <span className="text-muted">None</span>) },
  ]

  return (
    <Card
      title="Audit log"
      description="Sign-ins and failed attempts (counted per account, address and quarter of an hour), account and role changes, provider and settings changes. Entries cannot be edited or removed here."
      actions={
        <div className="w-56">
          <Input aria-label="Filter by action" placeholder="Action, e.g. login" prefix={<SearchIcon size={14} />} controlSize="sm" value={text} onChange={(event) => { setText(event.target.value); pager.reset() }} />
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
