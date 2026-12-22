/** The join code of a private competition: entering one and reading the rules it leads to, and showing a new one (once). */
import { useState } from 'react'

import { announce, useWhenGone } from '@/lib/mutations'
import { Button, Callout, CopyButton, Dialog, Field, Input, KeyValueList, useToast } from '@/ui'

import type { Competition } from '../trade/types'
import { useCompetitionMutations } from './competitionApi'
import { competitionRules, CompetitionWindow, fairness, MARKET_LABEL } from './competitionText'
import { Failure, FormDialog } from './forms'

export function JoinWithCodeDialog({ onClose, onJoined }: { onClose: () => void; onJoined: (competition: Competition) => void }) {
  const { findWithCode, joinWithCode } = useCompetitionMutations()
  const [code, setCode] = useState('')
  const [found, setFound] = useState<Competition | null>(null)
  const toast = useToast()
  const whenGone = useWhenGone()
  const join = () =>
    announce(joinWithCode.mutateAsync(code.trim(), { onSuccess: onJoined }), {
      onSuccess: (competition) => toast.success('Joined', `Your account in ${competition.name} is open.`),
      onError: whenGone((error) => toast.error('Could not join', error)),
    })
  const find = () =>
    findWithCode.mutate(code.trim(), {
      // Whoever takes part already gets to the competition.
      onSuccess: (competition) => (competition.is_member ? onJoined(competition) : setFound(competition)),
    })
  if (found) {
    return (
      <FormDialog title={`Join ${found.name}?`} description="Joining opens an account in the competition. These rules are the same for everybody and cannot be changed." formId="join-with-code" submitLabel="Join" pending={joinWithCode.isPending} disabled={false} onClose={onClose} onSubmit={join}>
        {found.description ? <p className="text-sm break-words whitespace-pre-line">{found.description}</p> : null}
        <p className="text-sm">
          {MARKET_LABEL[found.market]}, <CompetitionWindow competition={found} />. {fairness(found.market)}
        </p>
        <KeyValueList items={competitionRules(found)} />
        <Failure error={joinWithCode.error} title="You have not joined" />
      </FormDialog>
    )
  }
  return (
    <FormDialog title="Join a private competition" description="The organizer has the code. You see the rules before you join." formId="find-with-code" submitLabel="Show the rules" pending={findWithCode.isPending} disabled={!code.trim()} onClose={onClose} onSubmit={find} size="sm">
      <Field label="Join code" required>
        <Input value={code} onChange={(event) => setCode(event.target.value)} maxLength={64} autoFocus autoComplete="off" spellCheck={false} className="font-mono" />
      </Field>
      <Failure error={findWithCode.error} title="No competition was opened" />
    </FormDialog>
  )
}

export function JoinCodeDialog({ code, onClose }: { code: string; onClose: () => void }) {
  return (
    <Dialog
      open
      modalOnly
      onOpenChange={(open) => !open && onClose()}
      title="Join code"
      description="Give it to the people who shall take part. They enter it under Simulator, Competitions."
      size="sm"
      footer={
        <Button variant="primary" onClick={onClose}>
          Done
        </Button>
      }
    >
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-line bg-surface-2 p-3">
          <code data-testid="join-code" className="text-base font-semibold break-all select-all">
            {code}
          </code>
          <CopyButton text={code} />
        </div>
        <Callout tone="warning" title="The code is shown only now">
          The server keeps no readable copy. If it is lost, make a new one; the old one then stops working.
        </Callout>
      </div>
    </Dialog>
  )
}
