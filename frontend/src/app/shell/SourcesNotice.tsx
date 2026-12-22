import { useMeta } from '../meta'

/** Persistent notice while no source of market prices answers. */
export function SourcesNotice() {
  const meta = useMeta()
  if (meta.data?.sources_answering !== false || meta.data.data_mode === 'connecting') return null
  return (
    <p role="status" className="border-b border-line bg-warning-soft px-4 py-1.5 text-xs text-fg">
      The sources of market prices do not answer at the moment: prices keep their last value, orders wait, and everything goes on by itself when they answer again.
    </p>
  )
}
