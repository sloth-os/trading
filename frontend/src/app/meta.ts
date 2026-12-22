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
    // The server answers before its data sources do; which data it uses is known a few seconds later.
    refetchInterval: (query) => (query.state.data?.data_mode === 'connecting' ? 2_000 : false),
  })
}

export const DEFAULT_DISCLAIMER = 'Educational simulation on simulated money. Not investment advice.'
