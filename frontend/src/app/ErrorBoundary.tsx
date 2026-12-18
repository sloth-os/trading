import { Component, type ErrorInfo, type ReactNode } from 'react'
import { isRouteErrorResponse, useRouteError } from 'react-router'

import { Button, ErrorState } from '@/ui'

interface Props {
  children: ReactNode
  /** Changing this value clears a caught error (pass the location key so navigation recovers the page). */
  resetKey?: string
  /** Replace the default message. */
  fallback?: (error: unknown, reset: () => void) => ReactNode
}

interface State {
  error: unknown
  failed: boolean
  resetKey: string | undefined
}

/** Keeps a rendering failure inside the page area: the shell stays usable and the user can retry or leave. */
export class ErrorBoundary extends Component<Props, State> {
  override state: State = { error: null, failed: false, resetKey: this.props.resetKey }

  static getDerivedStateFromError(error: unknown): Partial<State> {
    return { error, failed: true }
  }

  static getDerivedStateFromProps(props: Props, state: State): Partial<State> | null {
    if (props.resetKey !== state.resetKey) return { error: null, failed: false, resetKey: props.resetKey }
    return null
  }

  override componentDidCatch(error: unknown, info: ErrorInfo): void {
    console.error('A page failed to render', error, info.componentStack)
  }

  reset = (): void => {
    this.setState({ error: null, failed: false })
  }

  override render(): ReactNode {
    if (!this.state.failed) return this.props.children
    if (this.props.fallback) return this.props.fallback(this.state.error, this.reset)
    return <PageCrash error={this.state.error} onRetry={this.reset} />
  }
}

export function PageCrash({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  return (
    <div className="flex flex-col items-center gap-2 py-8">
      <ErrorState error={error} title="This page ran into a problem" onRetry={onRetry} />
      <Button variant="link" onClick={() => window.location.reload()}>
        Reload the application
      </Button>
    </div>
  )
}

/** `errorElement` of the router: loader and render errors that escape a page. */
export function RouteError() {
  const error = useRouteError()
  const shown = isRouteErrorResponse(error) ? new Error(`${error.status} ${error.statusText}`) : error
  return (
    <main className="flex min-h-dvh items-center justify-center bg-bg p-6">
      <PageCrash error={shown} />
    </main>
  )
}
