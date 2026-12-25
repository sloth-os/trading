import { Component, type ErrorInfo, type ReactNode } from 'react'
import { isRouteErrorResponse, useLocation, useNavigate, useRouteError } from 'react-router'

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

/** What Chrome, Firefox and Safari say when the code of a page cannot be fetched, and the build when its styles cannot. */
const CODE_MISSING = /dynamically imported module|importing a module script|unable to preload css/i

/** Everything is loaded anew then: some browsers keep a failed import, and an updated server has other files. */
const NOT_LOADED = new Error('The connection was interrupted, or the server has been updated. Check your connection, then try again: the whole page is loaded anew.')

export function PageCrash({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const reload = () => window.location.reload()
  if (error instanceof Error && CODE_MISSING.test(error.message)) {
    return <ErrorState error={NOT_LOADED} title="This part of the application could not be loaded" onRetry={reload} className="py-8" />
  }
  return (
    <div className="flex flex-col items-center gap-2 py-8">
      <ErrorState error={error} title="This page ran into a problem" onRetry={onRetry} />
      <Button variant="link" onClick={reload}>
        Reload the application
      </Button>
    </div>
  )
}

function useShownError(): unknown {
  const error = useRouteError()
  return isRouteErrorResponse(error) ? new Error(`${error.status} ${error.statusText}`) : error
}

/** `errorElement` of the router: loader and render errors that escape a page. */
export function RouteError() {
  return (
    <main className="flex min-h-dvh items-center justify-center bg-bg p-6">
      <PageCrash error={useShownError()} />
    </main>
  )
}

/** `errorElement` of every page inside the shell: the header, the navigation and the tabs of a section stay. */
export function PageError() {
  const error = useShownError()
  const navigate = useNavigate()
  const location = useLocation()
  // The same address once more: the page starts anew.
  return <PageCrash error={error} onRetry={() => void navigate(location, { replace: true, state: location.state })} />
}
