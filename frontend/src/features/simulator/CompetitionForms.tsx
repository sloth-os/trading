/** Creating a competition, and changing what may still change afterwards. */
import { useState } from 'react'

import { instantFromLocal, localFromInstant, resolveTimeZone } from '@/lib/format'
import { usePreferences } from '@/lib/hooks'
import { announce, useWhenGone } from '@/lib/mutations'
import { Callout, Checkbox, DateInput, DateTimeInput, Field, Input, NumberInput, SegmentedControl, Select, Switch, Textarea, useToast } from '@/ui'

import { percentToFraction } from '../trade/ticket'
import type { Competition, CompetitionCreate, CompetitionUpdate } from '../trade/types'
import { useCompetitionMutations } from './competitionApi'
import { fairness } from './competitionText'
import { Failure, FormDialog, noticeFailure, RulesFields, StartingCashField, startingCashError } from './forms'
import { DEFAULT_RULES, rulesErrors, rulesToSettings, type RulesState } from './rules'

type RankBy = NonNullable<CompetitionCreate['rank_by']>

/** Every generated market has the same prices up to the day before. */
const FIRST_GENERATED_DAY = '2020-01-03'
const HOUR = 3_600_000

/** `aapl, MSFT msft` → `['AAPL', 'MSFT']`. */
export function parseSymbols(text: string): string[] {
  return [...new Set(text.toUpperCase().split(/[\s,;]+/).filter(Boolean))]
}

/** The start and end of a live competition, on the clocks of the user's zone. */
function LiveWindow({ start, end, zone, onStart, onEnd }: { start: string; end: string; zone: string; onStart: (value: string) => void; onEnd: (value: string) => void }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <Field label="Start" required hint={`In your time zone (${zone}).`}>
        <DateTimeInput value={start} onValueChange={onStart} />
      </Field>
      <Field label="End" required hint="Working orders are canceled then and the result is final.">
        <DateTimeInput value={end} onValueChange={onEnd} min={start || undefined} />
      </Field>
    </div>
  )
}

