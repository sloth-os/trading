import { ProvidersPanel } from './ProvidersPanel'
import { UsagePanel } from './UsagePanel'

/** Settings > Model providers. */
export function ProvidersSection() {
  return (
    <div className="flex flex-col gap-4">
      <ProvidersPanel scope="user" />
      <UsagePanel />
    </div>
  )
}
