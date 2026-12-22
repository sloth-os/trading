import { useQuery } from '@tanstack/react-query'

import { api, unwrap } from '@/lib/api/client'
import type { Meta } from '@/lib/api/types'
import { metaKeys } from '@/lib/query'

/** `GET /meta`: product name, registration mode, feature flags, data mode and disclaimers. Public. */
export function useMeta() {
  return useQuery<Meta>({
    queryKey: metaKeys.all,
    queryFn: () => unwrap(api.GET('/api/v1/meta')),
    staleTime: 5 * 60_000,
    refetchInterval: (query) => nextQuestion(query.state.data),
  })
}

/** The server answers before its data sources do, and they can fall silent at any time. */
function nextQuestion(meta: Meta | undefined): number {
  if (meta?.data_mode === 'connecting') return 2_000
  return meta?.sources_answering === false ? 10_000 : 60_000
}

export const DEFAULT_DISCLAIMER = 'Educational simulation on simulated money. Not investment advice.'