export function CreateCompetitionDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (competition: Competition, joinCode: string | null) => void }) {
  const { create } = useCompetitionMutations()
  const zone = resolveTimeZone(usePreferences().timeZone)
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [market, setMarket] = useState<CompetitionCreate['market']>('generated')
  const [visibility, setVisibility] = useState<CompetitionCreate['visibility']>('private')
  const [startAt, setStartAt] = useState(() => localFromInstant(Date.now() + HOUR, zone))
  const [endAt, setEndAt] = useState(() => localFromInstant(Date.now() + HOUR + 7 * 24 * HOUR, zone))
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [calendar, setCalendar] = useState<CompetitionCreate['calendar']>('XNYS')
  const [kind, setKind] = useState<CompetitionCreate['account_kind']>('cash')
  const [startingCash, setStartingCash] = useState('')
  const [symbols, setSymbols] = useState('')
  const [allowBots, setAllowBots] = useState(true)
  const [allowAgents, setAllowAgents] = useState(true)
  const [lateJoin, setLateJoin] = useState(false)
  const [maxPosition, setMaxPosition] = useState('')
  const [minPrice, setMinPrice] = useState('')
  const [minTrades, setMinTrades] = useState('')
  const [rankBy, setRankBy] = useState<RankBy>('return')
  const [showRules, setShowRules] = useState(false)
  const [rules, setRules] = useState<RulesState>(DEFAULT_RULES)
  const toast = useToast()
  const whenGone = useWhenGone()

  const live = market === 'live'
  const today = new Date().toISOString().slice(0, 10)
  const maxPositionError = maxPosition.trim() !== '' && !(Number(maxPosition) >= 5 && Number(maxPosition) <= 100) ? 'Between 5 and 100 percent.' : undefined
  const minTradesError = minTrades.trim() !== '' && Number(minTrades) > 100 ? 'At most 100.' : undefined
  const minPriceError = minPrice.trim() !== '' && !(Number(minPrice) > 0 && Number(minPrice) <= 10_000) ? 'Above 0 and at most 10,000.' : undefined
  const errors = showRules ? rulesErrors(rules, kind ?? 'cash') : {}
  const allowed = !maxPositionError && !minTradesError && !minPriceError && !startingCashError(startingCash) && Object.keys(errors).length === 0
  const complete = allowed && name.trim() !== '' && (live ? startAt !== '' && endAt !== '' : start !== '' && end !== '')

  const unsure = `The competition may have been created. Look at the list of competitions before you try again.${visibility === 'private' ? ' On its page you can make a new join code.' : ''}`

  const submit = () => {
    const listed = parseSymbols(symbols)
    const body: CompetitionCreate = {
      name: name.trim(),
      description: description.trim(),
      market,
      visibility,
      calendar,
      account_kind: kind,
      starting_cash: startingCash.trim() || null,
      settings: showRules ? rulesToSettings(rules, kind) : null,
      symbols: listed.length > 0 ? listed : null,
      allow_bots: allowBots,
      allow_agents: allowAgents,
      late_join: lateJoin,
      max_position_pct: maxPosition.trim() ? percentToFraction(maxPosition) : null,
      min_price: minPrice.trim() || null,
      min_trades: Number(minTrades || 0),
      rank_by: lateJoin ? rankBy : 'return',
      ...(live ? { start_at: instantFromLocal(startAt, zone), end_at: instantFromLocal(endAt, zone) } : { start, end }),
    }
    announce(create.mutateAsync(body, { onSuccess: ({ join_code, ...competition }) => onCreated(competition, join_code) }), {
      onSuccess: (competition) => {
        toast.success('Competition created', competition.name)
        if (competition.join_code) whenGone(() => toast.toast({ tone: 'warning', title: 'You had closed the form', description: `So its join code was not shown. Make a new one on the page of “${competition.name}”.` }))(competition)
      },
      onError: whenGone(noticeFailure(toast, 'Could not create the competition', unsure)),
    })
  }

  return (
    <FormDialog title="New competition" description="Everybody starts with the same simulated cash in the same market. The rules are fixed once it is created." formId="create-competition" submitLabel="Create competition" pending={create.isPending} disabled={!complete} onClose={onClose} onSubmit={submit} size="lg">
      <Field label="Name" required>
        <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={100} autoFocus placeholder="Spring cup" />
      </Field>
      <Field label="Description" labelAside="optional">
        <Textarea value={description} onChange={(event) => setDescription(event.target.value)} maxLength={2000} rows={2} />
      </Field>
      <Field label="Market" hint={fairness(market)}>
        <SegmentedControl
          value={market}
          onValueChange={setMarket}
          options={[
            { value: 'generated', label: 'Generated' },
            { value: 'history', label: 'Real history' },
            { value: 'live', label: 'Live' },
          ]}
        />
      </Field>
      {live ? (
        <LiveWindow start={startAt} end={endAt} zone={zone} onStart={setStartAt} onEnd={setEndAt} />
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-3">
            <Field label="First day" required>
              <DateInput value={start} onValueChange={setStart} min={market === 'generated' ? FIRST_GENERATED_DAY : undefined} max={today} />
            </Field>
            <Field label="Last day" required>
              <DateInput value={end} onValueChange={setEnd} min={start || undefined} max={today} />
            </Field>
            <Field label="Calendar">
              <Select
                value={calendar ?? 'XNYS'}
                onValueChange={setCalendar}
                options={[
                  { value: 'XNYS', label: 'NYSE sessions' },
                  { value: '24x7', label: 'Every day (crypto)' },
                ]}
              />
            </Field>
          </div>
          <p className="text-xs text-muted">The competition gets a world of its own. It starts with your first step of its clock; only you can step, play, pause or run it.</p>
        </>
      )}
      <Field label="Who can join" hint={visibility === 'private' ? 'Only people with the join code, which you get when it is created.' : 'Every user of this server sees it and can join.'}>
        <SegmentedControl
          value={visibility ?? 'private'}
          onValueChange={setVisibility}
          options={[
            { value: 'private', label: 'With a join code' },
            { value: 'public', label: 'Everybody' },
          ]}
        />
      </Field>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Account type">
          <SegmentedControl
            value={kind ?? 'cash'}
            onValueChange={setKind}
            options={[
              { value: 'cash', label: 'Cash' },
              { value: 'margin', label: 'Margin' },
            ]}
          />
        </Field>
        <StartingCashField value={startingCash} onValueChange={setStartingCash} />
      </div>
      <Field label="Allowed symbols" labelAside="optional" hint="Up to 50, separated by commas or spaces. Leave empty to allow every instrument of the market.">
        <Input value={symbols} onChange={(event) => setSymbols(event.target.value)} autoComplete="off" spellCheck={false} placeholder={market === 'generated' ? 'SYN-ALFA, SYN-BYTE' : 'AAPL, MSFT, SPY'} />
      </Field>
      <Checkbox checked={allowBots} onCheckedChange={setAllowBots} label="Strategy bots may trade" description="Also orders sent with an API token." />
      <Checkbox checked={allowAgents} onCheckedChange={setAllowAgents} label="AI agents may trade" />
      <Checkbox checked={lateJoin} onCheckedChange={setLateJoin} label="Joining is possible after the start" />
      {lateJoin ? (
        <Field label="Ranked by" hint="The benchmark is the market fund of the competition. Its part since the day a member joined is taken from the member's return, so that those who join later are measured over their own time.">
          <SegmentedControl
            value={rankBy}
            onValueChange={setRankBy}
            options={[
              { value: 'return', label: 'Return' },
              { value: 'excess_return', label: 'Difference to the benchmark' },
            ]}
          />
        </Field>
      ) : null}
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Largest position" labelAside="optional" error={maxPositionError} hint="Share of the equity in one instrument when an order is placed, 5 to 100%.">
          <NumberInput value={maxPosition} onValueChange={setMaxPosition} maxDecimals={2} min="5" max="100" numeric suffix="%" placeholder="No limit" />
        </Field>
        <Field label="Lowest share price" labelAside="optional" error={minPriceError} hint="Cheaper shares cannot be bought or sold short.">
          <NumberInput value={minPrice} onValueChange={setMinPrice} maxDecimals={2} min="0" numeric placeholder="No limit" />
        </Field>
        <Field label="Trades needed for a rank" labelAside="optional" error={minTradesError} hint="Filled orders, up to 100.">
          <NumberInput value={minTrades} onValueChange={setMinTrades} maxDecimals={0} min="0" max="100" numeric placeholder="None" />
        </Field>
      </div>
      <Switch checked={showRules} onCheckedChange={setShowRules} label="Customize trading rules" description="Commission, slippage, margin and shorting. The defaults are used otherwise." />
      {showRules ? <RulesFields rules={rules} errors={errors} kind={kind ?? 'cash'} currency="USD" guardAlwaysOn={live} onChange={(patch) => setRules((current) => ({ ...current, ...patch }))} /> : null}
      {live ? <Callout tone="info">The liquidity guard is always on in live competitions: no position above 10% of the average daily volume, and no purchase or short sale below a price of 1.00.</Callout> : null}
      <Failure error={create.error} title="The competition was not created" unsure={unsure} />
    </FormDialog>
  )
}

