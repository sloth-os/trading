/**
 * The strategy editor. One spec, three synchronized views: the form, the JSON text and (when the API offers
 * it) the AI builder. The spec is validated by the server while it is edited; every issue is linked to the
 * form field its JSON path names.
 */
import { useEffect, useMemo, useReducer, useRef, useState, type ReactNode } from 'react'
import { Link, useBlocker, useNavigate, useParams, useSearchParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { isApiError } from '@/lib/api'
import { formatNumber } from '@/lib/format'
import { announce, useWhenGone } from '@/lib/mutations'
import { Badge, Button, Callout, Checkbox, Dialog, DropdownMenu, ErrorState, Field, Input, MoreIcon, PageHeader, PlayIcon, RefreshFailed, Skeleton, Tabs, Textarea, useConfirm, useToast, type MenuItem } from '@/ui'

import { AiBuilder, useAiBuilderRoute } from './AiBuilder'
import { languageOf, useReference, useStrategy, useStrategyMutations, useValidation } from './api'
import { SuggestionsProvider } from './ExpressionInput'
import { focusSpecPath, IssuesProvider } from './fields'
import { IssuesPanel } from './IssuesPanel'
import { JsonView } from './JsonView'
import { ReferenceDrawer } from './ReferenceDrawer'
import { buildSuggestions, countIssues, editorReducer, initEditor, sameSpec, STARTER_SPEC } from './spec'
import { SpecForm } from './SpecForm'
import type { Issue, Strategy, StrategySpec } from './types'
import { VersionHistory } from './VersionHistory'

type View = 'form' | 'json' | 'ai'

function issuesOfError(error: unknown): Issue[] | null {
  if (!isApiError(error) || error.code !== 'invalid_strategy') return null
  const found = error.details.issues
  return Array.isArray(found) ? (found as Issue[]) : null
}

interface SettingsDialogProps {
  strategy: Strategy
  open: boolean
  onOpenChange: (open: boolean) => void
}

function SettingsDialog({ strategy, open, onOpenChange }: SettingsDialogProps) {
  const { update } = useStrategyMutations()
  const toast = useToast()
  const whenGone = useWhenGone(open)
  const [name, setName] = useState(strategy.name)
  const [description, setDescription] = useState(strategy.description)
  const [tags, setTags] = useState(strategy.tags.join(', '))
  const [isPublic, setIsPublic] = useState(strategy.visibility === 'public')
  const [archived, setArchived] = useState(strategy.archived)
  useEffect(() => {
    if (!open) return
    setName(strategy.name)
    setDescription(strategy.description)
    setTags(strategy.tags.join(', '))
    setIsPublic(strategy.visibility === 'public')
    setArchived(strategy.archived)
  }, [open, strategy])
  const save = () =>
    announce(update.mutateAsync(
      {
        id: strategy.id,
        changes: {
          name: name.trim(),
          description,
          tags: tags
            .split(',')
            .map((tag) => tag.trim())
            .filter(Boolean),
          visibility: isPublic ? 'public' : 'private',
          archived,
        },
      },
      {
        onSuccess: () => onOpenChange(false),
      },
    ), { onSuccess: () => toast.success('Strategy settings saved'), onError: whenGone((error) => toast.error('Could not save the strategy settings', error)) })
  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      title="Strategy settings"
      description="How the strategy appears in your library and whether others can see it."
      footer={
        <>
          <Button onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button variant="primary" loading={update.isPending} disabled={name.trim() === ''} onClick={save}>
            Save settings
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-3">
        <Field label="Library name" required>
          <Input value={name} maxLength={100} onChange={(event) => setName(event.target.value)} />
        </Field>
        <Field label="Library description">
          <Textarea rows={3} value={description} maxLength={2000} onChange={(event) => setDescription(event.target.value)} />
        </Field>
        <Field label="Tags" hint="Separated by commas, at most ten.">
          <Input value={tags} onChange={(event) => setTags(event.target.value)} />
        </Field>
        <Checkbox label="Share in the public gallery" description="Other users can read and fork the strategy. Your backtests and bots stay private." checked={isPublic} onCheckedChange={setIsPublic} />
        <Checkbox label="Archived" description="Hidden from the library unless archived strategies are shown." checked={archived} onCheckedChange={setArchived} />
        {update.error ? <ErrorState compact error={update.error} title="Could not save the settings" /> : null}
      </div>
    </Dialog>
  )
}

interface EditorProps {
  /** Null for a strategy that has not been saved yet. */
  strategy: Strategy | null
  initialSpec: StrategySpec
  /** Shown under the header, for example that the strategy could not be read again. */
  notice?: ReactNode
}

export function StrategyEditor({ strategy, initialSpec, notice }: EditorProps) {
  const navigate = useNavigate()
  const toast = useToast()
  const whenGone = useWhenGone()
  const confirm = useConfirm()
  const [searchParams, setSearchParams] = useSearchParams()
  const [state, dispatch] = useReducer(editorReducer, initialSpec, initEditor)
  /** The saved version the editor continues from. */
  const [base, setBase] = useState<{ version: number; spec: StrategySpec }>({ version: strategy?.version ?? 0, spec: initialSpec })
  /** Unsaved edits that made way for a newer version, until they are taken back or dropped. */
  const [setAside, setSetAside] = useState<{ version: number; spec: StrategySpec; text: string } | null>(null)
  /** The newer version the user chose to ignore. */
  const [ignored, setIgnored] = useState(0)
  const reference = useReference()
  const language = languageOf(reference.data)
  const aiRoute = useAiBuilderRoute().data ?? null
  const { create, update, fork, remove } = useStrategyMutations()

  const requested = searchParams.get('view')
  const view: View = requested === 'json' ? 'json' : requested === 'ai' && aiRoute ? 'ai' : 'form'
  const setView = (next: View) =>
    setSearchParams(
      (current) => {
        const params = new URLSearchParams(current)
        if (next === 'form') params.delete('view')
        else params.set('view', next)
        return params
      },
      { replace: true },
    )

  const validation = useValidation(state.spec, state.parseError === null)
  const [saveIssues, setSaveIssues] = useState<Issue[] | null>(null)
  const issues: readonly Issue[] = useMemo(() => saveIssues ?? validation.data?.issues ?? [], [saveIssues, validation.data])
  const counts = countIssues(issues)
  const suggestions = useMemo(() => buildSuggestions(language, state.spec), [language, state.spec])

  const dirty = state.parseError !== null || !sameSpec(state.spec, base.spec)
  const isNew = strategy === null
  // Edits that were set aside are not saved anywhere either.
  const unsaved = dirty || setAside !== null
  useEffect(() => {
    if (!unsaved) return
    const warn = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [unsaved])

  // Leaving inside the application discards the edits as surely as closing the tab does.
  const leaving = useRef(false)
  const blocker = useBlocker(({ currentLocation, nextLocation }) => unsaved && !leaving.current && currentLocation.pathname !== nextLocation.pathname)
  useEffect(() => {
    if (blocker.state !== 'blocked') return
    void confirm({ title: 'Discard the unsaved changes?', description: 'The strategy has edits that are not saved as a version yet.', confirmLabel: 'Discard changes', cancelLabel: 'Keep editing', tone: 'danger' }).then((ok) => (ok ? blocker.proceed() : blocker.reset()))
  }, [blocker, confirm])

  const change = (action: Parameters<typeof dispatch>[0]) => {
    setSaveIssues(null)
    dispatch(action)
  }

  /* Focus the field an issue points at: switch to the form first, then focus once it is on screen. */
  const formRef = useRef<HTMLDivElement>(null)
  const [focusPath, setFocusPath] = useState<string | null>(null)
  useEffect(() => {
    if (focusPath === null || view !== 'form') return
    const frame = requestAnimationFrame(() => {
      if (formRef.current) focusSpecPath(formRef.current, focusPath)
      setFocusPath(null)
    })
    return () => cancelAnimationFrame(frame)
  }, [focusPath, view])
  const goTo = (issue: Issue) => {
    setView('form')
    setFocusPath(issue.path)
  }

  const [noteOpen, setNoteOpen] = useState(false)
  const [note, setNote] = useState('')
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [referenceOpen, setReferenceOpen] = useState(false)
  const saving = create.isPending || update.isPending
  const saveError = create.error ?? update.error
  const onSaveError = (error: unknown) => {
    const found = issuesOfError(error)
    if (found) setSaveIssues(found)
    setNoteOpen(false)
  }
  const save = () => {
    const spec = state.spec
    if (isNew) {
      announce(create.mutateAsync(
        { spec, note: note.trim() },
        {
          onSuccess: (result) => {
            setBase({ version: result.version, spec })
            leaving.current = true
            void navigate(`/strategies/${result.id}`, { replace: true })
          },
          onError: onSaveError,
        },
      ), { onSuccess: (result) => toast.success('Strategy saved', `${result.name} is in your library.`), onError: whenGone((error) => toast.error('Could not save the strategy', error)) })
    } else {
      announce(update.mutateAsync(
        { id: strategy.id, changes: { spec: spec as Record<string, unknown>, note: note.trim() } },
        {
          onSuccess: (result) => {
            setBase({ version: result.version, spec })
            setNote('')
            setNoteOpen(false)
          },
          onError: onSaveError,
        },
      ), {
        onSuccess: (result) => toast.success(`Saved as version ${result.version}`, result.version > base.version + 1 ? `It continues from version ${base.version}. What was saved in between is in the version history.` : undefined),
        onError: whenGone((error) => toast.error('Could not save the strategy', error)),
      })
    }
  }

  // Nothing is lost either way: a loaded version leaves the edits set aside, and saving on never replaces a version.
  const newer = strategy !== null && strategy.version > base.version && !update.isPending ? strategy : null
  const loadNewer = (latest: Strategy) => {
    if (dirty) setSetAside({ version: base.version, spec: state.spec, text: state.text })
    const spec = latest.spec as StrategySpec
    setBase({ version: latest.version, spec })
    change({ type: 'replace', spec })
  }
  const takeBack = (edits: NonNullable<typeof setAside>) => {
    change({ type: 'replace', spec: edits.spec })
    change({ type: 'text', text: edits.text })
    setSetAside(null)
  }

  const canSave = dirty && state.parseError === null && !saving
  const runPath = strategy ? `/backtests/new?strategy=${strategy.id}` : ''
  const menu: MenuItem[] = [
    { label: 'Expression reference', onSelect: () => setReferenceOpen(true) },
    ...(strategy
      ? ([
          { label: 'Version history', onSelect: () => setHistoryOpen(true) },
          { label: 'Strategy settings', onSelect: () => setSettingsOpen(true) },
          { type: 'separator' },
          { label: 'Optimize parameters', disabled: dirty, onSelect: () => void navigate(`/backtests/optimizations/new?strategy=${strategy.id}`) },
          { label: 'Deploy as a bot', disabled: dirty, onSelect: () => void navigate(`/bots?deploy=${strategy.id}`) },
          {
            label: 'Fork',
            hint: 'Copy into a new strategy',
            onSelect: () =>
              announce(fork.mutateAsync({ id: strategy.id }, { onSuccess: (copy) => void navigate(`/strategies/${copy.id}`) }), {
                onSuccess: (copy) => toast.success('Strategy forked', `${copy.name} is a copy you can change freely.`),
                onError: (error) => toast.error('Could not fork the strategy', error),
              }),
          },
          { type: 'separator' },
          {
            label: 'Delete strategy',
            tone: 'danger',
            onSelect: async () => {
              const ok = await confirm({
                title: `Delete ${strategy.name}?`,
                description: 'The strategy and its version history are removed. Backtests, optimizations and bots keep their own copy of the spec.',
                confirmLabel: 'Delete strategy',
                tone: 'danger',
              })
              if (!ok) return
              const leave = () => {
                leaving.current = true
                void navigate('/strategies')
              }
              announce(remove.mutateAsync(strategy.id, { onSuccess: leave }), {
                onSuccess: () => toast.success('Strategy deleted'),
                onError: (error) => toast.error('Could not delete the strategy', error),
              })
            },
          },
        ] satisfies MenuItem[])
      : []),
  ]

  const disabledByParse = state.parseError !== null
  const formView = (
    <div ref={formRef}>
      <SpecForm
        spec={state.spec}
        disabled={disabledByParse}
        onChange={(updateSpec) => change({ type: 'form', update: updateSpec })}
        notice={
          disabledByParse ? (
            <Callout tone="warning" title="The JSON text has a syntax error">
              The form shows the last version that parsed and is read-only until the text is fixed.{' '}
              <Button variant="link" onClick={() => setView('json')}>
                Open the JSON view
              </Button>
            </Callout>
          ) : null
        }
      />
    </div>
  )

  return (
    <IssuesProvider issues={issues}>
      <SuggestionsProvider value={suggestions}>
        <PageHeader
          eyebrow={<Link to="/strategies">Strategies</Link>}
          title={isNew ? state.spec.name || 'New strategy' : strategy.name}
          name={isNew ? 'New strategy' : `${strategy.name} · Strategy`}
          description={
            <span className="flex flex-wrap items-center gap-2">
              {isNew ? <Badge>Not saved yet</Badge> : <Badge>Version {base.version}</Badge>}
              {strategy?.visibility === 'public' ? <Badge tone="info">Public</Badge> : null}
              {strategy?.archived ? <Badge tone="warning">Archived</Badge> : null}
              {strategy && strategy.tries > 0 ? <span title="Stored backtests of all versions and every parameter set of its searches, deleted reports included">{strategy.tries === 1 ? 'Tried once' : `Tried ${formatNumber(strategy.tries, { decimals: 0 })} times`}</span> : null}
              {dirty ? (
                <Badge tone="warning" icon>
                  Unsaved changes
                </Badge>
              ) : null}
            </span>
          }
          actions={
            <>
              {strategy ? (
                dirty ? (
                  <Button disabled leftIcon={<PlayIcon size={14} />} title="Save the changes first: a backtest runs a saved version.">
                    Run backtest
                  </Button>
                ) : (
                  <Button asChild leftIcon={<PlayIcon size={14} />}>
                    <Link to={runPath}>Run backtest</Link>
                  </Button>
                )
              ) : null}
              <Button variant="primary" disabled={!canSave} loading={saving} onClick={() => (isNew ? save() : setNoteOpen(true))}>
                {isNew ? 'Save strategy' : 'Save new version'}
              </Button>
              <DropdownMenu
                align="end"
                items={menu}
                trigger={
                  <Button aria-label="More actions" leftIcon={<MoreIcon size={16} />}>
                    More
                  </Button>
                }
              />
            </>
          }
        />
        {notice}
        {newer && newer.version !== ignored ? (
          <Callout tone="info" className="mb-4" title={`Version ${newer.version} was saved elsewhere`}>
            <p>
              This editor continues from version {base.version}.{' '}
              {dirty ? `Loading version ${newer.version} sets your unsaved edits aside; you can take them back.` : ''} If you go on here, saving creates version {newer.version + 1}, and version {newer.version} stays in the
              history.
            </p>
            <div className="mt-2 flex flex-wrap gap-2">
              <Button size="sm" variant="primary" onClick={() => loadNewer(newer)}>
                Load version {newer.version}
              </Button>
              <Button size="sm" onClick={() => setIgnored(newer.version)}>
                Go on with version {base.version}
              </Button>
            </div>
          </Callout>
        ) : null}
        {setAside ? (
          <Callout tone="info" className="mb-4" title="Your unsaved edits are set aside">
            <p>They were made on version {setAside.version}. Taking them back replaces what the editor shows now; nothing is saved until you save.</p>
            <div className="mt-2 flex flex-wrap gap-2">
              <Button size="sm" onClick={() => takeBack(setAside)}>
                Take my edits back
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setSetAside(null)}>
                Drop them
              </Button>
            </div>
          </Callout>
        ) : null}
        {saveError && !issuesOfError(saveError) ? <ErrorState compact className="mb-4" error={saveError} title="Could not save the strategy" /> : null}
        {saveIssues ? (
          <Callout tone="danger" className="mb-4" title="The strategy was not saved">
            The server found {saveIssues.length === 1 ? 'a problem' : `${saveIssues.length} problems`}. They are listed under Validation.
          </Callout>
        ) : null}
        <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_22rem]">
          <div className="min-w-0 xl:order-none">
            <Tabs<View>
              aria-label="Editor views"
              value={view}
              onValueChange={setView}
              tabs={[
                { value: 'form', label: 'Form', content: formView },
                {
                  value: 'json',
                  label: 'JSON',
                  content: <JsonView text={state.text} parseError={state.parseError} onChange={(text) => change({ type: 'text', text })} onFormat={() => change({ type: 'format' })} />,
                },
                ...(aiRoute
                  ? [
                      {
                        value: 'ai' as const,
                        label: 'AI builder',
                        content: (
                          <AiBuilder
                            route={aiRoute}
                            currentSpec={state.spec}
                            onAccept={(draft) => {
                              change({ type: 'replace', spec: draft.spec })
                              setNote('AI builder draft')
                              setView('form')
                              toast.success('Draft loaded into the editor', 'Review it, then save to keep it.')
                            }}
                          />
                        ),
                      },
                    ]
                  : []),
              ]}
            />
          </div>
          <aside className="order-first xl:sticky xl:top-4 xl:order-none" aria-label="Validation results">
            <IssuesPanel
              issues={issues}
              pending={validation.pending && saveIssues === null}
              checked={validation.data !== undefined || saveIssues !== null}
              error={saveIssues ? undefined : validation.error}
              onRetry={() => void validation.refetch()}
              blocked={disabledByParse}
              onGoTo={goTo}
            />
          </aside>
        </div>

        <Dialog
          open={noteOpen}
          onOpenChange={setNoteOpen}
          title="Save a new version"
          description={strategy ? `The current version is ${strategy.version}. Earlier versions stay available in the history.` : undefined}
          footer={
            <>
              <Button onClick={() => setNoteOpen(false)}>Cancel</Button>
              <Button variant="primary" loading={saving} onClick={save}>
                Save version
              </Button>
            </>
          }
        >
          <form
            className="flex flex-col gap-3"
            onSubmit={(event) => {
              event.preventDefault()
              save()
            }}
          >
            {counts.errors > 0 ? <Callout tone="warning">The validator reports {counts.errors === 1 ? 'an error' : `${counts.errors} errors`}; the server will refuse the version until they are fixed.</Callout> : null}
            <Field label="What changed" labelAside="optional" hint="Shown in the version history.">
              <Input value={note} maxLength={300} autoFocus onChange={(event) => setNote(event.target.value)} />
            </Field>
          </form>
        </Dialog>
        {strategy ? (
          <>
            <SettingsDialog strategy={strategy} open={settingsOpen} onOpenChange={setSettingsOpen} />
            <VersionHistory
              strategyId={strategy.id}
              currentVersion={strategy.version}
              open={historyOpen}
              onOpenChange={setHistoryOpen}
              onLoad={(version, spec) => {
                change({ type: 'replace', spec })
                setNote(`Restored version ${version}`)
                toast.info(`Version ${version} loaded`, 'Save to make it the current version.')
              }}
            />
          </>
        ) : null}
        <ReferenceDrawer open={referenceOpen} onOpenChange={setReferenceOpen} />
      </SuggestionsProvider>
    </IssuesProvider>
  )
}

