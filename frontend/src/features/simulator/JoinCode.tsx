/** The join code of a private competition: entering one, and showing a new one (once). */
import { useState } from 'react'

import { announce, useWhenGone } from '@/lib/mutations'
import { Button, Callout, CopyButton, Dialog, Field, Input, useToast } from '@/ui'

import type { Competition } from '../trade/types'
import { useCompetitionMutations } from './competitionApi'
import { Failure, FormDialog } from './forms'

export function JoinWithCodeDialog({ onClose, onJoined }: { onClose: () => void; onJoined: (competition: Competition) => void }) {
  const { joinWithCode } = useCompetitionMutations()
  const [code, setCode] = useState('')
  const toast = useToast()
  const whenGone = useWhenGone()
  const submit = () =>
    announce(joinWithCode.mutateAsync(code.trim(), { onSuccess: onJoined }), {
      onSuccess: (competition) => toast.success('Joined', `Your account in ${competition.name} is open.`),
      onError: whenGone((error) => toast.error('Could not join', error)),
    })
  return (
    <FormDialog title="Join a private competition" description="The organizer has the code. Joining opens an account in the competition." formId="join-with-code" submitLabel="Join" pending={joinWithCode.isPending} disabled={!code.trim()} onClose={onClose} onSubmit={submit} size="sm">
      <Field label="Join code" required>
        <Input value={code} onChange={(event) => setCode(event.target.value)} maxLength={64} autoFocus autoComplete="off" spellCheck={false} className="font-mono" />
      </Field>
      <Failure error={joinWithCode.error} title="You have not joined" />
    </FormDialog>
  )
}

export function JoinCodeDialog({ code, onClose }: { code: string; onClose: () => void }) {
  return (
    <Dialog
      open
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
