/**
 * The order ticket: every order type, quantity or amount, time in force and bracket exits. A valid ticket is
 * previewed by the server (cost, fees, buying-power effect) before it can be submitted; a rejected order
 * shows the simulator's reason from the error envelope.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useId, useImperativeHandle, useMemo, useRef, useState, type FormEvent, type Ref } from 'react'

import { errorMessage, isApiError, isUnanswered, type ApiError } from '@/lib/api'
import { dec, formatMoney, formatPrice, formatQty, tryDecimal } from '@/lib/format'
import { useDebounce } from '@/lib/hooks'
import { announce, useWhenGone } from '@/lib/mutations'
import { Button, Callout, Card, Change, Checkbox, Field, Input, KeyValueList, NumberInput, SegmentedControl, Select, SkeletonText, Spinner, Switch, SymbolInput, keepPlace, useToast, type KeyValueItem } from '@/ui'

import { useQuote } from '../markets/api'
import { useCompetition } from '../simulator/competitionApi'
import { positionRule } from '../simulator/competitionText'
import { previewOrder, tradeKeys, useSubmitOrder } from './api'
import { RemarkNote, useRemark } from './remarks'
import {
  allowsImmediate,
  allowsNotional,
  buildOrderRequest,
  EMPTY_TICKET,
  needsLimit,
  needsStop,
  normalizeTicket,
  REJECT_HINTS,
  validateTicket,
  type StopLossMode,
  type TakeProfitMode,
  type TicketErrors,
  type TicketField,
  type TicketState,
} from './ticket'
import { humanizeCode, LIVE_WORLD_ID, ORDER_TYPE_LABELS, TIF_LABELS, type OrderPreview, type OrderType, type Position, type TimeInForce } from './types'

const MAYBE_PLACED = 'The order may have been placed: check the order list. Submitting the same ticket again does not place it twice.'

export interface OrderTicketHandle {
  /** Put this symbol into the ticket and bring the ticket into view, ready for the size of the order. */
  trade: (symbol: string) => void
}

export interface OrderTicketProps {
  /** Null while the accounts are on their way. */
  accountId: number | null
  worldId: number | null
  currency?: string
  /** The competition the account belongs to: its rules for orders are named in the ticket. */
  competitionId?: number | null
  /** The symbol to trade; the ticket follows it when it changes. */
  symbol?: string
  onSymbolChange?: (symbol: string) => void
  /** Open positions of the account, to show what is held in the symbol. */
  positions?: readonly Position[]
  /** The account stands still: it takes no orders at present. */
  still?: boolean
  className?: string
  ref?: Ref<OrderTicketHandle>
}

/** How long the text in the symbol field stands still before the server is asked about it. The first letters of a symbol are not one. */
const SYMBOL_PAUSE_MS = 1000

const EXECUTES: Record<OrderPreview['executes'], string> = {
  next_quote: 'On the next quote',
  next_session_open: 'At the next session open',
  next_bar: 'On the next bar (the next step of this world)',
}

const TYPE_OPTIONS = (Object.keys(ORDER_TYPE_LABELS) as OrderType[]).map((value) => ({ value, label: ORDER_TYPE_LABELS[value] }))

/** The reason an order was refused, from the preview or from the error envelope. */
function Rejection({ code, message, details, currency, silent }: { code: string; message?: string; details: Record<string, unknown>; currency: string; silent?: boolean }) {
  const required = typeof details.required === 'string' ? details.required : null
  const available = typeof details.available === 'string' ? details.available : null
  const most = code === 'competition_position_too_large' ? details.max_qty : code === 'insufficient_position' ? details.available : null
  const largest = typeof most === 'string' ? tryDecimal(most) : null
  return (
    <Callout tone="danger" silent={silent} title={`Order rejected: ${humanizeCode(code).toLowerCase()}`}>
      <p>{message ?? REJECT_HINTS[code] ?? 'The simulator refused this order.'}</p>
      {required && available ? (
        <p className="tnum mt-1">
          Needed {formatMoney(required, { currency })}, available {formatMoney(available, { currency })}.
        </p>
      ) : null}
      {largest !== null ? <p className="tnum mt-1">{dec.sign(largest) > 0 ? `The largest quantity you can order now is ${formatQty(largest)}.` : 'Nothing more can be ordered in this direction now.'}</p> : null}
      <p className="mt-1 text-xs text-muted">
        Code: <code>{code}</code>
      </p>
    </Callout>
  )
}

