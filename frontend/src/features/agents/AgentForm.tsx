/**
 * The agent form: instructions, universe, schedule, autonomy, risk limits, budgets and model. Choosing
 * the autonomy level "execute" needs an explicit confirmation, because the agent then places orders
 * without asking.
 */
import { useId, useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router'

import { useUnsavedGuard } from '@/app/unsaved'
import { ApiError } from '@/lib/api/errors'
import { counted, formatNumber } from '@/lib/format'
import { errorMessage } from '@/lib/api'
import { Button, Callout, Card, Checkbox, CloseIcon, ConfirmDialog, Field, Input, RadioGroup, Select, Switch, SymbolInput, Textarea, keepPlace } from '@/ui'

import { showMessage, useKeptFocus, useRefusedFocus } from '../auth/focus'
import { ProviderPicker } from '../providers/ProviderPicker'
import { useAccounts, useWorlds } from '../simulator/api'
import type { AgentInput } from './api'
import { addSymbols, MAX_INSTRUCTION_CHARS, MAX_UNIVERSE, ORDER_TYPES, RISK_HELP, SCHEDULE_KINDS, toAgentInput, validateAgentForm, type AgentFormErrors, type AgentFormState, type Autonomy, type RiskField, type ScheduleKind } from './form'
import { AUTONOMY } from './Status'

export interface AgentFormProps {
  initial: AgentFormState
  /** The account of an existing agent cannot change. When it has been deleted meanwhile, the same form creates a new one. */
  editing?: boolean
  submitLabel: string
  submitting?: boolean
  /** Saves the agent. The answer is the address of the page that comes after the form. */
  onSubmit: (input: AgentInput) => Promise<string>
  onCancel: () => void
}

const RISK_FIELDS: readonly RiskField[] = ['maxOrderPct', 'maxPositionPct', 'maxGrossLeverage', 'maxOrdersPerRun', 'maxOrdersPerDay', 'dailyLossLimitPct', 'maxDrawdownPct']

const SERVER_FIELDS: Record<string, keyof AgentFormErrors> = { name: 'name', account_id: 'accountId', instructions: 'instructions', 'config.universe.symbols': 'symbols', 'config.universe': 'symbols', 'config.schedule': 'minutes', 'config.schedule.minutes': 'minutes', 'config.schedule.time': 'time' }

export function AgentForm({ initial, editing = false, submitLabel, submitting = false, onSubmit, onCancel }: AgentFormProps) {
  const id = useId()
  const accounts = useAccounts(editing) // the account of an existing agent may be closed
  const worlds = useWorlds()
  const [state, setState] = useState<AgentFormState>(initial)
  const [errors, setErrors] = useState<AgentFormErrors>({})
  const form = useRefusedFocus(errors)
  const universe = useKeptFocus<HTMLDivElement>()
  /** `editing`: what the form was to do then. The failure to save an agent that turns out to be deleted is told above the form. */
  const [failure, setFailure] = useState<{ text: string; editing: boolean } | null>(null)
  const [symbolText, setSymbolText] = useState('')
  const [confirmExecute, setConfirmExecute] = useState(false)
  const navigate = useNavigate()
  const [untouched] = useState(() => JSON.stringify(initial))
  const saved = useUnsavedGuard(symbolText.trim() !== '' || JSON.stringify(state) !== untouched, 'What you changed in this form is not saved yet.')

  const set = (changes: Partial<AgentFormState>) => setState((current) => ({ ...current, ...changes }))
  const account = (accounts.data ?? []).find((item) => item.id === state.accountId)
  // One that has been closed or deleted meanwhile cannot be chosen any more.
  const accountId = editing || account || !accounts.data ? state.accountId : null
  const world = (worlds.data ?? []).find((item) => item.id === account?.world_id)
  const replay = account ? account.world_kind !== 'live' : false
  const worldName = (worldId: number) => (worlds.data ?? []).find((item) => item.id === worldId)?.name

  const addSymbol = (text: string) => {
    set({ symbols: addSymbols(state.symbols, text) })
    setSymbolText('')
  }

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setFailure(null)
    // A symbol that was typed and not added is one the user wants.
    const entered = { ...state, accountId, symbols: addSymbols(state.symbols, symbolText) }
    setState(entered)
    setSymbolText('')
    const found = validateAgentForm(entered, replay)
    setErrors(found)
    if (Object.keys(found).length > 0) {
      setFailure({ text: 'Some fields need your attention before the agent can be saved.', editing })
      return
    }
    try {
      const next = await onSubmit(toAgentInput(entered, replay))
      saved.current = true
      void navigate(next)
    } catch (error) {
      if (error instanceof ApiError && error.isValidation) {
        const mapped: AgentFormErrors = {}
        for (const [field, message] of Object.entries(error.fieldErrors)) {
          const key = SERVER_FIELDS[field.replace(/^body\./, '')]
          if (key) mapped[key] = message
        }
        if (error.code === 'unknown_symbol') mapped.symbols = error.message
        if (Object.keys(mapped).length > 0) setErrors(mapped)
      }
      const text = errorMessage(error, 'The agent could not be saved.', editing ? undefined : 'The agent may have been created. Look at the list of agents before you create it again.')
      setFailure({ text, editing })
    }
  }

  const scheduleInfo = SCHEDULE_KINDS.find((kind) => kind.value === state.scheduleKind)

  return (
    <form ref={form} onSubmit={(event) => void submit(event)} noValidate className="flex flex-col gap-4" aria-label="Agent">
      <Card title="Agent" description="An agent is a model that reviews one paper account on a schedule and acts on your written instructions.">
        <div className="flex flex-col gap-4">
          <div className="grid gap-4 md:grid-cols-2">
            <Field label="Name" error={errors.name} required>
              <Input name="name" value={state.name} maxLength={100} autoComplete="off" onChange={(event) => set({ name: event.target.value })} />
            </Field>
            <Field label="Paper account" error={errors.accountId} required hint={editing ? 'The account of an existing agent cannot change.' : 'One automation per account: an account that a bot or another agent trades cannot be used while that one is active.'}>
              <Select
                value={accountId === null ? '' : String(accountId)}
                onValueChange={(value) => set({ accountId: value === '' ? null : Number(value) })}
                disabled={editing || accounts.isPending}
                placeholder={accounts.isPending ? 'Loading accounts…' : 'Choose an account'}
                options={[
                  ...(editing && accounts.data && !account ? [{ value: String(state.accountId), label: `Account ${state.accountId}` }] : []),
                  ...(accounts.data ?? []).map((item) => ({ value: String(item.id), label: `${item.name}${worldName(item.world_id) ? ` (${worldName(item.world_id)})` : ''}` })),
                ]}
              />
            </Field>
          </div>
          {accounts.data && accounts.data.length === 0 ? <Callout tone="warning">You have no paper account yet. Create one under Simulator, then come back.</Callout> : null}
          <Field label="Instructions" error={errors.instructions} hint={`Your strategy or persona in plain words. The platform adds the risk limits and the rules of the simulation. ${formatNumber(state.instructions.length, { decimals: 0 })} of ${counted(MAX_INSTRUCTION_CHARS, 'character')}.`}>
            <Textarea name="instructions" rows={6} value={state.instructions} onChange={(event) => set({ instructions: event.target.value })} placeholder="For example: hold at most four positions; buy strength after a pullback to the 20-day average; cut losers at 5%; write a journal note about every decision." />
          </Field>
        </div>
      </Card>

      <Card title="Universe" description="What the agent may trade. Orders outside the universe are rejected by the server, whatever the model was told.">
        <div ref={universe} className="flex flex-col gap-4">
          <RadioGroup<'list' | 'any'>
            aria-label="Universe"
            value={state.universeMode}
            onValueChange={(universeMode) => set({ universeMode })}
            options={[
              { value: 'list', label: 'A list of symbols', description: `Up to ${MAX_UNIVERSE} symbols. The agent sees their prices in every run.` },
              { value: 'any', label: 'Any symbol of its world', description: 'The agent may trade whatever it finds. The list below is then only what it sees prices for at the start of a run.' },
            ]}
          />
          <Field label={state.universeMode === 'list' ? 'Symbols' : 'Symbols to watch (optional)'} error={errors.symbols} hint="Search and select, or type symbols separated by commas and press Enter.">
            <div
              className="flex flex-col gap-2 sm:flex-row"
              onKeyDown={(event) => {
                // Not when the field took a match of its list, or waits for the matches.
                if (event.key === 'Enter' && !event.defaultPrevented && symbolText.trim()) {
                  event.preventDefault()
                  addSymbol(symbolText)
                }
              }}
            >
              <SymbolInput value={symbolText} onValueChange={setSymbolText} onSelect={(hit) => addSymbol(hit.symbol)} worldId={account?.world_id ?? null} allowFreeText several placeholder="Add a symbol" className="sm:max-w-xs" />
              <Button onClick={() => addSymbol(symbolText)} disabled={!symbolText.trim()}>
                Add
              </Button>
            </div>
          </Field>
          {state.symbols.length > 0 ? (
            <ul aria-label="Universe symbols" className="flex flex-wrap gap-1.5">
              {state.symbols.map((symbol) => (
                <li key={symbol} className="inline-flex items-center gap-1 rounded-full border border-line bg-surface-2 py-0.5 pr-1 pl-2.5 text-sm">
                  <span className="font-medium">{symbol}</span>
                  <button ref={keepPlace} type="button" aria-label={`Remove ${symbol}`} onClick={() => set({ symbols: state.symbols.filter((item) => item !== symbol) })} className="rounded-full p-0.5 text-muted hover:bg-surface-3 hover:text-fg">
                    <CloseIcon size={12} />
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-muted">No symbols yet.</p>
          )}
        </div>
      </Card>

      <Card title="Schedule" description={account ? (replay ? `“${account.name}” is in the replay world ${world?.name ?? ''}: the agent runs as the simulated clock advances.` : `“${account.name}” is in the live world: the agent runs on the market calendar.`) : 'When the agent runs. Choose an account to see which kind of schedule applies.'}>
        <div className="flex flex-col gap-4">
          {replay ? (
            <>
              <Field label="Run after every N-th bar" error={errors.everyBars} className="max-w-xs" hint="The replay waits for the agent to finish before the next step.">
                <Input inputMode="numeric" value={state.everyBars} onChange={(event) => set({ everyBars: event.target.value })} />
              </Field>
              <Callout tone="warning" title="An agent in a replay is an agent backtest, with a caveat">
                A model may already know this historical period from its training data, so results over real history are optimistic. Synthetic worlds avoid that leak. One run through the period is also a single sample: the same agent can end quite differently the next time. “Repeat and compare” on the page of the saved agent repeats it on separate accounts and sets the results against simply holding the benchmark.
              </Callout>
            </>
          ) : (
            <>
              <div className="grid gap-4 md:grid-cols-2">
                <Field label="When to run" hint={scheduleInfo?.description}>
                  <Select<ScheduleKind> value={state.scheduleKind} onValueChange={(scheduleKind) => set({ scheduleKind })} options={SCHEDULE_KINDS.map((kind) => ({ value: kind.value, label: kind.label }))} />
                </Field>
                {state.scheduleKind === 'interval' ? (
                  <Field label="Interval (minutes)" error={errors.minutes} hint="At least 5 minutes.">
                    <Input inputMode="numeric" value={state.minutes} onChange={(event) => set({ minutes: event.target.value })} />
                  </Field>
                ) : null}
                {state.scheduleKind === 'market_open' || state.scheduleKind === 'market_close' ? (
                  <Field label={state.scheduleKind === 'market_open' ? 'Minutes after the open' : 'Minutes before the close'} error={errors.minutes}>
                    <Input inputMode="numeric" value={state.minutes} onChange={(event) => set({ minutes: event.target.value })} />
                  </Field>
                ) : null}
                {state.scheduleKind === 'daily' ? (
                  <Field label="Time (UTC)" error={errors.time} hint="24-hour clock, for example 14:30.">
                    <Input value={state.time} placeholder="HH:MM" maxLength={5} onChange={(event) => set({ time: event.target.value })} />
                  </Field>
                ) : null}
              </div>
              {state.scheduleKind === 'interval' ? <Switch label="Only during the regular session" checked={state.sessionOnly} onCheckedChange={(sessionOnly) => set({ sessionOnly })} /> : null}
            </>
          )}
          <p className="text-xs text-muted">A saved agent starts paused. Nothing runs until you start it or use “Run now”.</p>
        </div>
      </Card>

      <Card title="Autonomy" description="Whether the agent asks before it trades.">
        <div className="flex flex-col gap-3">
          <RadioGroup<Autonomy>
            aria-label="Autonomy"
            value={state.autonomy}
            onValueChange={(autonomy) => {
              if (autonomy === 'execute' && state.autonomy !== 'execute') setConfirmExecute(true)
              else set({ autonomy })
            }}
            options={[
              { value: 'propose', label: `${AUTONOMY.propose?.label}${replay ? '' : ' (recommended)'}`, description: AUTONOMY.propose?.description },
              { value: 'execute', label: AUTONOMY.execute?.label, description: AUTONOMY.execute?.description },
            ]}
          />
          {state.autonomy === 'execute' ? (
            <Callout tone="warning" title="This agent places orders without asking">
              Every order still passes the simulator’s rules and the risk limits below, and uses simulated money only.
            </Callout>
          ) : replay ? (
            <Callout tone="info" title="A proposal does not outlive its bar">
              It expires as soon as the clock of the replay world moves. To approve one, step the world by hand and look at the proposals before the next step. While the world plays by itself, only an agent that executes can trade.
            </Callout>
          ) : null}
        </div>
      </Card>

      <Card title="Risk limits" description="Hard limits enforced by the server before every order of this agent. The model cannot change them; a blocked order is reported back to it so it can adapt.">
        <div className="flex flex-col gap-4">
          <div className="grid gap-4 md:grid-cols-2 page-xl:grid-cols-3">
            {RISK_FIELDS.map((field) => {
              const help = RISK_HELP[field]
              return (
                <Field key={field} label={`${help.label} (${help.unit})`} error={errors[field]} hint={`${help.why} Default: ${help.fallback}${help.unit.startsWith('%') ? '' : ' '}${help.unit}.`}>
                  <Input inputMode="decimal" value={state[field]} onChange={(event) => set({ [field]: event.target.value })} />
                </Field>
              )
            })}
          </div>
          <fieldset tabIndex={-1} aria-invalid={errors.allowedOrderTypes ? true : undefined} aria-describedby={`${id}-order-types`} className="flex flex-col gap-2">
            <legend className="mb-1 text-xs font-medium text-fg">Allowed order types</legend>
            <div className="flex flex-wrap gap-x-5 gap-y-2">
              {ORDER_TYPES.map((type) => (
                <Checkbox key={type.value} label={type.label} checked={state.allowedOrderTypes.includes(type.value)} onCheckedChange={(checked) => set({ allowedOrderTypes: checked ? [...state.allowedOrderTypes, type.value] : state.allowedOrderTypes.filter((item) => item !== type.value) })} />
              ))}
            </div>
            <p id={`${id}-order-types`} className={errors.allowedOrderTypes ? 'text-xs text-danger' : 'text-xs text-muted'}>
              {errors.allowedOrderTypes ?? 'Default: all order types.'}
            </p>
          </fieldset>
          <Switch label="Allow short selling" description="Off by default: a sell may not exceed the position the account holds. The account’s own shorting and margin rules apply as well." checked={state.allowShort} onCheckedChange={(allowShort) => set({ allowShort })} />
        </div>
      </Card>

      <Card title="Model and budgets">
        <div className="flex flex-col gap-4">
          <ProviderPicker value={{ providerId: state.providerId, model: state.model }} onChange={(choice) => set({ providerId: choice.providerId, model: choice.model })} />
          <div className="grid gap-4 md:grid-cols-3">
            <Field label="Steps per run" error={errors.maxSteps} hint="Model requests that may call tools. Default: 12.">
              <Input inputMode="numeric" value={state.maxSteps} onChange={(event) => set({ maxSteps: event.target.value })} />
            </Field>
            <Field label="Tokens per run" error={errors.maxTokensPerRun} hint="The run stops and summarizes when this is used up. Default: 200000.">
              <Input inputMode="numeric" value={state.maxTokensPerRun} onChange={(event) => set({ maxTokensPerRun: event.target.value })} />
            </Field>
            <Field label="Seconds per run" error={errors.maxSeconds} hint="Default: 180.">
              <Input inputMode="numeric" value={state.maxSeconds} onChange={(event) => set({ maxSeconds: event.target.value })} />
            </Field>
          </div>
        </div>
      </Card>

      {failure?.editing === editing ? (
        <div ref={showMessage}>
          <Callout tone="danger">{failure.text}</Callout>
        </div>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="primary" loading={submitting}>
          {submitLabel}
        </Button>
        <Button onClick={onCancel}>Cancel</Button>
      </div>

      <ConfirmDialog
        open={confirmExecute}
        onOpenChange={setConfirmExecute}
        title="Let this agent place orders by itself?"
        description="With “execute”, the agent submits simulated orders on its schedule without waiting for your approval. The risk limits and the simulator’s rules still apply. You can switch back to “propose” at any time."
        confirmLabel="Yes, allow it to execute"
        cancelLabel="Keep “propose”"
        tone="danger"
        onConfirm={() => {
          set({ autonomy: 'execute' })
          setConfirmExecute(false)
        }}
      />
    </form>
  )
}
