/**
 * The AI builder view: describe an idea, watch the status of the request, review the generated draft
 * (spec, explanation, assumptions, validation issues) and accept it into the editor. Nothing is saved until
 * the user saves the strategy. The view exists only when the API offers `POST /ai/strategy`.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router'

import { http } from '@/lib/api/client'
import { postStream } from '@/lib/stream/postStream'
import { Badge, Button, Callout, Card, Checkbox, CodeBlock, ErrorState, Field, SparklesIcon, Spinner, Textarea, keepPlace } from '@/ui'
import { Markdown } from '@/ui/Markdown'

import { AnswerNotice } from '../providers/AnswerNotice'
import { answeringProvider } from '../providers/answering'
import { providerKeys, useProviders } from '../providers/api'
import { providerLabel } from '../providers/ProviderPicker'
import { quantKeys } from './api'
import { pathLabel, pathSegments, specToText } from './spec'
import type { Issue, StrategySpec } from './types'

const AI_STRATEGY_PATH = '/api/v1/ai/strategy'

/** How to call the builder, read from the API's own description so the client never guesses field names. */
export interface AiBuilderRoute {
  /** Request field that carries the user's text. */
  promptField: string
  /** Request field that carries the spec to start from, when the route takes one. */
  specField: string | null
}

interface OpenApiDocument {
  paths?: Record<string, { post?: { requestBody?: { content?: Record<string, { schema?: SchemaNode }> } } }>
  components?: { schemas?: Record<string, SchemaNode> }
}
interface SchemaNode {
  $ref?: string
  properties?: Record<string, unknown>
}

const PROMPT_FIELDS = ['prompt', 'idea', 'description', 'message', 'text', 'request']
const SPEC_FIELDS = ['spec', 'current_spec', 'base_spec', 'draft']

/** Null when the document has no strategy-builder route. */
export function builderRouteOf(document: OpenApiDocument): AiBuilderRoute | null {
  const post = document.paths?.[AI_STRATEGY_PATH]?.post
  if (!post) return null
  let schema = post.requestBody?.content?.['application/json']?.schema
  if (schema?.$ref) schema = document.components?.schemas?.[schema.$ref.split('/').pop() ?? '']
  const properties = Object.keys(schema?.properties ?? {})
  return {
    promptField: PROMPT_FIELDS.find((name) => properties.includes(name)) ?? 'prompt',
    specField: SPEC_FIELDS.find((name) => properties.includes(name)) ?? null,
  }
}

/** Whether this installation offers the strategy builder (asked once from the served API description). */
export function useAiBuilderRoute() {
  return useQuery({
    queryKey: quantKeys.scope('ai-builder-route'),
    queryFn: async (): Promise<AiBuilderRoute | null> => builderRouteOf(await http.get<OpenApiDocument>('/openapi.json')),
    staleTime: Infinity,
    gcTime: Infinity,
    retry: false,
  })
}

const STAGES: Record<string, string> = {
  calling_model: 'Asking the model',
  validating: 'Validating the draft',
  repairing: 'Repairing the draft',
  checking_data: 'Checking the data of the symbols',
  drafting: 'Writing the draft',
  done: 'Done',
}

export function stageLabel(stage: string): string {
  return STAGES[stage] ?? stage.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase())
}

export interface Draft {
  spec: StrategySpec
  explanation: string
  assumptions: string[]
  /** Limits of the draft the model points out itself. */
  caveats: string[]
  /** Symbols the model proposes for the test. */
  suggestedSymbols: string[]
  issues: Issue[]
}

const strings = (value: unknown): string[] => (Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [])

function toDraft(data: { spec: unknown; explanation?: unknown; assumptions?: unknown; caveats?: unknown; suggested_symbols?: unknown; issues?: unknown }): Draft | null {
  if (typeof data.spec !== 'object' || data.spec === null || Array.isArray(data.spec)) return null
  const issues = Array.isArray(data.issues) ? data.issues : []
  return {
    spec: data.spec as StrategySpec,
    explanation: typeof data.explanation === 'string' ? data.explanation : '',
    assumptions: strings(data.assumptions),
    caveats: strings(data.caveats),
    suggestedSymbols: strings(data.suggested_symbols),
    issues: issues.flatMap((issue): Issue[] => {
      if (typeof issue === 'string') return [{ level: 'warning', path: '$', message: issue }]
      if (typeof issue === 'object' && issue !== null && typeof (issue as Issue).message === 'string') {
        const item = issue as Partial<Issue>
        return [{ level: item.level === 'error' ? 'error' : 'warning', path: item.path ?? '$', message: item.message ?? '' }]
      }
      return []
    }),
  }
}

