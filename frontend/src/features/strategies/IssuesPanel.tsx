/** The validation summary of the editor: every issue with its path, linked to the form field it is about. */
import { Badge, Button, Card, ErrorIcon, ErrorState, Spinner, SuccessIcon, WarningIcon } from '@/ui'

import { countIssues, pathLabel, sectionOf } from './spec'
import type { Issue } from './types'

export interface IssuesPanelProps {
  issues: readonly Issue[]
  /** A validation request is on its way (or the debounce is waiting). */
  pending: boolean
  /** The validator has answered at least once. */
  checked: boolean
  error?: unknown
  onRetry?: () => void
  /** The JSON text does not parse: validation is on hold. */
  blocked?: boolean
  onGoTo: (issue: Issue) => void
}

export function IssuesPanel({ issues, pending, checked, error, onRetry, blocked = false, onGoTo }: IssuesPanelProps) {
  const { errors, warnings } = countIssues(issues)
  const status = blocked ? (
    <Badge tone="danger" icon>
      JSON does not parse
    </Badge>
  ) : pending ? (
    <span className="inline-flex items-center gap-1.5 text-xs text-muted" role="status">
      <Spinner size={12} /> Checking…
    </span>
  ) : !checked ? null : errors > 0 ? (
    <Badge tone="danger" icon>
      {errors} {errors === 1 ? 'error' : 'errors'}
    </Badge>
  ) : warnings > 0 ? (
    <Badge tone="warning" icon>
      Valid, {warnings} {warnings === 1 ? 'warning' : 'warnings'}
    </Badge>
  ) : (
    <Badge tone="success" icon>
      Valid
    </Badge>
  )
  return (
    <Card title="Validation" actions={status} as="section" aria-label="Validation">
      {blocked ? (
        <p className="text-sm text-muted">Fix the syntax error in the JSON view; the strategy is checked again as soon as the text parses.</p>
      ) : error ? (
        <ErrorState compact error={error} title="Could not validate the strategy" onRetry={onRetry} />
      ) : !checked ? (
        <p className="text-sm text-muted">Checking the strategy…</p>
      ) : issues.length === 0 ? (
        <p className="flex items-center gap-2 text-sm text-fg">
          <SuccessIcon size={16} className="text-success" /> No problems found. The strategy can be saved and run.
        </p>
      ) : (
        <ul className="flex flex-col divide-y divide-line" aria-label="Validation issues">
          {issues.map((issue, index) => (
            <li key={`${issue.path}-${index}`} className="flex items-start gap-2 py-2 first:pt-0 last:pb-0">
              {issue.level === 'error' ? <ErrorIcon size={16} className="mt-0.5 shrink-0 text-danger" /> : <WarningIcon size={16} className="mt-0.5 shrink-0 text-warning" />}
              <div className="min-w-0 flex-1">
                <p className="text-xs text-muted">
                  <span className="font-medium text-fg">{issue.level === 'error' ? 'Error' : 'Warning'}</span> · {sectionOf(issue.path)} · <span className="font-mono">{pathLabel(issue.path)}</span>
                </p>
                <p className="text-sm break-words text-fg">{issue.message}</p>
              </div>
              <Button size="sm" variant="ghost" onClick={() => onGoTo(issue)} aria-label={`Go to ${pathLabel(issue.path)}`}>
                Go to field
              </Button>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}
