/** Dialog, ConfirmDialog, Drawer, Tooltip, DropdownMenu and Tabs on Radix primitives. */
import { AlertDialog as RAlert, Dialog as RDialog, DropdownMenu as RMenu, Tabs as RTabs, Tooltip as RTooltip } from 'radix-ui'
import { createContext, useCallback, useContext, useInsertionEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from 'react'

import { errorMessage } from '@/lib/api/errors'
import { cn } from '@/lib/cn'
import { useCurrentInView } from '@/lib/hooks/useCurrentInView'

import { Button, IconButton } from './Button'
import { Callout } from './Display'
import { CheckIcon, CloseIcon } from './icons'

const OVERLAY = 'fixed inset-0 z-40 bg-overlay animate-fade-in'
const DIALOG_SIZES = { sm: 'max-w-sm', md: 'max-w-lg', lg: 'max-w-2xl', xl: 'max-w-4xl' } as const

/** The control of the page that the last overlay was opened from, for overlays that follow one another. */
let pageOrigin: HTMLElement | null = null

/** The control that has the focus; for the item of a menu, which is about to close, the button of that menu. */
function focusedControl(): HTMLElement | null {
  const active = document.activeElement
  if (!(active instanceof HTMLElement) || active === document.body) return null
  const button = active.closest('[role=menu]')?.getAttribute('aria-labelledby')
  return button ? document.getElementById(button) : active
}

/**
 * Give the focus back when an overlay closes. The primitives do so only for overlays with a trigger of their own;
 * ours are opened by state, and without this the keyboard would start again at the top of the page.
 */
function useReturnFocus(open: boolean): (event: Event) => void {
  const origin = useRef<HTMLElement | null>(null)
  // The only effect that runs before a field of the new content takes the focus (`autoFocus`).
  useInsertionEffect(() => {
    if (!open) return
    origin.current = focusedControl()
    if (origin.current && !origin.current.closest('[role=dialog], [role=alertdialog]')) pageOrigin = origin.current
  }, [open])
  return useCallback((event) => {
    event.preventDefault()
    // Whoever closed the overlay may have moved the focus on purpose.
    if (document.activeElement && document.activeElement !== document.body) return
    // After an overlay that led to another page: the content of that page.
    for (const target of [origin.current, pageOrigin, document.getElementById('main')]) {
      target?.focus()
      // A control that is gone or disabled by now takes no focus.
      if (target && document.activeElement === target) return
    }
  }, [])
}

/**
 * Start in the field a dialog is about: the one marked with `autoFocus`, else the first that takes text or a choice.
 * `autoFocus` alone does not last in a dialog that was opened from a menu, which takes the focus back while it closes.
 */
function focusField(event: Event): boolean {
  const dialog = event.currentTarget as HTMLElement
  const fields = dialog.querySelectorAll<HTMLElement>('input:not([type=checkbox], [type=radio], [type=file]), select, textarea')
  for (const field of [...dialog.querySelectorAll<HTMLElement>('[data-autofocus]'), ...fields]) {
    // The number of rows of a list is not what the dialog asks for.
    if (field.closest('nav')) continue
    field.focus()
    // A field that is hidden or disabled takes no focus.
    if (document.activeElement !== field) continue
    // The next key replaces the text of one line; a longer one is there to be continued.
    if (field instanceof HTMLInputElement) field.select()
    event.preventDefault()
    return true
  }
  return false
}

export interface DialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  title: ReactNode
  description?: ReactNode
  size?: keyof typeof DIALOG_SIZES
  /** Buttons at the bottom, right aligned. */
  footer?: ReactNode
  /** Keep the dialog open when the backdrop is clicked or Escape is pressed (unsaved work, one-time secrets). */
  modalOnly?: boolean
  children?: ReactNode
}

