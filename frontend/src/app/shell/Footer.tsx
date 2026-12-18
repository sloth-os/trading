import { useState } from 'react'

import { Button, Dialog } from '@/ui'

import { DEFAULT_DISCLAIMER, useMeta } from '../meta'

/** The one-line disclaimer of every page, with the server's full list behind "Details". */
export function Footer({ className }: { className?: string }) {
  const meta = useMeta()
  const [open, setOpen] = useState(false)
  const disclaimers = meta.data?.disclaimers ?? []
  return (
    <footer className={className}>
      <p className="text-xs text-subtle">
        {DEFAULT_DISCLAIMER}{' '}
        {disclaimers.length > 0 ? (
          <Button variant="link" size="sm" className="text-xs" onClick={() => setOpen(true)}>
            Details
          </Button>
        ) : null}
        {meta.data ? <span className="ml-2 whitespace-nowrap">{`${meta.data.name} ${meta.data.version}`}</span> : null}
      </p>
      <Dialog open={open} onOpenChange={setOpen} title="About this simulation" footer={<Button onClick={() => setOpen(false)}>Close</Button>}>
        <ul className="flex list-disc flex-col gap-2 pl-5 text-sm text-fg">
          {disclaimers.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </Dialog>
    </footer>
  )
}
