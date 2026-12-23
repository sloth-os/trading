/** Why an account stands still, how old its figures are and what its owner can do about it. */
import { Link } from 'react-router'

import { Callout, Time } from '@/ui'

import type { Account, Standstill } from './types'

export interface StandstillNoticeProps {
  standstill: Standstill | null | undefined
  /** Set for the accounts of a competition: they can be left, but neither reset nor closed. */
  competitionId?: Account['competition_id']
  /** The time of its figures is a simulated one in a replay. */
  worldKind?: Account['world_kind']
  className?: string
}

export function StandstillNotice({ standstill, competitionId = null, worldKind, className }: StandstillNoticeProps) {
  if (!standstill) return null
  return (
    <Callout tone="warning" title="This account stands still" className={className}>
      <p>{standstill.message}</p>
      <p className="mt-1">
        {standstill.as_of_ts ? (
          <>
            Its figures are those of <Time value={standstill.as_of_ts} world={worldKind === 'replay'} />.{' '}
          </>
        ) : null}
        No order is filled, and bots and agents rest.{' '}
        {competitionId === null ? (
          <>
            You can wait, or close or reset it under{' '}
            <Link to="/simulator/accounts" className="font-medium text-accent-text underline">
              Accounts
            </Link>
            ; a reset starts it again at the prices of now.
          </>
        ) : (
          'The competition goes on when the prices are of its kind again.'
        )}
      </p>
    </Callout>
  )
}
