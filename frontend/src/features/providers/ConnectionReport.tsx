/** The outcome of a connection test: what happened, and the server's hint for that class of failure. */
import { Button, Callout } from '@/ui'

import type { ConnectionResult } from './api'
import { failureTitle } from './form'

export function ConnectionReport({ result, onUseUrl }: { result: ConnectionResult; onUseUrl?: (url: string) => void }) {
  if (result.ok) {
    return (
      <Callout tone={result.degraded.length > 0 ? 'warning' : 'success'} title={`Connected${result.model ? ` to ${result.model}` : ''} in ${result.latency_ms} ms`}>
        <p className="break-all">
          Request URL: <code className="font-mono text-xs">{result.request_url}</code>
        </p>
        {result.note ? <p className="mt-1">{result.note}</p> : null}
        {result.degraded.length > 0 ? <p className="mt-1">Sent without: {result.degraded.join(', ')}. The endpoint does not accept these parameters; this is remembered.</p> : null}
      </Callout>
    )
  }
  return (
    <Callout tone="danger" title={failureTitle(result)}>
      {result.hint ? <p className="font-medium">{result.hint}</p> : null}
      {result.message ? <p className="mt-1 break-words text-muted">{result.message}</p> : null}
      {result.request_url ? (
        <p className="mt-1 break-all text-muted">
          Request URL: <code className="font-mono text-xs">{result.request_url}</code>
        </p>
      ) : null}
      {result.suggested_base_url && onUseUrl ? (
        <p className="mt-2 flex flex-wrap items-center gap-2">
          <span className="break-all">
            Did you mean <code className="font-mono text-xs">{result.suggested_base_url}</code>?
          </span>
          <Button size="sm" onClick={() => onUseUrl(result.suggested_base_url as string)}>
            Use this URL
          </Button>
        </p>
      ) : null}
    </Callout>
  )
}