function PreviewPanel({ preview, currency }: { preview: OrderPreview; currency: string }) {
  const limit = preview.position_limit
  const items: KeyValueItem[] = [
    { label: 'Estimated price', value: <span className="tnum">{formatPrice(preview.est_price, { currency })}</span> },
    { label: 'Estimated quantity', value: <span className="tnum">{formatQty(preview.est_qty)}</span> },
    { label: 'Estimated value', value: <span className="tnum">{formatMoney(preview.est_notional, { currency })}</span> },
    { label: 'Estimated commission', value: <span className="tnum">{formatMoney(preview.est_commission, { currency })}</span> },
    { label: 'Cash effect', value: <Change value={preview.est_cash_effect} kind="money" currency={currency} noArrow className="!text-fg" /> },
    {
      label: 'Buying power',
      value: (
        <span className="tnum">
          {formatMoney(preview.buying_power_before, { currency })} <span aria-hidden="true">→</span>
          <span className="sr-only"> becomes </span> {formatMoney(preview.buying_power_after, { currency })}
        </span>
      ),
    },
    { label: 'Executes', value: EXECUTES[preview.executes] ?? preview.executes },
    ...(limit
      ? [
          { label: 'Largest position allowed', value: <span className="tnum">{formatMoney(limit.max_value, { currency })}</span> },
          { label: 'Largest quantity allowed', value: <span className="tnum">{formatQty(limit.max_qty)}</span> },
        ]
      : []),
  ]
  return (
    <section aria-label="Order preview" className="flex flex-col gap-2 rounded-md border border-line bg-surface-2 p-3">
      <h3 className="text-xs font-semibold text-muted">Preview</h3>
      <KeyValueList items={items} />
      {preview.warnings.map((warning) => (
        <Callout key={warning} tone="warning">
          {warning}
        </Callout>
      ))}
      {!preview.accepted ? <Rejection code={preview.reject_reason || 'rejected'} details={preview.reject_details} currency={currency} silent /> : null}
    </section>
  )
}

/**
 * A text for screen readers that is spoken when it first appears for `subject`. The figures on the screen follow the
 * prices; nobody could listen to each of them.
 */
function SpokenOnce({ subject, text }: { subject: string; text: string | null }) {
  const [spoken, setSpoken] = useState<{ subject: string; text: string } | null>(null)
  if (text !== null && spoken?.subject !== subject) setSpoken({ subject, text })
  return (
    <p className="sr-only" aria-live="polite">
      {text !== null && spoken?.subject === subject ? spoken.text : ''}
    </p>
  )
}

function estimateText(preview: OrderPreview, hasRemark: boolean, currency: string): string {
  const estimate = preview.accepted
    ? `Estimate: price ${formatPrice(preview.est_price, { currency })}, value ${formatMoney(preview.est_notional, { currency })}, commission ${formatMoney(preview.est_commission, { currency })}.`
    : `The order would be rejected: ${humanizeCode(preview.reject_reason || 'rejected').toLowerCase()}. The preview says why.`
  return hasRemark ? `${estimate} There is a remark on this order.` : estimate
}

/** What the rules of the competition say about every order, before there is one to preview. */
function CompetitionRules({ competitionId, currency }: { competitionId: number; currency: string }) {
  const rules = useCompetition(competitionId).data?.rules
  if (!rules || (rules.max_position_pct === null && rules.min_price === null)) return null
  return (
    <p className="text-xs text-muted">
      Rules of the competition:{' '}
      {[
        rules.max_position_pct === null ? null : positionRule(rules.max_position_pct).toLowerCase(),
        rules.min_price === null ? null : `no purchase or short sale below ${formatPrice(rules.min_price, { currency })}`,
      ]
        .filter(Boolean)
        .join('; ')}
      .
    </p>
  )
}

