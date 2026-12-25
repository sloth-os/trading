/** What a page says before it sends text to a model when nobody would get it, or another provider than the chosen one. */
import type { ReactNode } from 'react'
import { Link } from 'react-router'

import { Button, Callout } from '@/ui'

import type { Answer } from './answering'
import type { Provider, useProviders } from './api'
import { missedChoice } from './ProviderPicker'

export interface AnswerNoticeProps {
  providers: ReturnType<typeof useProviders>
  /** Null as long as it is not known who answers. */
  answer: Answer<Provider> | null
  /** The control that leads to the choice of a provider, with this label. */
  choose: (label: string) => ReactNode
}

export function AnswerNotice({ providers, answer, choose }: AnswerNoticeProps) {
  if (providers.isError && !providers.data) {
    return (
      <Callout tone="danger" title="The model providers could not be loaded">
        <p>Nothing is sent before it is known who answers.</p>
        <Button size="sm" className="mt-2" loading={providers.isFetching} onClick={() => void providers.refetch()}>
          Try again
        </Button>
      </Callout>
    )
  }
  const missed = answer && missedChoice(answer)
  if (!answer || (answer.provider && !missed)) return null
  return (
    <Callout tone="warning">
      {missed ?? 'No model provider answers by default.'} {choose(missed ? 'Choose another one' : 'Choose one')} or{' '}
      <Link to="/settings/providers" className="text-accent-text hover:underline">
        open the model providers
      </Link>
    </Callout>
  )
}