export function Dialog({ open, onOpenChange, title, description, size = 'md', footer, modalOnly = false, children }: DialogProps) {
  const returnFocus = useReturnFocus(open)
  const startFocus = (event: Event) => {
    if (focusField(event) || !modalOnly) return
    // What is shown only once must not go with the next Enter or space: no button has the focus.
    event.preventDefault()
    ;(event.currentTarget as HTMLElement).focus()
  }
  return (
    <RDialog.Root open={open} onOpenChange={onOpenChange}>
      <RDialog.Portal>
        <RDialog.Overlay className={OVERLAY} />
        <RDialog.Content
          {...(description ? {} : { 'aria-describedby': undefined })}
          onOpenAutoFocus={startFocus}
          onCloseAutoFocus={returnFocus}
          onPointerDownOutside={modalOnly ? (event) => event.preventDefault() : undefined}
          onEscapeKeyDown={modalOnly ? (event) => event.preventDefault() : undefined}
          className={cn(
            'fixed top-1/2 left-1/2 z-50 flex max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2 flex-col',
            'animate-pop-in rounded-xl border border-line bg-surface shadow-lg outline-none',
            DIALOG_SIZES[size],
          )}
        >
          <header className="flex items-start justify-between gap-4 border-b border-line px-5 py-4">
            <div className="min-w-0">
              <RDialog.Title className="text-base font-semibold text-fg">{title}</RDialog.Title>
              {description ? <RDialog.Description className="mt-1 text-sm text-muted">{description}</RDialog.Description> : null}
            </div>
            <RDialog.Close asChild>
              <IconButton label="Close" icon={<CloseIcon size={16} />} size="sm" className="-mt-1 -mr-2" />
            </RDialog.Close>
          </header>
          <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">{children}</div>
          {footer ? <footer className="flex flex-wrap justify-end gap-2 border-t border-line px-5 py-3">{footer}</footer> : null}
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  )
}

export interface ConfirmDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  title: ReactNode
  /** What will happen, and whether it can be undone. */
  description?: ReactNode
  confirmLabel?: string
  cancelLabel?: string
  /** `danger` for destructive or irreversible actions. */
  tone?: 'default' | 'danger'
  /** May be async: the dialog shows progress, stays open on failure and shows the error. */
  onConfirm: () => void | Promise<void>
  /** What may have happened, and where to look, when nobody knows whether it was done. */
  unsure?: string
  /** Disable the confirm button (for example until a password is typed). */
  confirmDisabled?: boolean
  /** Extra content such as a password field. */
  children?: ReactNode
}

/** Confirmation for destructive or irreversible actions. Focus starts on Cancel, or in the field that has to be filled in. */
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel = 'Confirm',
  cancelLabel = 'Cancel',
  tone = 'default',
  onConfirm,
  unsure,
  confirmDisabled = false,
  children,
}: ConfirmDialogProps) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const returnFocus = useReturnFocus(open)

  const handleOpenChange = (next: boolean) => {
    if (busy) return
    if (!next) setError(null)
    onOpenChange(next)
  }
  const confirm = async () => {
    setBusy(true)
    setError(null)
    try {
      await onConfirm()
      setBusy(false)
      onOpenChange(false)
    } catch (caught) {
      setBusy(false)
      setError(errorMessage(caught, undefined, unsure))
    }
  }
  const submit = (event: FormEvent) => {
    event.preventDefault()
    event.stopPropagation() // the dialog can stand inside the form of a page
    void confirm()
  }

  return (
    <RAlert.Root open={open} onOpenChange={handleOpenChange}>
      <RAlert.Portal>
        <RAlert.Overlay className={OVERLAY} />
        <RAlert.Content onOpenAutoFocus={focusField} onCloseAutoFocus={returnFocus} className="fixed top-1/2 left-1/2 z-50 flex max-h-[calc(100dvh-2rem)] w-[calc(100vw-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 animate-pop-in flex-col gap-3 overflow-y-auto rounded-xl border border-line bg-surface p-5 shadow-lg">
          <RAlert.Title className="text-base font-semibold text-fg">{title}</RAlert.Title>
          {description ? <RAlert.Description className="text-sm text-muted">{description}</RAlert.Description> : null}
          <form onSubmit={submit} noValidate className="flex flex-col gap-3">
            {children}
            {error ? <Callout tone="danger">{error}</Callout> : null}
            <div className="mt-2 flex flex-wrap justify-end gap-2">
              <RAlert.Cancel asChild>
                <Button disabled={busy}>{cancelLabel}</Button>
              </RAlert.Cancel>
              <Button type="submit" variant={tone === 'danger' ? 'danger' : 'primary'} loading={busy} disabled={confirmDisabled}>
                {confirmLabel}
              </Button>
            </div>
          </form>
        </RAlert.Content>
      </RAlert.Portal>
    </RAlert.Root>
  )
}

export interface ConfirmOptions {
  title: ReactNode
  description?: ReactNode
  confirmLabel?: string
  cancelLabel?: string
  tone?: 'default' | 'danger'
}

const ConfirmContext = createContext<((options: ConfirmOptions) => Promise<boolean>) | null>(null)

