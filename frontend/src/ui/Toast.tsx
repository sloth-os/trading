/** Toasts: short, non-blocking confirmations and errors. `useToast()` works anywhere below `ToastProvider`. */
import { Toast as RToast } from 'radix-ui'
import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react'

import { ApiError, NO_ANSWER, errorMessage } from '@/lib/api/errors'
import { cn } from '@/lib/cn'

import { CloseIcon, ErrorIcon, InfoIcon, SuccessIcon, WarningIcon } from './icons'

export type ToastTone = 'info' | 'success' | 'warning' | 'danger'

export interface ToastOptions {
  title: ReactNode
  description?: ReactNode
  tone?: ToastTone
  /** Milliseconds on screen; errors stay longer by default. */
  duration?: number
  action?: { label: string; onClick: () => void }
}

export interface ToastApi {
  toast: (options: ToastOptions) => number
  success: (title: ReactNode, description?: ReactNode) => number
  info: (title: ReactNode, description?: ReactNode) => number
  /**
   * Show a failure. An `ApiError` contributes its message and error code; one without an answer says that instead of `title`,
   * with `unsure`: what may have happened and where to look.
   */
  error: (title: ReactNode, error?: unknown, unsure?: string) => number
  dismiss: (id: number) => void
  /** Dismiss all that are shown. */
  clear: () => void
}

interface ToastEntry extends ToastOptions {
  id: number
}

const noop: ToastApi = { toast: () => 0, success: () => 0, info: () => 0, error: () => 0, dismiss: () => {}, clear: () => {} }
const ToastContext = createContext<ToastApi>(noop)

const ICONS = { info: InfoIcon, success: SuccessIcon, warning: WarningIcon, danger: ErrorIcon } as const
const ICON_TONE = { info: 'text-accent-text', success: 'text-success', warning: 'text-warning', danger: 'text-danger' } as const

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastEntry[]>([])
  const nextId = useRef(1)

  const dismiss = useCallback((id: number) => setToasts((list) => list.filter((entry) => entry.id !== id)), [])
  const clear = useCallback(() => setToasts([]), [])
  const toast = useCallback((options: ToastOptions) => {
    const id = nextId.current++
    // Keep the stack short: the oldest toast makes room.
    setToasts((list) => [...list.slice(-2), { ...options, id }])
    return id
  }, [])

  const api = useMemo<ToastApi>(
    () => ({
      toast,
      dismiss,
      clear,
      success: (title, description) => toast({ title, description, tone: 'success' }),
      info: (title, description) => toast({ title, description, tone: 'info' }),
      error: (title, error, unsure = NO_ANSWER.message) => {
        if (error instanceof ApiError && error.maybeDone) return toast({ title: NO_ANSWER.title, description: unsure, tone: 'danger' })
        const detail = error === undefined ? undefined : errorMessage(error)
        const code = error instanceof ApiError ? ` (${error.code})` : ''
        return toast({ title, description: detail ? `${detail}${code}` : undefined, tone: 'danger' })
      },
    }),
    [toast, dismiss, clear],
  )

  return (
    <ToastContext.Provider value={api}>
      <RToast.Provider swipeDirection="right" label="Notification">
        {children}
        {toasts.map((entry) => {
          const tone = entry.tone ?? 'info'
          const Icon = ICONS[tone]
          return (
            <RToast.Root
              key={entry.id}
              type={tone === 'danger' ? 'foreground' : 'background'}
              duration={entry.duration ?? (tone === 'danger' ? 9000 : 5000)}
              onOpenChange={(open) => {
                if (!open) dismiss(entry.id)
              }}
              className="flex animate-pop-in items-start gap-2.5 rounded-lg border border-line bg-surface p-3 shadow-md"
            >
              <Icon size={18} className={cn('mt-0.5', ICON_TONE[tone])} />
              <div className="min-w-0 flex-1">
                <RToast.Title className="text-sm font-medium text-fg">{entry.title}</RToast.Title>
                {entry.description ? <RToast.Description className="mt-0.5 text-sm break-words text-muted">{entry.description}</RToast.Description> : null}
                {entry.action ? (
                  <RToast.Action altText={entry.action.label} asChild>
                    <button type="button" onClick={entry.action.onClick} className="mt-1.5 text-sm font-medium text-accent-text hover:underline">
                      {entry.action.label}
                    </button>
                  </RToast.Action>
                ) : null}
              </div>
              <RToast.Close aria-label="Dismiss" className="rounded-sm p-0.5 text-muted hover:bg-surface-2 hover:text-fg">
                <CloseIcon size={14} />
              </RToast.Close>
            </RToast.Root>
          )
        })}
        {/* Above overlays and drawers, below dialogs: a late confirmation must not cover a dialog's buttons. */}
        <RToast.Viewport className="fixed right-0 bottom-0 z-[45] m-0 flex w-[min(24rem,100vw)] list-none flex-col gap-2 p-4 outline-none" />
      </RToast.Provider>
    </ToastContext.Provider>
  )
}

/** Outside a provider (isolated tests) the functions do nothing. */
export function useToast(): ToastApi {
  return useContext(ToastContext)
}
