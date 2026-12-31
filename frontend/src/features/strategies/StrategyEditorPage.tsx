/**
 * The strategy editor. One spec, three synchronized views: the form, the JSON text and (when the API offers
 * it) the AI builder. The spec is validated by the server while it is edited; every issue is linked to the
 * form field its JSON path names.
 */
import { useEffect, useMemo, useReducer, useRef, useState, type ReactNode } from 'react'
import { Link, useBlocker, useNavigate, useParams, useSearchParams } from 'react-router'

import { useProvidePageContext } from '@/app/pageContext'
import { isApiError, isGone } from '@/lib/api'
import { formatNumber } from '@/lib/format'
import { announce, useWhenGone } from '@/lib/mutations'
import { Badge, Button, Callout, Checkbox, Dialog, DropdownMenu, EmptyState, ErrorState, Field, Input, MoreIcon, PageHeader, PlayIcon, RefreshFailed, Skeleton, Tabs, Textarea, useConfirm, useToast, type MenuItem } from '@/ui'

import { AiBuilder, useAiBuilderRoute } from './AiBuilder'
import { languageOf, MAYBE_CREATED, useReference, useStrategy, useStrategyMutations, useValidation, useVersions } from './api'
import { SuggestionsProvider } from './ExpressionInput'
import { focusSpecPath, IssuesProvider } from './fields'
import { IssuesPanel } from './IssuesPanel'
import { JsonView } from './JsonView'
import { ReferenceDrawer } from './ReferenceDrawer'
import { buildSuggestions, countIssues, editorReducer, initEditor, sameSpec, specChanges, STARTER_SPEC } from './spec'
import { SpecForm } from './SpecForm'
import type { Issue, Strategy, StrategySpec } from './types'
import { VersionHistory } from './VersionHistory'

type View = 'form' | 'json' | 'ai'

function issuesOfError(error: unknown): Issue[] | null {
  if (!isApiError(error) || error.code !== 'invalid_strategy') return null
  const found = error.details.issues
  return Array.isArray(found) ? (found as Issue[]) : null
}

/**
 * Rendered only while it is open. The fields begin with what the strategy holds then: it is read again every few
 * seconds, which must not touch what somebody is typing.
 */
function SettingsDialog({ strategy, onClose }: { strategy: Strategy; onClose: () => void }) {
  const { update } = useStrategyMutations()
  const toast = useToast()
  const whenGone = useWhenGone()
  const [name, setName] = useState(strategy.name)
  const [description, setDescription] = useState(strategy.description)
  const [tags, setTags] = useState(strategy.tags.join(', '))
  const [isPublic, setIsPublic] = useState(strategy.visibility === 'public')
  const [archived, setArchived] = useState(strategy.archived)
  const save = () => {
    if (name.trim() === '' || update.isPending) return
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
        onSuccess: onClose,
      },
    ), { onSuccess: () => toast.success('Strategy settings saved'), onError: whenGone((error) => toast.error('Could not save the strategy settings', error)) })
  }
  return (
    <Dialog
      open
      onOpenChange={(open) => !open && onClose()}
      title="Strategy settings"
      description="How the strategy appears in your library and whether others can see it."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form="strategy-settings" loading={update.isPending} disabled={name.trim() === ''}>
            Save settings
          </Button>
        </>
      }
    >
      <form
        id="strategy-settings"
        className="flex flex-col gap-3"
        onSubmit={(event) => {
          event.preventDefault()
          save()
        }}
      >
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
      </form>
    </Dialog>
  )
}

/** What the history will say about the version that is saved next. */
interface Origin {
  note: string
  source: 'user' | 'ai'
}
const EDITED: Origin = { note: '', source: 'user' }

/** Unsaved edits that made way for another document, with what belongs to them. */
interface Edits extends Origin {
  /** The version they were made on; 0 when the strategy was not saved yet. */
  version: number
  spec: StrategySpec
  text: string
  /** What took their place, as the end of a sentence: "before version 2 was loaded". */
  before: string
}

interface EditorProps {
  /** Null for a strategy that has not been saved yet. */
  strategy: Strategy | null
  initialSpec: StrategySpec
  /** The strategy that was open here is there no more. What stands in the editor can be saved as a new one. */
  gone?: boolean
  /** Shown under the header, for example that the strategy could not be read again. */
  notice?: ReactNode
  /** The first save of a new strategy, told before its address is opened. */
  onCreated?: (strategyId: number) => void
}