/** Provides `useConfirm()`: `if (await confirm({ title: 'Reset account?', tone: 'danger' })) reset()`. */
export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [options, setOptions] = useState<ConfirmOptions | null>(null)
  const resolver = useRef<((value: boolean) => void) | null>(null)
  const confirm = useCallback((next: ConfirmOptions) => {
    resolver.current?.(false)
    setOptions(next)
    return new Promise<boolean>((resolve) => {
      resolver.current = resolve
    })
  }, [])
  const settle = (value: boolean) => {
    resolver.current?.(value)
    resolver.current = null
    setOptions(null)
  }
  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      {options ? (
        <ConfirmDialog
          open
          onOpenChange={(open) => {
            if (!open) settle(false)
          }}
          title={options.title}
          description={options.description}
          confirmLabel={options.confirmLabel}
          cancelLabel={options.cancelLabel}
          tone={options.tone}
          onConfirm={() => settle(true)}
        />
      ) : null}
    </ConfirmContext.Provider>
  )
}

export function useConfirm(): (options: ConfirmOptions) => Promise<boolean> {
  const confirm = useContext(ConfirmContext)
  if (!confirm) throw new Error('useConfirm must be used inside <ConfirmProvider>')
  return confirm
}

export interface DrawerProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  title: ReactNode
  description?: ReactNode
  side?: 'right' | 'left'
  /** Tailwind width class of the panel. */
  widthClass?: string
  footer?: ReactNode
  children?: ReactNode
}

/** A panel that slides in from the side (details, filters, navigation on small screens). */
export function Drawer({ open, onOpenChange, title, description, side = 'right', widthClass = 'w-[min(28rem,calc(100vw-2rem))]', footer, children }: DrawerProps) {
  const returnFocus = useReturnFocus(open)
  return (
    <RDialog.Root open={open} onOpenChange={onOpenChange}>
      <RDialog.Portal>
        <RDialog.Overlay className={OVERLAY} />
        <RDialog.Content
          {...(description ? {} : { 'aria-describedby': undefined })}
          onCloseAutoFocus={returnFocus}
          className={cn(
            'fixed inset-y-0 z-[42] flex flex-col border-line bg-surface shadow-lg',
            side === 'right' ? 'right-0 animate-slide-in-right border-l' : 'left-0 animate-slide-in-left border-r',
            widthClass,
          )}
        >
          <header className="flex items-start justify-between gap-4 border-b border-line px-4 py-3">
            <div className="min-w-0">
              <RDialog.Title className="text-sm font-semibold text-fg">{title}</RDialog.Title>
              {description ? <RDialog.Description className="mt-0.5 text-xs text-muted">{description}</RDialog.Description> : null}
            </div>
            <RDialog.Close asChild>
              <IconButton label="Close" icon={<CloseIcon size={16} />} size="sm" className="-mr-1" />
            </RDialog.Close>
          </header>
          <div className="min-h-0 flex-1 overflow-y-auto p-4">{children}</div>
          {footer ? <footer className="flex flex-wrap justify-end gap-2 border-t border-line px-4 py-3">{footer}</footer> : null}
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  )
}

export interface TooltipProps {
  content: ReactNode
  /** One focusable element (a button, a link). */
  children: ReactNode
  side?: 'top' | 'right' | 'bottom' | 'left'
  delay?: number
}

/** A short hint on hover and keyboard focus. Never the only place a value or an instruction lives. */
export function Tooltip({ content, children, side = 'top', delay = 300 }: TooltipProps) {
  if (!content) return <>{children}</>
  return (
    <RTooltip.Provider delayDuration={delay} skipDelayDuration={200}>
      <RTooltip.Root>
        <RTooltip.Trigger asChild>{children}</RTooltip.Trigger>
        <RTooltip.Portal>
          <RTooltip.Content side={side} sideOffset={6} collisionPadding={8} className="z-[60] max-w-xs animate-fade-in rounded-md bg-inverse px-2 py-1 text-xs text-inverse-fg shadow-md">
            {content}
          </RTooltip.Content>
        </RTooltip.Portal>
      </RTooltip.Root>
    </RTooltip.Provider>
  )
}

export type MenuItem =
  | {
      type?: 'item'
      label: ReactNode
      icon?: ReactNode
      onSelect?: () => void
      disabled?: boolean
      tone?: 'default' | 'danger'
      /** Shown on the right (a shortcut, a state). */
      hint?: ReactNode
      /** Marks the current choice in a list of options. */
      checked?: boolean
      /** Render the item as this element (a router `Link`): `asChild` content replaces the label. */
      render?: (content: ReactNode) => ReactNode
    }
  | { type: 'separator' }
  | { type: 'label'; label: ReactNode }

