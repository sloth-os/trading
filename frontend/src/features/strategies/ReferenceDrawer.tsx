/** The expression-language reference: syntax notes, price fields and the function catalogue, searchable. */
import { useMemo, useState } from 'react'

import { Drawer, EmptyState, ErrorState, Input, SearchIcon, SkeletonText } from '@/ui'

import { languageOf, useReference } from './api'

export function ReferenceDrawer({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const reference = useReference()
  const language = languageOf(reference.data)
  const [query, setQuery] = useState('')
  const groups = useMemo(() => {
    const needle = query.trim().toLowerCase()
    const functions = (language?.functions ?? []).filter((fn) => needle === '' || fn.name.toLowerCase().includes(needle) || fn.description.toLowerCase().includes(needle) || fn.group.toLowerCase().includes(needle))
    const order = language?.groups ?? []
    const byGroup = new Map<string, typeof functions>()
    for (const fn of functions) byGroup.set(fn.group, [...(byGroup.get(fn.group) ?? []), fn])
    return [...byGroup.entries()].sort((a, b) => order.indexOf(a[0]) - order.indexOf(b[0]))
  }, [language, query])
  const fields = (language?.fields ?? []).filter((field) => query.trim() === '' || field.name.includes(query.trim().toLowerCase()))

  return (
    <Drawer open={open} onOpenChange={onOpenChange} title="Expression reference" description="Functions and names available in indicator and rule expressions." widthClass="w-full max-w-xl">
      {reference.isPending ? (
        <SkeletonText lines={8} />
      ) : reference.error ? (
        <ErrorState compact error={reference.error} title="Could not load the reference" onRetry={() => void reference.refetch()} />
      ) : (
        <div className="flex flex-col gap-4">
          <Input aria-label="Search functions" placeholder="Search functions" prefix={<SearchIcon size={14} />} value={query} onChange={(event) => setQuery(event.target.value)} />
          {query.trim() === '' && language?.syntax?.length ? (
            <section aria-label="Syntax">
              <h3 className="mb-1 text-sm font-semibold text-fg">Syntax</h3>
              <ul className="list-disc space-y-1 pl-5 text-sm text-muted">
                {language.syntax.map((line, index) => (
                  <li key={index}>{line}</li>
                ))}
              </ul>
            </section>
          ) : null}
          {fields.length > 0 ? (
            <section aria-label="Price fields">
              <h3 className="mb-1 text-sm font-semibold text-fg">Price fields</h3>
              <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
                {fields.map((field) => (
                  <div key={field.name} className="contents">
                    <dt className="font-mono text-fg">{field.name}</dt>
                    <dd className="text-muted">{field.description}</dd>
                  </div>
                ))}
              </dl>
            </section>
          ) : null}
          {groups.map(([group, functions]) => (
            <section key={group} aria-label={group}>
              <h3 className="mb-1 text-sm font-semibold text-fg">{group}</h3>
              <ul className="flex flex-col gap-2">
                {functions.map((fn) => (
                  <li key={fn.name} className="rounded-md border border-line px-3 py-2">
                    <p className="font-mono text-sm text-fg">{fn.signature}</p>
                    <p className="text-sm text-muted">{fn.description}</p>
                    <p className="mt-1 text-xs text-subtle">
                      Returns {fn.returns}
                      {fn.warmup ? ` · warm-up ${fn.warmup} ${fn.warmup === '1' ? 'bar' : 'bars'}` : ''}
                    </p>
                  </li>
                ))}
              </ul>
            </section>
          ))}
          {groups.length === 0 && fields.length === 0 ? <EmptyState compact title="Nothing matches" description="Try a shorter search, for example “sma” or “cross”." /> : null}
        </div>
      )}
    </Drawer>
  )
}
