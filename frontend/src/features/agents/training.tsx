/** What the training of a model has to do with a period: the same words for agents, runs and trials. */
import type { components } from '@/lib/api/schema'
import { Badge, type Tone } from '@/ui'

export type Training = components['schemas']['TrainingOut']
type State = Training['state']

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']

/** `2025-06` → `June 2025`. */
export function monthName(month: string): string {
  const [year, number] = month.split('-')
  return `${MONTHS[Number(number) - 1] ?? month} ${year}`
}

const LABELS: Record<State, { label: string; tone: Tone }> = {
  after: { label: 'After the training', tone: 'success' },
  known: { label: 'Known to the model', tone: 'warning' },
  partly: { label: 'Partly known to the model', tone: 'warning' },
  unknown: { label: 'Training date not entered', tone: 'warning' },
  generated: { label: 'Generated market', tone: 'success' },
  untrained: { label: 'Demo model', tone: 'neutral' },
}

export function trainingText({ state, until }: Training): string {
  const month = until === null ? '' : monthName(until)
  switch (state) {
    case 'after':
      return `After the training of the model: its training data ends in ${month}, before the first day.`
    case 'known':
      return `Known to the model: its training data reaches ${month}, so it may remember what happened. The result says little about days it cannot know.`
    case 'partly':
      return `Partly known to the model: its training data ends in ${month}, inside this period.`
    case 'unknown':
      return 'Not known whether the model can remember this period, because no training date was entered. You can enter it with the provider in the settings.'
    case 'generated':
      return 'Generated market, unknown to every model.'
    case 'untrained':
      return 'The demo model follows fixed rules and was not trained on anything.'
  }
}

export function TrainingBadge({ training }: { training: Training }) {
  const info = LABELS[training.state]
  return (
    <Badge tone={info.tone} title={trainingText(training)}>
      {info.label}
    </Badge>
  )
}