export function OrderTicket({ accountId, worldId, currency = 'USD', competitionId = null, symbol, onSymbolChange, positions, still = false, className, ref }: OrderTicketProps) {
  const [state, setState] = useState<TicketState>({ ...EMPTY_TICKET, symbol: symbol ?? '' })
  const [touched, setTouched] = useState<Partial<Record<TicketField, boolean>>>({})
  const [showAll, setShowAll] = useState(false)
  const [refused, setRefused] = useState<{ accountId: number | null; error: ApiError } | null>(null)
  const rejection = refused?.accountId === accountId ? refused.error : null
  const formId = useId()
  const toast = useToast()
  const whenGone = useWhenGone()
  const submit = useSubmitOrder()
  // The ticket stays while the account changes: the answer to an order may arrive when it shows another account.
  const shownAccount = useRef(accountId)
  useEffect(() => {
    shownAccount.current = accountId
  }, [accountId])

  // Follow the page's symbol (a click on a position, the address bar).
  const [followed, setFollowed] = useState(symbol ?? '')
  if ((symbol ?? '') !== followed) {
    setFollowed(symbol ?? '')
    setState((current) => ({ ...current, symbol: symbol ?? '' }))
  }

  const update = (patch: Partial<TicketState>) => {
    setState((current) => normalizeTicket({ ...current, ...patch }))
    setRefused(null)
  }
  const touch = (field: TicketField) => setTouched((current) => (current[field] ? current : { ...current, [field]: true }))

  const symbolField = useRef<HTMLDivElement>(null)
  const sizeField = useRef<HTMLInputElement>(null)
  useImperativeHandle(ref, () => ({
    trade: (next) => {
      update({ symbol: next })
      symbolField.current?.scrollIntoView({ block: 'nearest' })
      sizeField.current?.focus()
    },
  }))

  const errors: TicketErrors = useMemo(() => validateTicket(state), [state])
  const valid = Object.keys(errors).length === 0
  const shown = (field: TicketField) => (showAll || touched[field] ? errors[field] : undefined)

  const tradedSymbol = state.symbol.trim().toUpperCase()
  // The symbol of the page was chosen. One that is being typed counts when the text stands still.
  const settled = useDebounce(tradedSymbol, SYMBOL_PAUSE_MS) === tradedSymbol || tradedSymbol === symbol
  const { quote, isPending: quotePending } = useQuote(settled && tradedSymbol ? tradedSymbol : null, worldId)
  const held = positions?.find((position) => position.symbol === tradedSymbol) ?? null

  // The preview follows the ticket with a short delay; submitting needs a preview of exactly this ticket.
  const request = useMemo(() => (valid && settled ? buildOrderRequest(state) : null), [valid, settled, state])
  const requestKey = request ? JSON.stringify(request) : ''
  const debouncedKey = useDebounce(requestKey, 350)
  const preview = useQuery({
    queryKey: tradeKeys.preview(accountId ?? 0, debouncedKey),
    queryFn: ({ signal }) => previewOrder(accountId as number, JSON.parse(debouncedKey) as ReturnType<typeof buildOrderRequest>, signal),
    enabled: accountId !== null && debouncedKey !== '',
    retry: false,
    staleTime: 5_000,
    gcTime: 30_000,
    // Without a new price the time goes on all the same: the market closes, the last trade gets older.
    refetchInterval: worldId === LIVE_WORLD_ID ? 60_000 : false,
  })
  // A new live price renews the estimate. The one at hand is good enough to submit meanwhile: the simulator checks the
  // order again when it is submitted and when it is filled.
  const queryClient = useQueryClient()
  const pricedAt = worldId === LIVE_WORLD_ID ? quote?.ts : undefined
  useEffect(() => {
    // In a tab in the background it is asked for when somebody looks again.
    if (accountId !== null && pricedAt) void queryClient.invalidateQueries({ queryKey: tradeKeys.preview(accountId), refetchType: document.hidden ? 'none' : 'active' })
  }, [queryClient, accountId, pricedAt])
  const previewCurrent = requestKey !== '' && requestKey === debouncedKey
  // The query forgets why it failed as soon as it asks again; the ticket goes on saying it until there is an answer.
  const ticketKey = `${accountId} ${debouncedKey}`
  // From the submission until its outcome is known the estimate it was made with stands. A new one would count the order
  // in, if it was placed, and refuse the ticket whose repetition is to find out.
  const [submitted, setSubmitted] = useState<{ accountId: number; requestKey: string; estimate: OrderPreview } | null>(null)
  const inTheOpen =
    submitted?.accountId === accountId && submitted.requestKey === requestKey && (submit.isPending || (rejection !== null && isUnanswered(rejection))) ? submitted : null
  const [failed, setFailed] = useState<{ ticketKey: string; error: Error } | null>(null)
  if (preview.error && failed?.error !== preview.error) setFailed({ ticketKey, error: preview.error })
  const failure = preview.error ?? (preview.isPending && failed?.ticketKey === ticketKey ? failed.error : null)
  const previewData = inTheOpen?.estimate ?? (previewCurrent ? preview.data : undefined)
  const previewError = previewCurrent && !inTheOpen ? failure : null
  const previewing = valid && !inTheOpen && (!previewCurrent || (preview.isPending && failure === null))
  const remark = useRemark(accountId, previewData?.remarks)
  const canSubmit = accountId !== null && valid && previewData?.accepted === true && !previewing

  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    setShowAll(true)
    if (!canSubmit || !request || accountId === null) return
    setRefused(null)
    setSubmitted({ accountId, requestKey, estimate: previewData })
    const left = () => shownAccount.current !== accountId
    const clear = () => {
      setState((current) => ({ ...current, qty: '', notional: '', note: '' }))
      setTouched({})
      setShowAll(false)
      remark.nextOrder()
    }
    announce(submit.mutateAsync({ accountId, request }, { onSuccess: () => left() || clear(), onError: (error) => isApiError(error) && !left() && setRefused({ accountId, error }) }), {
      onSuccess: ({ order, repeated }) => {
        const what = `${order.side === 'buy' ? 'Buy' : 'Sell'} ${order.symbol}, ${ORDER_TYPE_LABELS[order.type].toLowerCase()} order #${order.id}.`
        if (repeated) toast.toast({ title: 'This order had already been placed', description: `${what} The earlier submission had arrived; nothing was placed twice.`, tone: 'info' })
        else toast.success('Order submitted', what)
      },
      onError: (error) => {
        const notice = () =>
          isApiError(error) && isUnanswered(error)
            ? toast.toast({ tone: 'danger', title: 'No answer from the simulator', description: MAYBE_PLACED })
            : toast.error(isApiError(error) ? 'Order rejected' : 'Could not submit the order', error)
        if (!isApiError(error) || left()) notice()
        else whenGone(notice)(error)
      },
    })
  }

  const tifOptions = (Object.keys(TIF_LABELS) as TimeInForce[]).map((value) => ({ value, label: TIF_LABELS[value], disabled: (value === 'ioc' || value === 'fok') && !allowsImmediate(state.type) }))
  const sideLabel = state.side === 'buy' ? 'Buy' : 'Sell'

  return (
    <Card title="Order ticket" description="Simulated money. No real order is sent to any market." className={className}>
      {accountId === null ? (
        <SkeletonText lines={8} />
      ) : still ? (
        <Callout tone="info" title="No orders at present">
          The account takes orders again when the prices of the server are of its kind.
        </Callout>
      ) : (
        <form id={formId} onSubmit={onSubmit} noValidate className="flex flex-col gap-3" aria-label="Order ticket">
          {/* The margin keeps the title of the card in view as well. */}
          <div ref={symbolField} className="scroll-mt-20">
            <Field label="Symbol" required error={shown('symbol')}>
              <SymbolInput
                value={state.symbol}
                onValueChange={(value) => update({ symbol: value.toUpperCase() })}
                onSelect={(hit) => {
                  update({ symbol: hit.symbol })
                  touch('symbol')
                  onSymbolChange?.(hit.symbol)
                }}
                worldId={worldId}
                placeholder="Search a symbol"
              />
            </Field>
          </div>
          {tradedSymbol ? (
            <p className="-mt-1 flex flex-wrap items-baseline gap-x-2 text-xs text-muted">
              {quote ? (
                <>
                  <span>
                    Last <span className="tnum font-medium text-fg">{formatPrice(quote.price, { currency })}</span>
                  </span>
                  <Change value={quote.change_pct} kind="percent" />
                </>
              ) : quotePending ? (
                <span>Loading the price…</span>
              ) : null}
              {held ? (
                <span>
                  Position: <span className="tnum font-medium text-fg">{formatQty(held.qty)}</span>
                </span>
              ) : null}
            </p>
          ) : null}
          <SpokenOnce subject={`${worldId} ${tradedSymbol}`} text={quote ? `${tradedSymbol}: last price ${formatPrice(quote.price, { currency })}` : null} />

          {competitionId !== null ? <CompetitionRules competitionId={competitionId} currency={currency} /> : null}

          <Field label="Side">
            <SegmentedControl
              value={state.side}
              onValueChange={(side) => update({ side })}
              options={[
                { value: 'buy', label: 'Buy' },
                { value: 'sell', label: 'Sell' },
              ]}
              className="w-full [&>button]:flex-1"
            />
          </Field>

          <div className="grid grid-cols-[minmax(0,5fr)_minmax(0,6fr)] gap-3">
            <Field label="Order type">
              <Select value={state.type} onValueChange={(type) => update({ type })} options={TYPE_OPTIONS} />
            </Field>
            <Field label="Time in force" error={shown('tif')}>
              <Select value={state.tif} onValueChange={(tif) => update({ tif })} options={tifOptions} />
            </Field>
          </div>

          <Field label="Size by">
            <SegmentedControl
              value={state.sizeMode}
              onValueChange={(sizeMode) => update({ sizeMode })}
              options={[
                { value: 'qty', label: 'Quantity' },
                { value: 'notional', label: `Amount (${currency})`, disabled: !allowsNotional(state.type), title: allowsNotional(state.type) ? undefined : 'Market orders only' },
              ]}
            />
          </Field>
          {state.sizeMode === 'qty' ? (
            <Field label="Quantity" required error={shown('qty')}>
              <NumberInput ref={sizeField} value={state.qty} onValueChange={(qty) => update({ qty })} onBlur={() => touch('qty')} maxDecimals={8} step="1" min="0" numeric placeholder="0" />
            </Field>
          ) : (
            <Field label="Amount" required error={shown('notional')} hint="The quantity is derived from the fill price.">
              <NumberInput ref={sizeField} value={state.notional} onValueChange={(notional) => update({ notional })} onBlur={() => touch('notional')} maxDecimals={2} step="100" min="0" numeric placeholder="0.00" suffix={currency} />
            </Field>
          )}

          {needsStop(state.type) ? (
            <Field label="Stop price" required error={shown('stopPrice')} hint="The order activates when the price reaches this level.">
              <NumberInput value={state.stopPrice} onValueChange={(stopPrice) => update({ stopPrice })} onBlur={() => touch('stopPrice')} maxDecimals={4} step="0.01" min="0" numeric placeholder="0.00" />
            </Field>
          ) : null}
          {needsLimit(state.type) ? (
            <Field label="Limit price" required error={shown('limitPrice')}>
              <NumberInput value={state.limitPrice} onValueChange={(limitPrice) => update({ limitPrice })} onBlur={() => touch('limitPrice')} maxDecimals={4} step="0.01" min="0" numeric placeholder="0.00" />
            </Field>
          ) : null}
          {state.type === 'trailing_stop' ? (
            <div className="grid grid-cols-2 gap-3">
              <Field label="Trail by">
                <Select
                  value={state.trailMode}
                  onValueChange={(trailMode) => update({ trailMode })}
                  options={[
                    { value: 'percent', label: 'Percent' },
                    { value: 'amount', label: `Amount (${currency})` },
                  ]}
                />
              </Field>
              <Field label={state.trailMode === 'percent' ? 'Trail percent' : 'Trail amount'} required error={shown('trailValue')}>
                <NumberInput value={state.trailValue} onValueChange={(trailValue) => update({ trailValue })} onBlur={() => touch('trailValue')} maxDecimals={4} min="0" numeric suffix={state.trailMode === 'percent' ? '%' : currency} />
              </Field>
            </div>
          ) : null}

          <Checkbox checked={state.reduceOnly} onCheckedChange={(reduceOnly) => update({ reduceOnly })} label="Reduce only" description="The order may only shrink an existing position." />

          <Switch checked={state.bracket} onCheckedChange={(bracket) => update({ bracket })} label="Bracket exits" description="Take-profit and stop-loss orders that wait until this order fills; one cancels the other." />
          {state.bracket ? (
            <fieldset className="flex flex-col gap-3 rounded-md border border-line p-3">
              <legend className="px-1 text-xs font-medium text-muted">Bracket</legend>
              <div className="grid grid-cols-2 gap-3">
                <Field label="Take-profit as">
                  <Select<TakeProfitMode>
                    value={state.takeProfitMode}
                    onValueChange={(takeProfitMode) => update({ takeProfitMode })}
                    options={[
                      { value: 'pct', label: 'Percent' },
                      { value: 'price', label: 'Price' },
                    ]}
                  />
                </Field>
                <Field label="Take-profit" labelAside="optional" error={shown('takeProfit')}>
                  <NumberInput value={state.takeProfit} onValueChange={(takeProfit) => update({ takeProfit })} onBlur={() => touch('takeProfit')} maxDecimals={4} min="0" numeric suffix={state.takeProfitMode === 'pct' ? '%' : currency} />
                </Field>
                <Field label="Stop-loss as">
                  <Select<StopLossMode>
                    value={state.stopLossMode}
                    onValueChange={(stopLossMode) => update({ stopLossMode })}
                    options={[
                      { value: 'pct', label: 'Percent' },
                      { value: 'price', label: 'Price' },
                      { value: 'trail_pct', label: 'Trailing %' },
                      { value: 'trail_amount', label: 'Trailing amount' },
                    ]}
                  />
                </Field>
                <Field label="Stop-loss" labelAside="optional" error={shown('stopLoss')}>
                  <NumberInput
                    value={state.stopLoss}
                    onValueChange={(stopLoss) => update({ stopLoss })}
                    onBlur={() => touch('stopLoss')}
                    maxDecimals={4}
                    min="0"
                    numeric
                    suffix={state.stopLossMode === 'pct' || state.stopLossMode === 'trail_pct' ? '%' : currency}
                  />
                </Field>
              </div>
              <p className="text-xs text-muted">Percentages are measured from the entry fill price.</p>
              {shown('bracket') || (touched.takeProfit && touched.stopLoss && errors.bracket) ? (
                <p role="alert" className="text-xs text-danger">
                  {errors.bracket}
                </p>
              ) : null}
            </fieldset>
          ) : null}

          <Field label="Note" labelAside="optional">
            <Input value={state.note} onChange={(event) => update({ note: event.target.value })} maxLength={200} placeholder="Why this trade" />
          </Field>

          {previewData ? <PreviewPanel preview={previewData} currency={currency} /> : null}
          {remark.shown ? <RemarkNote remark={remark.shown} currency={currency} /> : null}
          <SpokenOnce
            subject={`${ticketKey} ${previewData?.accepted ? '' : previewData?.reject_reason} ${remark.shown?.kind ?? ''}`}
            text={previewData ? estimateText(previewData, remark.shown !== null, currency) : null}
          />
          <div aria-live="polite" className="flex flex-col gap-2">
            {previewing ? (
              <p className="flex items-center gap-2 text-xs text-muted">
                <Spinner size={14} /> Checking the order with the simulator…
              </p>
            ) : null}
            {previewError ? (
              isApiError(previewError) && !isUnanswered(previewError) ? (
                <Rejection code={previewError.code} message={previewError.message} details={previewError.details} currency={currency} />
              ) : (
                <Callout tone="danger" title="Could not check the order">
                  <span className="block">{errorMessage(previewError)}</span>
                  <span className="block">Nothing has been submitted.</span>
                  <Button ref={keepPlace} size="sm" className="mt-2" loading={preview.isFetching} onClick={() => void preview.refetch()}>
                    Try again
                  </Button>
                </Callout>
              )
            ) : null}
            {!valid && !showAll ? <p className="text-xs text-muted">Fill in the ticket to see the estimated cost, fees and buying-power effect.</p> : null}
            {rejection && isUnanswered(rejection) ? (
              <Callout tone="danger" title="No answer from the simulator">
                {rejection.maybeDone ? null : `${rejection.message} `}
                {MAYBE_PLACED}
              </Callout>
            ) : rejection ? (
              <Rejection code={rejection.code} message={rejection.message} details={rejection.details} currency={currency} />
            ) : null}
          </div>

          <Button type="submit" variant="primary" size="lg" loading={submit.isPending} disabled={valid && !canSubmit && !submit.isPending}>
            {sideLabel} {tradedSymbol || 'order'}
          </Button>
        </form>
      )}
    </Card>
  )
}
