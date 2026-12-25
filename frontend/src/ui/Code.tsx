import { useEffect, useRef, useState, type ReactNode } from 'react'

import { cn } from '@/lib/cn'

import { Button, type ButtonProps } from './Button'
import { CheckIcon, CopyIcon } from './icons'

async function copyText(text: string, button: HTMLElement): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // fall through to the selection-based copy
  }
  const area = document.createElement('textarea')
  area.value = text
  area.setAttribute('readonly', '')
  area.style.position = 'fixed'
  area.style.opacity = '0'
  // An open dialog takes the focus back from everything outside of it: there the field has to stand inside.
  ;(button.closest('[role=dialog], [role=alertdialog]') ?? document.body).appendChild(area)
  try {
    area.focus({ preventScroll: true })
    area.select()
    // `execCommand` reports success also when nothing was selected.
    return document.activeElement === area && document.execCommand('copy')
  } catch {
    return false
  } finally {
    area.remove()
    button.focus()
  }
}

export interface CopyButtonProps extends Omit<ButtonProps, 'onClick' | 'children'> {
  /** The text placed on the clipboard. */
  text: string
  label?: string
  copiedLabel?: string
  /** Icon only (the label stays as the accessible name). */
  iconOnly?: boolean
}

export function CopyButton({ text, label = 'Copy', copiedLabel = 'Copied', iconOnly = false, size = 'sm', ...rest }: CopyButtonProps) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => void (timer.current && clearTimeout(timer.current)), [])
  const onClick = async (button: HTMLElement) => {
    const ok = await copyText(text, button)
    setState(ok ? 'copied' : 'failed')
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => setState('idle'), 2000)
  }
  const shown = state === 'copied' ? copiedLabel : state === 'failed' ? 'Copy failed: select the text instead' : label
  return (
    <Button size={size} onClick={(event) => void onClick(event.currentTarget)} leftIcon={state === 'copied' ? <CheckIcon size={14} /> : <CopyIcon size={14} />} aria-label={iconOnly ? shown : undefined} {...rest}>
      {iconOnly ? null : shown}
      <span role="status" className="sr-only">
        {state === 'idle' ? '' : shown}
      </span>
    </Button>
  )
}

export interface CodeBlockProps {
  code: string
  /** Shown in the header, for example `json`. */
  language?: string
  title?: ReactNode
  copyable?: boolean
  /** Wrap long lines instead of scrolling sideways. */
  wrap?: boolean
  /** CSS max-height of the scroll area, for example `20rem`. */
  maxHeight?: string
  className?: string
}

/** Preformatted text (JSON, expressions, logs) with a copy button. Content is always rendered as text. */
export function CodeBlock({ code, language, title, copyable = true, wrap = false, maxHeight, className }: CodeBlockProps) {
  const hasHeader = Boolean(title || language || copyable)
  return (
    <div className={cn('min-w-0 overflow-hidden rounded-md border border-line bg-surface-2', className)}>
      {hasHeader ? (
        <div className="flex items-center justify-between gap-2 border-b border-line px-3 py-1">
          <span className="truncate text-xs text-muted">{title ?? language ?? 'Code'}</span>
          {copyable ? <CopyButton text={code} variant="ghost" /> : null}
        </div>
      ) : null}
      <pre tabIndex={0} style={maxHeight ? { maxHeight } : undefined} className={cn('overflow-auto p-3 font-mono text-xs leading-5 text-fg', wrap ? 'break-words whitespace-pre-wrap' : 'whitespace-pre')}>
        <code>{code}</code>
      </pre>
    </div>
  )
}

/** Short inline code. */
export function InlineCode({ children }: { children: ReactNode }) {
  return <code className="rounded-xs bg-surface-2 px-1 py-0.5 font-mono text-[0.85em] text-fg">{children}</code>
}