export interface AiBuilderProps {
  route: AiBuilderRoute
  currentSpec: StrategySpec
  /** Put the draft into the editor (form and JSON views). */
  onAccept: (draft: Draft) => void
}

export function AiBuilder({ route, currentSpec, onAccept }: AiBuilderProps) {
  const [prompt, setPrompt] = useState('')
  const [refine, setRefine] = useState(false)
  const [running, setRunning] = useState(false)
  const [stages, setStages] = useState<string[]>([])
  const [text, setText] = useState('')
  const [draft, setDraft] = useState<Draft | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [stopReason, setStopReason] = useState<string | null>(null)
  const [demo, setDemo] = useState(false)
  const controller = useRef<AbortController | null>(null)
  const queryClient = useQueryClient()
  const providers = useProviders()
  /** Who gets the idea: always the default provider. Null as long as it is not known who that is; then nothing is sent. */
  const answer = providers.data ? answeringProvider(providers.data, { providerId: null, model: '' }) : null
  const provider = answer?.provider ?? null

  useEffect(() => () => controller.current?.abort(), [])

  const generate = async () => {
    if (!provider) return
    controller.current?.abort()
    const abort = new AbortController()
    controller.current = abort
    setRunning(true)
    setStages([])
    setText('')
    setDraft(null)
    setError(null)
    setStopReason(null)
    // The provider that the page names: the request goes to no other.
    const body: Record<string, unknown> = { [route.promptField]: prompt.trim(), provider_id: provider.id }
    if (refine && route.specField) body[route.specField] = currentSpec
    try {
      for await (const event of postStream('/ai/strategy', body, { signal: abort.signal })) {
        if (event.event === 'message.start') {
          setDemo((event.data as { provider: { demo?: boolean } }).provider.demo === true)
        } else if (event.event === 'status') {
          const stage = (event.data as { stage: string }).stage
          setStages((current) => (current[current.length - 1] === stage ? current : [...current, stage]))
        } else if (event.event === 'text.delta') {
          setText((current) => current + (event.data as { text: string }).text)
        } else if (event.event === 'draft') {
          setDraft(toDraft(event.data as { spec: unknown }))
        } else if (event.event === 'message.end') {
          setStopReason((event.data as { stop_reason: string }).stop_reason)
        }
      }
      if (abort.signal.aborted && controller.current === abort) setStopReason('canceled') // the server cannot tell any more
    } catch (failure) {
      setError(failure)
      // The provider that the page named may be disabled or gone by now.
      void queryClient.invalidateQueries({ queryKey: providerKeys.all })
    } finally {
      if (controller.current === abort) {
        controller.current = null
        setRunning(false)
      }
    }
  }

  /** The draft goes with everything that was said about its making. */
  const discard = () => {
    setDraft(null)
    setStages([])
    setText('')
    setStopReason(null)
  }

  const draftErrors = draft?.issues.filter((issue) => issue.level === 'error').length ?? 0

  return (
    <div className="flex flex-col gap-4">
      <Card
        title="Describe the idea"
        description={
          <>
            <span className="wrap-anywhere">{provider ? providerLabel(provider) : 'Your default model provider'}</span> turns the description into a strategy document. It is a draft: review it, then accept it into the editor.
          </>
        }
      >
        <form
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault()
            if (prompt.trim() !== '' && !running) void generate()
          }}
        >
          <Field label="Idea" hint="Say what to buy and when, when to sell, on which symbols, and how much risk to take.">
            <Textarea rows={4} value={prompt} maxLength={4000} placeholder="Buy large technology stocks when the 20-day average crosses above the 100-day average while the market is above its 200-day average; exit on the opposite cross; risk 8% per position." onChange={(event) => setPrompt(event.target.value)} />
          </Field>
          {route.specField ? <Checkbox label="Start from the strategy in the editor" description="The model changes the current document instead of writing a new one." checked={refine} onCheckedChange={setRefine} /> : null}
          {answer && !provider ? (
            <Callout tone="warning">
              No model provider answers by default. Add one under{' '}
              <Link to="/settings/providers" className="text-accent-text hover:underline">
                Settings → Model providers
              </Link>
              , or make one of yours the default there.
            </Callout>
          ) : (
            <AnswerNotice providers={providers} answer={answer} choose={() => null} />
          )}
          <div className="flex items-center gap-2">
            <Button type="submit" variant="primary" disabled={prompt.trim() === '' || !provider} loading={running} leftIcon={<SparklesIcon size={14} />}>
              Generate draft
            </Button>
            {running ? (
              <Button ref={keepPlace} type="button" onClick={() => controller.current?.abort()}>
                Stop
              </Button>
            ) : null}
          </div>
        </form>
      </Card>

      {running || stages.length > 0 || error ? (
        <Card title="Progress" as="section" aria-label="Builder progress">
          <ol className="flex flex-col gap-1 text-sm" aria-live="polite">
            {stages.map((stage, index) => (
              <li key={`${stage}-${index}`} className="flex items-center gap-2 text-fg">
                {index < stages.length - 1 || draft ? <span aria-hidden="true">✓</span> : running ? <Spinner size={12} /> : <span aria-hidden="true">–</span>}
                {stageLabel(stage)}
              </li>
            ))}
            {running && stages.length === 0 ? (
              <li className="flex items-center gap-2 text-muted">
                <Spinner size={12} /> Starting…
              </li>
            ) : null}
          </ol>
          {text && !draft ? <Markdown className="mt-3 text-sm">{text}</Markdown> : null}
          {error ? <ErrorState compact className="mt-3" error={error} title="The builder could not finish" onRetry={provider ? () => void generate() : undefined} /> : null}
          {!running && !error && !draft && stopReason ? (
            <Callout tone="warning" className="mt-3" title="No draft was produced">
              {stopReason === 'refusal' ? 'The model declined the request.' : stopReason === 'canceled' ? 'The request was stopped.' : `The model stopped (${stopReason.replace(/_/g, ' ')}).`} Change the description and try again.
            </Callout>
          ) : null}
        </Card>
      ) : null}

      {draft ? (
        <Card
          title="Draft"
          description="Generated by a model: it can be wrong. Check the rules and run a backtest before relying on it."
          as="section"
          aria-label="Draft"
          actions={
            <div className="flex items-center gap-2">
              <Button ref={keepPlace} onClick={discard}>
                Discard
              </Button>
              <Button variant="primary" onClick={() => onAccept(draft)}>
                Accept into editor
              </Button>
            </div>
          }
        >
          <div className="flex flex-col gap-4">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-medium text-fg">{draft.spec.name ?? 'Unnamed strategy'}</span>
              <Badge tone="info">AI-generated</Badge>
              {demo ? <Badge tone="warning">Demo output</Badge> : null}
              {draftErrors > 0 ? (
                <Badge tone="danger" icon>
                  {draftErrors} {draftErrors === 1 ? 'error' : 'errors'}
                </Badge>
              ) : (
                <Badge tone="success" icon>
                  Valid
                </Badge>
              )}
            </div>
            {draft.explanation ? (
              <section aria-label="Explanation">
                <h3 className="mb-1 text-sm font-semibold text-fg">Explanation</h3>
                <Markdown className="text-sm">{draft.explanation}</Markdown>
              </section>
            ) : null}
            {draft.assumptions.length > 0 ? (
              <section aria-label="Assumptions">
                <h3 className="mb-1 text-sm font-semibold text-fg">Assumptions</h3>
                <ul className="list-disc space-y-1 pl-5 text-sm text-fg">
                  {draft.assumptions.map((assumption, index) => (
                    <li key={index}>{assumption}</li>
                  ))}
                </ul>
              </section>
            ) : null}
            {draft.caveats.length > 0 ? (
              <section aria-label="Caveats">
                <h3 className="mb-1 text-sm font-semibold text-fg">Caveats</h3>
                <ul className="list-disc space-y-1 pl-5 text-sm text-fg">
                  {draft.caveats.map((caveat, index) => (
                    <li key={index}>{caveat}</li>
                  ))}
                </ul>
              </section>
            ) : null}
            {draft.suggestedSymbols.length > 0 ? (
              <p className="text-sm text-fg">
                <span className="font-medium">Suggested symbols:</span> <span className="font-mono text-xs">{draft.suggestedSymbols.join(', ')}</span>
              </p>
            ) : null}
            {draft.issues.length > 0 ? (
              <section aria-label="Issues">
                <h3 className="mb-1 text-sm font-semibold text-fg">Issues</h3>
                <ul className="flex flex-col gap-1 text-sm">
                  {draft.issues.map((issue, index) => (
                    <li key={index} className="text-fg">
                      <Badge tone={issue.level === 'error' ? 'danger' : 'warning'}>{issue.level === 'error' ? 'Error' : 'Warning'}</Badge>{' '}
                      {pathSegments(issue.path).length > 0 ? <span className="font-mono text-xs text-muted">{pathLabel(issue.path)} </span> : null}
                      {issue.message}
                    </li>
                  ))}
                </ul>
              </section>
            ) : null}
            <CodeBlock title="Generated spec" language="json" code={specToText(draft.spec)} maxHeight="24rem" />
          </div>
        </Card>
      ) : null}
    </div>
  )
}