export function EditCompetitionDialog({ competition, onClose }: { competition: Competition; onClose: () => void }) {
  const { update } = useCompetitionMutations()
  const zone = resolveTimeZone(usePreferences().timeZone)
  const [name, setName] = useState(competition.name)
  const [description, setDescription] = useState(competition.description)
  const windowOpen = competition.market === 'live' && competition.state === 'scheduled'
  const before = { start: localFromInstant(competition.start_at, zone), end: localFromInstant(competition.end_at, zone) }
  const [startAt, setStartAt] = useState(before.start)
  const [endAt, setEndAt] = useState(before.end)
  const toast = useToast()
  const whenGone = useWhenGone()

  const submit = () => {
    const body: CompetitionUpdate = { name: name.trim(), description: description.trim() }
    if (windowOpen && startAt !== before.start) body.start_at = instantFromLocal(startAt, zone)
    if (windowOpen && endAt !== before.end) body.end_at = instantFromLocal(endAt, zone)
    announce(update.mutateAsync({ competitionId: competition.id, body }, { onSuccess: onClose }), {
      onSuccess: () => toast.success('Competition saved'),
      onError: whenGone((error) => toast.error('Could not save the competition', error)),
    })
  }

  return (
    <FormDialog title={`Edit ${competition.name}`} description={windowOpen ? 'The window can move until the competition starts. The rules are fixed.' : 'The rules and the window are fixed.'} formId="edit-competition" submitLabel="Save" pending={update.isPending} disabled={!name.trim() || (windowOpen && (!startAt || !endAt))} onClose={onClose} onSubmit={submit} modalOnly>
      <Field label="Name" required>
        <Input value={name} onChange={(event) => setName(event.target.value)} maxLength={100} autoFocus />
      </Field>
      <Field label="Description" labelAside="optional">
        <Textarea value={description} onChange={(event) => setDescription(event.target.value)} maxLength={2000} rows={3} />
      </Field>
      {windowOpen ? <LiveWindow start={startAt} end={endAt} zone={zone} onStart={setStartAt} onEnd={setEndAt} /> : null}
      <Failure error={update.error} title="The competition was not saved" />
    </FormDialog>
  )
}
