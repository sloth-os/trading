/** Every trade proposal of the copilot and the agents: the inbox of decisions that wait for the user. */
import { useState } from 'react'

import { useProvidePageContext } from '@/app/pageContext'
import { Callout, Card, EmptyState, ErrorState, PageHeader, Pagination, SegmentedControl, SkeletonText, useCursorPagination } from '@/ui'

import { AiPage } from './AiNav'
import { useProposals } from './api'
import { ProposalCard } from './ProposalCard'
import { usePageWithRows } from './usePageWithRows'

type Filter = 'pending' | 'all'

export function ProposalsPage() {
  const [filter, setFilter] = useState<Filter>('pending')
  const pager = useCursorPagination()
  const proposals = useProposals({ status: filter, cursor: pager.cursor, limit: pager.limit })
  usePageWithRows(pager, proposals)
  useProvidePageContext({ page: 'Trade proposals' })
  const items = proposals.data?.items ?? []

  return (
    <AiPage>
      <PageHeader
        title="Trade proposals"
        description="Orders the copilot or an agent wants to place. Nothing is traded until you approve; a proposal expires after a day, or when the clock of a replay world moves."
        actions={
          <SegmentedControl<Filter>
            aria-label="Which proposals to list"
            value={filter}
            onValueChange={(value) => {
              setFilter(value)
              pager.reset()
            }}
            options={[{ value: 'pending', label: 'Waiting' }, { value: 'all', label: 'All' }]}
          />
        }
      />
      <Callout tone="info">Proposals are written by a model (or by the scripted demo). Read the orders before approving: all trading here uses simulated money, and nothing here is investment advice.</Callout>
      {proposals.isPending ? (
        <Card>
          <SkeletonText lines={4} />
        </Card>
      ) : proposals.error ? (
        <ErrorState error={proposals.error} onRetry={() => void proposals.refetch()} />
      ) : items.length === 0 ? (
        <Card>
          <EmptyState title={filter === 'pending' ? 'Nothing waits for your decision' : 'No proposals yet'} description="Ask the copilot to place an order, or run an agent whose autonomy is “propose”." />
        </Card>
      ) : (
        <>
          <ul aria-label="Trade proposals" className="grid gap-3 page-lg:grid-cols-2">
            {items.map((proposal) => (
              <li key={proposal.id}>
                <ProposalCard proposal={proposal} showSource />
              </li>
            ))}
          </ul>
          <Pagination {...pager.bind(proposals.data, proposals.isFetching)} />
        </>
      )}
    </AiPage>
  )
}