function StrategyMissing() {
  return <EmptyState title="This strategy does not exist" description="It may have been deleted, or it belongs to somebody else. Strategies that others share are in the public gallery." action={<Button asChild><Link to="/strategies">Back to the strategies</Link></Button>} />
}

export function StrategyEditor({ strategy, initialSpec, gone = false, notice, onCreated }: EditorProps) {
  const navigate = useNavigate()
  const toast = useToast()
  const whenGone = useWhenGone()
  const confirm = useConfirm()
  const [searchParams, setSearchParams] = useSearchParams()
  const [state, dispatch] = useReducer(editorReducer, initialSpec, initEditor)
  /** The saved version the editor continues from. */
  const [base, setBase] = useState<{ version: number; spec: StrategySpec }>({ version: strategy?.version ?? 0, spec: initialSpec })
  /** Edits that made way for another document, until they are taken back or dropped. */
  const [setAside, setSetAside] = useState<Edits[]>([])
  const [origin, setOrigin] = useState(EDITED)
  /** The version that was loaded from the history. While the editor shows just that, nothing is lost with it. */
  const [loaded, setLoaded] = useState(initialSpec)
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
  const unsaved = dirty || setAside.length > 0
  useEffect(() => {
    if (!unsaved) return
    const warn = (event: BeforeUnloadEvent) => event.preventDefault()
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [unsaved])

  // Leaving inside the application discards the edits as surely as closing the tab does.
  const leaving = useRef(false)
  useEffect(() => {
    leaving.current = false
  }, [strategy?.id])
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
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [historyOpen, setHistoryOpen] = useState(false)
  const [referenceOpen, setReferenceOpen] = useState(false)
  // A new name in the form renames the strategy. A name given in the settings stays while the form keeps its own.
  const formName = typeof state.spec.name === 'string' ? state.spec.name.trim() : ''
  const newName = strategy !== null && state.spec.name !== base.spec.name && formName !== strategy.name && formName !== '' && formName.length <= 100 ? formName : null
  const saving = create.isPending || update.isPending
  const saveError = create.error ?? update.error
  const onSaveError = (error: unknown) => {
    const found = issuesOfError(error)
    if (found) setSaveIssues(found)
    setNoteOpen(false)
  }
  const save = () => {
    const spec = state.spec
    const about = { note: origin.note.trim(), source: origin.source }
    if (isNew) {
      announce(create.mutateAsync(
        { spec, ...about },
        {
          onSuccess: (result) => {
            setBase({ version: result.version, spec })
            setOrigin(EDITED)
            // When these were the edits of a strategy that has been deleted meanwhile, what was said about saving it is over.
            setNoteOpen(false)
            update.reset()
            onCreated?.(result.id)
            leaving.current = true
            void navigate(`/strategies/${result.id}`, { replace: true })
          },
          onError: onSaveError,
        },
      ), { onSuccess: (result) => toast.success('Strategy saved', `${result.name} is in your library.`), onError: whenGone((error) => toast.error('Could not save the strategy', error, MAYBE_CREATED)) })
    } else {
      announce(update.mutateAsync(
        { id: strategy.id, changes: { spec: spec as Record<string, unknown>, ...about, ...(newName ? { name: newName } : {}) } },
        {
          onSuccess: (result) => {
            setBase({ version: result.version, spec })
            setOrigin(EDITED)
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

  // Nothing is lost whatever takes the place of the edits: they are set aside, and saving on never replaces a version.
  const show = (spec: StrategySpec, next: Origin, before: string) => {
    if (state.parseError !== null || ![base.spec, loaded, spec].some((kept) => sameSpec(state.spec, kept))) {
      setSetAside((current) => [...current, { version: base.version, spec: state.spec, text: state.text, ...origin, before }])
    }
    change({ type: 'replace', spec })
    setOrigin(next)
  }
  const drop = (edits: Edits) => setSetAside((current) => current.filter((item) => item !== edits))
  const takeBack = (edits: Edits) => {
    drop(edits)
    show(edits.spec, { note: edits.note, source: edits.source }, 'other edits were taken back')
    change({ type: 'text', text: edits.text })
  }
  const newer = strategy !== null && strategy.version > base.version && !update.isPending ? strategy : null
  // The newer version is what stands here: most often it was saved here, and the answer was lost on its way. The server
  // stores a document in its own form, with every default in it.
  const arrived = newer !== null && state.parseError === null && [state.spec, validation.normalized].some((own) => own && specChanges(own, newer.spec).length === 0) ? newer.version : null
  const { isError: saveFailed, reset: forgetFailure } = update
  useEffect(() => {
    if (arrived === null) return
    setBase({ version: arrived, spec: state.spec })
    setOrigin(EDITED)
    if (saveFailed) toast.success(`Saved as version ${arrived}`)
    forgetFailure()
  }, [arrived, forgetFailure, saveFailed, state.spec, toast])
  const loadNewer = (latest: Strategy) => {
    const spec = latest.spec as StrategySpec
    show(spec, EDITED, `version ${latest.version} was loaded`)
    setBase({ version: latest.version, spec })
  }
  const loadVersion = (version: number, spec: StrategySpec) => {
    show(spec, { note: `Restored version ${version}`, source: 'user' }, `version ${version} was loaded`)
    setLoaded(spec)
    toast.info(`Version ${version} loaded`, 'Save to make it the current version.')
  }

  // The page of a backtest, an optimization or a bot leads here with the version it ran on.
  const asked = Number(searchParams.get('version'))
  const former = strategy !== null && Number.isInteger(asked) && asked > 0 && asked < strategy.version ? asked : null
  const versions = useVersions(strategy?.id ?? null, { enabled: former !== null, all: true })
  const formerSpec = versions.versions.find((version) => version.version === former)?.spec as StrategySpec | undefined
  const forgetFormer = () =>
    setSearchParams(
      (current) => {
        const params = new URLSearchParams(current)
        params.delete('version')
        return params
      },
      { replace: true },
    )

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
                onError: (error) => toast.error('Could not fork the strategy', error, MAYBE_CREATED),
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

  // Unsaved edits are kept, whatever happens to the strategy.
  if (gone && !unsaved) return <StrategyMissing />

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
        {gone ? (
          <Callout tone="warning" className="mb-4" title="This strategy was deleted">
            Your unsaved edits are still here. Saving them creates a new strategy.
          </Callout>
        ) : null}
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
        {former !== null ? (
          <Callout tone="info" className="mb-4" title={`The link leads to version ${former}`}>
            <p>This editor continues from version {base.version}.</p>
            {versions.error && !formerSpec ? <ErrorState compact error={versions.error} title={`Could not read version ${former}`} onRetry={() => void versions.refetch()} /> : null}
            <div className="mt-2 flex flex-wrap gap-2">
              <Button
                size="sm"
                variant="primary"
                disabled={!formerSpec}
                loading={versions.isFetching && !formerSpec}
                onClick={() => {
                  if (formerSpec) loadVersion(former, formerSpec)
                  forgetFormer()
                }}
              >
                Load version {former}
              </Button>
              <Button size="sm" onClick={forgetFormer}>
                Go on with version {base.version}
              </Button>
            </div>
          </Callout>
        ) : null}
        {setAside.map((edits, index) => (
          <Callout key={index} tone="info" className="mb-4" title="Your unsaved edits are set aside">
            <p>
              They were made {edits.version > 0 ? `on version ${edits.version}, ` : ''}before {edits.before}. Taking them back sets aside what you have edited since; nothing is saved until you save.
            </p>
            <div className="mt-2 flex flex-wrap gap-2">
              <Button size="sm" onClick={() => takeBack(edits)}>
                Take my edits back
              </Button>
              <Button size="sm" variant="ghost" onClick={() => drop(edits)}>
                Drop them
              </Button>
            </div>
          </Callout>
        ))}
        {saveError && !issuesOfError(saveError) ? <ErrorState compact className="mb-4" error={saveError} title="Could not save the strategy" unsure={isNew ? MAYBE_CREATED : undefined} /> : null}
        {saveIssues ? (
          <Callout tone="danger" className="mb-4" title="The strategy was not saved">
            The server found {saveIssues.length === 1 ? 'a problem' : `${saveIssues.length} problems`}. They are listed under Validation.
          </Callout>
        ) : null}
        <div className="grid items-start gap-4 page-xl:grid-cols-[minmax(0,1fr)_22rem]">
          <div className="min-w-0 page-xl:order-none">
            <Tabs<View>
              aria-label="Editor views"
              value={view}
              onValueChange={setView}
              keepMounted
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
                              show(draft.spec, { note: 'AI builder draft', source: 'ai' }, 'the AI draft was loaded')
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
          <aside className="order-first page-xl:sticky page-xl:top-4 page-xl:order-none" aria-label="Validation results">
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
          title={strategy ? 'Save a new version' : 'Save as a new strategy'}
          description={strategy ? `The current version is ${strategy.version}. Earlier versions stay available in the history.${newName ? ` The strategy is renamed to “${newName}”.` : ''}` : 'The strategy was deleted in the meantime.'}
          footer={
            <>
              <Button onClick={() => setNoteOpen(false)}>Cancel</Button>
              <Button variant="primary" loading={saving} onClick={save}>
                {strategy ? 'Save version' : 'Save strategy'}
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
            {counts.errors > 0 ? <Callout tone="warning">The validator reports {counts.errors === 1 ? 'an error; the server will refuse the version until it is fixed' : `${counts.errors} errors; the server will refuse the version until they are fixed`}.</Callout> : null}
            <Field label="What changed" labelAside="optional" hint="Shown in the version history.">
              <Input value={origin.note} maxLength={300} autoFocus onChange={(event) => setOrigin((current) => ({ ...current, note: event.target.value }))} />
            </Field>
          </form>
        </Dialog>
        {strategy ? (
          <>
            {settingsOpen ? <SettingsDialog strategy={strategy} onClose={() => setSettingsOpen(false)} /> : null}
            <VersionHistory
              strategyId={strategy.id}
              currentVersion={strategy.version}
              open={historyOpen}
              onOpenChange={setHistoryOpen}
              onLoad={loadVersion}
            />
          </>
        ) : null}
        <ReferenceDrawer open={referenceOpen} onOpenChange={setReferenceOpen} />
      </SuggestionsProvider>
    </IssuesProvider>
  )
}

export function StrategyEditorPage() {
  const address = useParams().strategyId ?? 'new'
  const isNew = address === 'new'
  const id = isNew ? null : Number(address)
  const valid = id === null || (Number.isInteger(id) && id > 0)
  const strategy = useStrategy(valid ? id : null, { watch: true })
  // Each strategy gets an editor of its own: the state of an editor belongs to one document. Only the first save of a new
  // strategy leads to another address with the same editor, which may hold more than what was saved.
  const [editor, setEditor] = useState({ address, created: '', key: 0 })
  if (editor.address !== address) setEditor(address === editor.created ? { ...editor, address } : { address, created: '', key: editor.key + 1 })
  // The editor opens on the current version: a copy remembered from an earlier visit is refreshed first.
  const [openId, setOpenId] = useState<number | null>(null)
  const ready = strategy.data !== undefined && (openId === id || address === editor.created || strategy.isFetchedAfterMount || !strategy.isFetching)
  useEffect(() => {
    if (ready) setOpenId(id)
  }, [ready, id])
  useProvidePageContext({ page: 'strategy', strategyId: id ?? undefined })

  if (!valid) return <ErrorState error={new Error('This address does not name a strategy.')} title="Strategy not found" />
  const onCreated = (created: number) => setEditor((current) => ({ ...current, created: String(created) }))
  if (isNew) return <StrategyEditor key={editor.key} strategy={null} initialSpec={STARTER_SPEC} onCreated={onCreated} />
  if (strategy.isPending || (strategy.data && !ready)) {
    return (
      <div role="status" aria-label="Loading strategy" className="flex flex-col gap-4">
        <Skeleton className="h-8 w-64" />
        <Skeleton className="h-10 w-full" />
        <Skeleton className="h-72 w-full" />
      </div>
    )
  }
  const gone = isGone(strategy.error)
  if (!strategy.data) return gone ? <StrategyMissing /> : <ErrorState error={strategy.error} title="Could not load the strategy" onRetry={() => void strategy.refetch()} />
  // What was left of a deleted strategy has just been saved as a new one: its address follows.
  const leaving = editor.created !== '' && editor.created !== address
  // An editor that is open stays open when a background refresh fails: it holds the unsaved edits.
  return (
    <StrategyEditor
      key={editor.key}
      strategy={gone ? null : strategy.data}
      gone={gone && !leaving}
      initialSpec={strategy.data.spec as StrategySpec}
      notice={gone ? null : <RefreshFailed queries={[strategy]} className="mb-4" />}
      onCreated={onCreated}
    />
  )
}
