import { Skeleton } from '@/ui'

/** Shown in place of a page while its code is loading (lazy routes). */
export function PageLoading() {
  return (
    <div role="status" aria-label="Loading page" className="flex flex-col gap-4">
      <Skeleton className="h-8 w-56" />
      <Skeleton className="h-24 w-full" />
      <Skeleton className="h-64 w-full" />
    </div>
  )
}
