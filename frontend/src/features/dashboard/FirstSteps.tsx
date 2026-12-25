/**
 * The way into the application for a new user: five things to try and one to connect, ticked from what the user has
 * already done. It asks the server nothing once it was dismissed or finished, and it draws nothing before every answer
 * is in, so nobody who is past it sees it flash.
 */
import { useQueries } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { Link } from 'react-router'

import { cn } from '@/lib/cn'
import { announce } from '@/lib/mutations'
import { usePreferences } from '@/lib/preferences'
import { Button, Card, CheckIcon, useToast } from '@/ui'

import { useBacktests } from '../backtests/api'
import { useThreads } from '../copilot/api'
import { useProviders } from '../providers/api'
import { useAccounts, useWorlds } from '../simulator/api'
import { useCompetitions } from '../simulator/competitionApi'
import { joinState } from '../simulator/competitionText'
import { ordersQuery } from '../trade/api'

interface Step {
  title: string
  text: string
  to: string
  done: boolean
  optional?: boolean
}

export function FirstSteps() {
  const { firstSteps } = usePreferences()
  return firstSteps ? <Steps /> : null
}

function Steps() {
  const { setFirstSteps } = usePreferences()
  const toast = useToast()
  const [dismissed, setDismissed] = useState(false)
  const steps = useSteps()
  const complete = steps?.every((step) => step.done || step.optional) ?? false

  useEffect(() => {
    // Without the answer of the server the card stays away for now and the next visit tries again.
    if (complete) void setFirstSteps(false).catch(() => {})
    // The setter changes with every change of the profile; one request for one completion is enough.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [complete])

  if (!steps || complete || dismissed) return null

  const dismiss = () => {
    setDismissed(true)
    // The button goes away with the card: the keyboard goes on in the page, not at the start of the document.
    document.getElementById('main')?.focus({ preventScroll: true })
    announce(setFirstSteps(false), {
      onError: (error) => {
        setDismissed(false)
        toast.error('Could not hide the first steps', error)
      },
    })
  }

  const required = steps.filter((step) => !step.optional)
  return (
    <Card
      title="First steps"
      description={`${required.filter((step) => step.done).length} of ${required.length} done. All of it is simulated money.`}
      actions={
        <Button size="sm" variant="ghost" onClick={dismiss} aria-label="Dismiss the first steps">
          Dismiss
        </Button>
      }
    >
      <ol aria-label="First steps" className="grid gap-x-6 gap-y-3 md:grid-cols-2">
        {steps.map((step, index) => (
          <li key={step.to} className="flex items-start gap-2.5 text-sm">
            <span aria-hidden="true" className={cn('mt-px flex h-5 w-5 shrink-0 items-center justify-center rounded-full border text-2xs font-semibold', step.done ? 'border-transparent bg-success-soft text-success' : 'border-line-strong text-muted')}>
              {step.done ? <CheckIcon size={12} /> : index + 1}
            </span>
            <div className="min-w-0">
              <Link to={step.to} className="font-medium text-accent-text hover:underline">
                {step.title}
              </Link>
              {step.optional ? <span className="text-xs text-muted"> (optional)</span> : null}
              {step.done ? <span className="sr-only"> (done)</span> : null}
              <p className="text-xs text-muted">{step.text}</p>
            </div>
          </li>
        ))}
      </ol>
    </Card>
  )
}

/** The steps, or null while an answer they need is missing. */
function useSteps(): Step[] | null {
  const accounts = useAccounts(true)
  const worlds = useWorlds()
  const backtests = useBacktests({ limit: 1 })
  const threads = useThreads(false)
  const archived = useThreads(true, threads.data?.items.length === 0)
  const providers = useProviders()
  const competitions = useCompetitions({ mine: false, cursor: undefined, limit: 25 })

  const held = accounts.data ?? []
  const traded = held.some((account) => account.open_orders > 0 || account.positions_count > 0)
  const orders = useQueries({ queries: traded ? [] : held.map((account) => ordersQuery(account.id, { status: 'all', limit: 1 })) })
  const ordered = traded || orders.some((query) => (query.data?.items.length ?? 0) > 0)

  if (!accounts.data || !worlds.data || !backtests.data || !threads.data || !providers.data) return null
  if (threads.data.items.length === 0 && !archived.data) return null
  if (!ordered && orders.some((query) => !query.data)) return null
  // Only the wording depends on the competitions: a failure must not hide the steps.
  if (competitions.isPending) return null

  const open = competitions.data?.items.some((competition) => joinState(competition).offered) ?? false
  const joined = held.some((account) => account.competition_id !== null)
  const replayed = worlds.data.some((world) => world.kind === 'replay') || held.some((account) => account.world_kind === 'replay')
  return [
    { title: 'Create a paper account', text: 'It holds the simulated cash you trade with.', to: '/simulator/accounts', done: held.length > 0 },
    { title: 'Place a first order', text: 'The ticket shows the cost before you send it.', to: '/trade', done: ordered },
    joined || (open && !replayed)
      ? { title: 'Join a competition', text: `${joined ? '' : 'One is open now. '}Everybody trades the same market with the same cash.`, to: '/simulator/competitions', done: joined }
      : { title: 'Start a replay world', text: 'A market of the past with a clock of its own, which you move on day by day.', to: '/simulator/worlds', done: replayed },
    { title: 'Backtest a template', text: 'Take a finished strategy and see how it would have done.', to: '/strategies?tab=templates', done: backtests.data.items.length > 0 },
    { title: 'Ask the copilot', text: 'It answers with the tools of the platform, for example about a price or your account.', to: '/ai/copilot', done: threads.data.items.length > 0 || (archived.data?.items.length ?? 0) > 0 },
    { title: 'Connect your own model', text: 'With your own key or a local model server, a language model of your choice does the AI work.', to: '/settings/providers', done: providers.data.some((provider) => !provider.system && !provider.demo), optional: true },
  ]
}
