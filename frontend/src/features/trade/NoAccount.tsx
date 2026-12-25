/** What a page about an account shows without one: that the accounts could not be loaded, or that the selected world holds none of the user's. */
import { Link } from 'react-router'

import { useSelection } from '@/app/selection'
import type { WorldSummary } from '@/lib/api/types'
import { Button, Card, EmptyState, ErrorState, WalletIcon } from '@/ui'

export function NoAccount({ world, title, description }: { world: WorldSummary | null; /** Without a world. */ title: string; description: string }) {
  const { error, retry } = useSelection()
  const competitionId = world?.competition_id ?? null
  return (
    <Card>
      {error ? (
        <ErrorState error={error} title="Could not load your accounts" onRetry={retry} />
      ) : world && competitionId !== null ? (
        <EmptyState
          icon={<WalletIcon size={28} />}
          title={`No open account in ${world.name}`}
          description="This world belongs to a competition. Joining it opens your account, and its end closes it."
          action={
            <Button asChild variant="primary">
              <Link to={`/simulator/competitions/${competitionId}`}>Open the competition</Link>
            </Button>
          }
        />
      ) : (
        <EmptyState
          icon={<WalletIcon size={28} />}
          title={world ? `No account in ${world.name} yet` : title}
          description={description}
          action={
            <Button asChild variant="primary">
              <Link to="/simulator/accounts">Create an account</Link>
            </Button>
          }
        />
      )}
    </Card>
  )
}