export function StrategyEditorPage() {
  const params = useParams()
  const isNew = params.strategyId === undefined || params.strategyId === 'new'
  const id = isNew ? null : Number(params.strategyId)
  const valid = id === null || (Number.isInteger(id) && id > 0)
  const strategy = useStrategy(valid ? id : null, { watch: true })
  // The editor opens on the current version: a copy remembered from an earlier visit is refreshed first.
  const [openId, setOpenId] = useState<number | null>(null)
  const ready = strategy.data !== undefined && (openId === id || strategy.isFetchedAfterMount || !strategy.isFetching)
  useEffect(() => {
    if (ready) setOpenId(id)
  }, [ready, id])
  useProvidePageContext({ page: 'strategy', strategyId: id ?? undefined })

  if (!valid) return <ErrorState error={new Error('This address does not name a strategy.')} title="Strategy not found" />
  if (isNew) return <StrategyEditor key="new" strategy={null} initialSpec={STARTER_SPEC} />
  if (strategy.isPending || (strategy.data && !ready)) {
    return (
      <div role="status" aria-label="Loading strategy" className="flex flex-col gap-4">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-72 w-full" />
      </div>
    )
  }
  // An editor that is open stays open when a background refresh fails: it holds the unsaved edits.
  if (!strategy.data) return <ErrorState error={strategy.error} title="Could not load the strategy" onRetry={() => void strategy.refetch()} />
  // Remount per strategy: the editor's state belongs to one document.
  return <StrategyEditor key={strategy.data.id} strategy={strategy.data} initialSpec={strategy.data.spec as StrategySpec} notice={<RefreshFailed queries={[strategy]} className="mb-4" />} />
}
