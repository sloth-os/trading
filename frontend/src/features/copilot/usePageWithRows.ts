/** Lists whose rows go away while somebody works through them: decided proposals, deleted notes, reports and trials. */
import { useLayoutEffect } from 'react'

import type { CursorPager } from '@/ui'

/** Goes back a page when the last row of a later page is gone: an empty page would say that there is nothing at all. */
export function usePageWithRows(pager: CursorPager, { data, isPlaceholderData }: { data: { items: readonly unknown[] } | undefined; isPlaceholderData: boolean }): void {
  const emptied = pager.page > 1 && !isPlaceholderData && data?.items.length === 0
  useLayoutEffect(() => {
    if (emptied) pager.bind(undefined).onPrevious()
  }, [emptied, pager])
}