export interface DropdownMenuProps {
  /** The button that opens the menu. */
  trigger: ReactNode
  items: readonly MenuItem[]
  align?: 'start' | 'center' | 'end'
  side?: 'top' | 'right' | 'bottom' | 'left'
  /** Content above the items (for example the signed-in user). */
  header?: ReactNode
  open?: boolean
  onOpenChange?: (open: boolean) => void
}

const MENU_PANEL =
  'z-50 max-h-(--radix-dropdown-menu-content-available-height) min-w-44 max-w-[min(22rem,calc(100vw-1rem))] animate-pop-in overflow-y-auto rounded-lg border border-line bg-surface p-1 shadow-md'
const MENU_ITEM =
  'flex min-h-8 cursor-pointer items-center gap-2 rounded-sm px-2 py-1 text-sm outline-none select-none data-[highlighted]:bg-surface-2 data-[disabled]:cursor-not-allowed data-[disabled]:opacity-50'

export function DropdownMenu({ trigger, items, align = 'end', side = 'bottom', header, open, onOpenChange }: DropdownMenuProps) {
  return (
    <RMenu.Root open={open} onOpenChange={onOpenChange}>
      <RMenu.Trigger asChild>{trigger}</RMenu.Trigger>
      <RMenu.Portal>
        <RMenu.Content align={align} side={side} sideOffset={4} collisionPadding={8} className={MENU_PANEL}>
          {header ? <div className="border-b border-line px-2 py-2">{header}</div> : null}
          {items.map((item, index) => {
            if (item.type === 'separator') return <RMenu.Separator key={index} className="my-1 h-px bg-line" />
            if (item.type === 'label') {
              return (
                <RMenu.Label key={index} className="px-2 py-1 text-xs font-medium text-subtle">
                  {item.label}
                </RMenu.Label>
              )
            }
            const content = (
              <>
                {item.icon ? <span className="flex w-4 justify-center text-muted">{item.icon}</span> : null}
                <span className="min-w-0 flex-1 truncate">{item.label}</span>
                {item.checked ? <CheckIcon size={14} className="text-accent-text" /> : null}
                {item.hint ? <span className="text-xs text-subtle">{item.hint}</span> : null}
              </>
            )
            return (
              <RMenu.Item
                key={index}
                disabled={item.disabled}
                onSelect={item.onSelect}
                asChild={Boolean(item.render)}
                className={cn(MENU_ITEM, item.tone === 'danger' ? 'text-danger' : 'text-fg')}
              >
                {item.render ? item.render(content) : content}
              </RMenu.Item>
            )
          })}
        </RMenu.Content>
      </RMenu.Portal>
    </RMenu.Root>
  )
}

export interface TabItem<V extends string = string> {
  value: V
  label: ReactNode
  content?: ReactNode
  disabled?: boolean
}

export interface TabsProps<V extends string = string> {
  tabs: readonly TabItem<V>[]
  value?: V
  defaultValue?: V
  onValueChange?: (value: V) => void
  'aria-label'?: string
  className?: string
  /** Keep hidden panels mounted (forms that must keep their state). */
  keepMounted?: boolean
}

/** Tabs with panels. Arrow keys move between tabs; each panel is labelled by its tab. */
export function Tabs<V extends string = string>({ tabs, value, defaultValue, onValueChange, className, keepMounted = false, ...rest }: TabsProps<V>) {
  const fallback = useMemo(() => defaultValue ?? tabs[0]?.value, [defaultValue, tabs])
  const list = useRef<HTMLDivElement>(null)
  useCurrentInView(list, '[data-state=active]', value)
  return (
    <RTabs.Root value={value} defaultValue={value === undefined ? fallback : undefined} onValueChange={(next) => onValueChange?.(next as V)} className={cn('flex min-w-0 flex-col gap-4', className)}>
      <RTabs.List ref={list} aria-label={rest['aria-label']} className="flex gap-1 overflow-x-auto border-b border-line">
        {tabs.map((tab) => (
          <RTabs.Trigger
            key={tab.value}
            value={tab.value}
            disabled={tab.disabled}
            className="-mb-px h-9 border-b-2 border-transparent px-3 text-sm font-medium whitespace-nowrap text-muted transition-colors hover:text-fg disabled:opacity-50 data-[state=active]:border-accent data-[state=active]:text-fg"
          >
            {tab.label}
          </RTabs.Trigger>
        ))}
      </RTabs.List>
      {tabs.map((tab) =>
        tab.content === undefined ? null : (
          <RTabs.Content key={tab.value} value={tab.value} forceMount={keepMounted || undefined} className="min-w-0 data-[state=inactive]:hidden">
            {tab.content}
          </RTabs.Content>
        ),
      )}
    </RTabs.Root>
  )
}
