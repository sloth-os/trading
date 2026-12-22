/**
 * Safe rendering of untrusted Markdown (model output, news, shared strategy notes).
 *
 * - Raw HTML in the source is dropped: nothing from the text can become markup or script.
 * - Links open in a new tab without referrer or opener; only http, https and mailto links stay links. A link whose
 *   text is not its address names the host it goes to: injected text can make a model write a link that carries data
 *   of the conversation to a stranger's server under a harmless label.
 * - Images are never loaded (they would call remote hosts and can be used for tracking): the alternative
 *   text is shown instead.
 */
import { isValidElement, type ReactNode } from 'react'
import ReactMarkdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'

import { cn } from '@/lib/cn'

import { CodeBlock, InlineCode } from './Code'

const SAFE_LINK = /^(https?:|mailto:)/i

function safeUrl(url: string): string {
  return SAFE_LINK.test(url.trim()) ? url : ''
}

function textOf(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(textOf).join('')
  if (isValidElement<{ children?: ReactNode }>(node)) return textOf(node.props.children)
  return ''
}

const withoutScheme = (url: string) => url.replace(/^(https?:\/\/|mailto:)/i, '').replace(/\/$/, '')

/** Where the link leads, unless its text already says so: the host, or the address of a mail link. */
function destination(url: string, label: string): string {
  if (withoutScheme(label.trim()) === withoutScheme(url)) return ''
  try {
    const { host, pathname } = new URL(url)
    return host || pathname
  } catch {
    return url
  }
}

const components: Components = {
  h1: ({ children }) => <h3 className="mt-4 mb-2 text-base font-semibold text-fg first:mt-0">{children}</h3>,
  h2: ({ children }) => <h3 className="mt-4 mb-2 text-base font-semibold text-fg first:mt-0">{children}</h3>,
  h3: ({ children }) => <h4 className="mt-3 mb-1.5 text-sm font-semibold text-fg first:mt-0">{children}</h4>,
  h4: ({ children }) => <h5 className="mt-3 mb-1 text-sm font-semibold text-fg first:mt-0">{children}</h5>,
  h5: ({ children }) => <h6 className="mt-3 mb-1 text-sm font-medium text-fg first:mt-0">{children}</h6>,
  h6: ({ children }) => <h6 className="mt-3 mb-1 text-sm font-medium text-muted first:mt-0">{children}</h6>,
  p: ({ children }) => <p className="my-2 leading-6 first:mt-0 last:mb-0">{children}</p>,
  ul: ({ children }) => <ul className="my-2 list-disc space-y-1 pl-5 first:mt-0 last:mb-0">{children}</ul>,
  ol: ({ children }) => <ol className="my-2 list-decimal space-y-1 pl-5 first:mt-0 last:mb-0">{children}</ol>,
  li: ({ children }) => <li className="leading-6">{children}</li>,
  blockquote: ({ children }) => <blockquote className="my-2 border-l-2 border-line-strong pl-3 text-muted">{children}</blockquote>,
  hr: () => <hr className="my-4 border-line" />,
  a: ({ href, children }) => {
    const url = href ? safeUrl(href) : ''
    if (!url) return <span>{children}</span>
    const target = destination(url, textOf(children))
    return (
      <a href={url} title={url} target="_blank" rel="noopener noreferrer nofollow" className="text-accent-text underline underline-offset-2 hover:no-underline">
        {children}
        {target && ` (${target})`}
      </a>
    )
  },
  img: ({ alt }) => <span className="text-muted">[image{alt ? `: ${alt}` : ''}]</span>,
  pre: ({ children }) => {
    const child = Array.isArray(children) ? children[0] : children
    const className = isValidElement<{ className?: string }>(child) ? (child.props.className ?? '') : ''
    const language = /language-([\w-]+)/.exec(className)?.[1]
    return <CodeBlock code={textOf(children).replace(/\n$/, '')} language={language} className="my-2" />
  },
  code: ({ children }) => <InlineCode>{children}</InlineCode>,
  table: ({ children }) => (
    <div className="my-2 overflow-x-auto rounded-md border border-line">
      <table className="w-full border-collapse text-left text-sm">{children}</table>
    </div>
  ),
  thead: ({ children }) => <thead className="bg-surface-2 text-xs text-muted">{children}</thead>,
  th: ({ children, style }) => (
    <th scope="col" style={style} className="border-b border-line px-2.5 py-1.5 font-medium">
      {children}
    </th>
  ),
  td: ({ children, style }) => (
    <td style={style} className="border-b border-line px-2.5 py-1.5 align-top last:border-b-0">
      {children}
    </td>
  ),
  input: ({ checked }) => <input type="checkbox" checked={Boolean(checked)} readOnly disabled className="mr-1.5 align-middle" />,
}

export interface MarkdownProps {
  /** Markdown source. Treated as untrusted text. */
  children: string
  className?: string
}

export function Markdown({ children, className }: MarkdownProps) {
  return (
    <div className={cn('min-w-0 text-sm break-words text-fg', className)}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml urlTransform={safeUrl} components={components}>
        {children}
      </ReactMarkdown>
    </div>
  )
}
