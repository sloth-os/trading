/** Form parts shared by the simulator's dialogs: the frame, the starting cash, the trading rules and the reason a request failed. */
import type { FormEvent, ReactNode } from 'react'

import { useMeta } from '@/app/meta'
import { errorMessage, isApiError, isUnanswered } from '@/lib/api'
import { NO_ANSWER } from '@/lib/api/errors'
import { dec, formatMoney, tryDecimal } from '@/lib/format'
import { Button, Callout, Checkbox, Dialog, Field, NumberInput, Select, revealInDialog, type useToast } from '@/ui'

import { takesMinimum, type CommissionKind, type RulesErrors, type RulesState } from './rules'

const NO_ANSWER_TITLE = 'No answer from the simulator'

/** The checks of the request itself do not name the field in their reason: `starting_cash` → `Starting cash: …`. */
function fieldReason(code: string, field: string, message: string): string {
  if (code !== 'validation_failed' || field === '_') return message
  const words = field.replace(/[._]/g, ' ')
  return `${words.charAt(0).toUpperCase()}${words.slice(1)}: ${message}`
}

/**
 * Why a request failed. A request without an answer may have been carried out all the same: `unsure` says what may have
 * happened and where to look before trying again. Without it, trying again does no harm.
 */
export function Failure({ error, title, unsure }: { error: unknown; title: string; unsure?: string }) {
  if (!error) return null
  const unanswered = isUnanswered(error)
  const fields = isApiError(error) ? Object.entries(error.fieldErrors).map(([field, message]) => fieldReason(error.code, field, message)) : []
  return (
    <div ref={revealInDialog}>
      <Callout tone="danger" title={unanswered ? NO_ANSWER_TITLE : title}>
        {unanswered && unsure ? (
          unsure
        ) : isApiError(error) && error.maybeDone ? (
          NO_ANSWER.message
        ) : fields.length > 0 ? (
          <ul className="list-disc pl-4">
            {fields.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        ) : (
          errorMessage(error)
        )}
        {isApiError(error) ? (
          <span className="mt-1 block text-xs text-muted">
            Code: <code>{error.code}</code>
          </span>
        ) : null}
      </Callout>
    </div>
  )
}

/** The same in a notice, for a dialog that is gone when the request fails. */
export function noticeFailure(toast: ReturnType<typeof useToast>, title: string, unsure: string): (error: unknown) => void {
  return (error) => void (isUnanswered(error) ? toast.toast({ tone: 'danger', title: NO_ANSWER_TITLE, description: unsure }) : toast.error(title, error))
}

const MAX_CASH = 1_000_000_000

/** What is wrong with the cash an account is to start with. An empty field stands for the default. */
export function startingCashError(value: string, lowest = 1): string | undefined {
  return value.trim() !== '' && !(Number(value) >= lowest && Number(value) <= MAX_CASH) ? `Between ${formatMoney(lowest, { decimals: 0 })} and $1 billion.` : undefined
}

/** The starting cash of a new account or competition, with what it is when the field stays empty. */
export function StartingCashField({ value, lowest, onValueChange }: { value: string; lowest?: number; onValueChange: (value: string) => void }) {
  const standard = tryDecimal(useMeta().data?.default_starting_cash)
  return (
    <Field label="Starting cash" labelAside="optional" error={startingCashError(value, lowest)} hint={standard ? `Leave empty to start with ${formatMoney(standard)}.` : "Leave empty for the installation's default."}>
      <NumberInput value={value} onValueChange={onValueChange} maxDecimals={2} min="0" numeric placeholder={standard ? dec.toFixed(standard, 2) : undefined} />
    </Field>
  )
}

const COMMISSION_OPTIONS: { value: CommissionKind; label: string }[] = [
  { value: 'none', label: 'No commission' },
  { value: 'per_share', label: 'Per share' },
  { value: 'percent', label: 'Percent of the order value' },
  { value: 'flat', label: 'Flat fee per order' },
]

export const LIMIT_FILLS: { value: RulesState['limitFill']; label: string }[] = [
  { value: 'touch', label: 'Touches the limit' },
  { value: 'through', label: 'Trades through the limit' },
]

/** That of coins is not offered by the forms, so they say what it is. */
export const slippageHint = (rules: RulesState): string => `Basis points against you on market and stop orders (1 bp = 0.01%). Coins: ${rules.cryptoSlippageBps} bps.`

export function RulesFields({ rules, errors, kind, currency, guardAlwaysOn = false, onChange }: { rules: RulesState; errors: RulesErrors; kind: 'cash' | 'margin'; currency: string; /** The liquidity guard cannot be turned off here. */ guardAlwaysOn?: boolean; onChange: (patch: Partial<RulesState>) => void }) {
  return (
    <fieldset className="flex flex-col gap-3 rounded-md border border-line p-3">
      <legend className="px-1 text-xs font-medium text-muted">Trading rules</legend>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Commission">
          <Select value={rules.commissionKind} onValueChange={(commissionKind) => onChange({ commissionKind })} options={COMMISSION_OPTIONS} />
        </Field>
        {rules.commissionKind !== 'none' ? (
          <Field label={rules.commissionKind === 'percent' ? 'Commission rate' : rules.commissionKind === 'per_share' ? 'Commission per share' : 'Fee per order'} error={errors.commissionRate} hint={rules.commissionKind === 'percent' ? 'At most 5%.' : undefined}>
            <NumberInput value={rules.commissionRate} onValueChange={(commissionRate) => onChange({ commissionRate })} maxDecimals={4} min="0" numeric suffix={rules.commissionKind === 'percent' ? '%' : currency} />
          </Field>
        ) : null}
        {takesMinimum(rules.commissionKind) ? (
          <Field label="Minimum commission per order" error={errors.commissionMinimum}>
            <NumberInput value={rules.commissionMinimum} onValueChange={(commissionMinimum) => onChange({ commissionMinimum })} maxDecimals={2} min="0" numeric suffix={currency} />
          </Field>
        ) : null}
        <Field label="Slippage" error={errors.slippageBps} hint={slippageHint(rules)}>
          <NumberInput value={rules.slippageBps} onValueChange={(slippageBps) => onChange({ slippageBps })} maxDecimals={2} min="0" max="500" numeric suffix="bps" />
        </Field>
        <Field label="Spread" error={errors.spreadBps} hint="Basis points on each side of a live price that comes without a bid and an ask.">
          <NumberInput value={rules.spreadBps} onValueChange={(spreadBps) => onChange({ spreadBps })} maxDecimals={2} min="0" max="500" numeric suffix="bps" />
        </Field>
        <Field label="Limit orders fill when the price" hint="On daily prices. A live quote fills a limit order when it reaches the limit.">
          <Select value={rules.limitFill} onValueChange={(limitFill) => onChange({ limitFill })} options={LIMIT_FILLS} />
        </Field>
      </div>
      <Checkbox checked={rules.allowFractional} onCheckedChange={(allowFractional) => onChange({ allowFractional })} label="Allow fractional quantities" />
      <Checkbox checked={guardAlwaysOn || rules.liquidityGuard} disabled={guardAlwaysOn} onCheckedChange={(liquidityGuard) => onChange({ liquidityGuard })} label="Liquidity guard" description="No position above 10% of the average daily volume, and no purchase or short sale of shares below 1.00." />
      {kind === 'margin' ? (
        <>
          <Checkbox checked={rules.allowShort} onCheckedChange={(allowShort) => onChange({ allowShort })} label="Allow short selling" description="Selling more than you hold opens a short position and pays a borrow fee." />
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Initial margin" error={errors.initialMargin} hint="50% means up to 2× leverage.">
              <NumberInput value={rules.initialMargin} onValueChange={(initialMargin) => onChange({ initialMargin })} maxDecimals={2} min="10" max="100" numeric suffix="%" />
            </Field>
            <Field label="Maintenance margin, long" error={errors.maintenanceLong}>
              <NumberInput value={rules.maintenanceLong} onValueChange={(maintenanceLong) => onChange({ maintenanceLong })} maxDecimals={2} min="5" max="100" numeric suffix="%" />
            </Field>
            <Field label="Maintenance margin, short" error={errors.maintenanceShort}>
              <NumberInput value={rules.maintenanceShort} onValueChange={(maintenanceShort) => onChange({ maintenanceShort })} maxDecimals={2} min="5" max="100" numeric suffix="%" />
            </Field>
            <Field label="Margin interest per year" error={errors.marginRate}>
              <NumberInput value={rules.marginRate} onValueChange={(marginRate) => onChange({ marginRate })} maxDecimals={2} min="0" max="100" numeric suffix="%" />
            </Field>
            <Field label="Borrow fee per year" error={errors.borrowRate}>
              <NumberInput value={rules.borrowRate} onValueChange={(borrowRate) => onChange({ borrowRate })} maxDecimals={2} min="0" max="100" numeric suffix="%" />
            </Field>
          </div>
        </>
      ) : null}
    </fieldset>
  )
}

/** `modalOnly`: what was typed is not thrown away by a click beside the form or by Escape, which holds for every long form. */
export function FormDialog({ title, description, formId, submitLabel, pending, disabled, onClose, onSubmit, size, modalOnly = size === 'lg', tone, children }: { title: string; description?: ReactNode; formId: string; submitLabel: string; pending: boolean; disabled?: boolean; onClose: () => void; onSubmit: () => void; size?: 'sm' | 'md' | 'lg'; modalOnly?: boolean; tone?: 'danger'; children: ReactNode }) {
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!disabled) onSubmit()
  }
  return (
    <Dialog
      open
      modalOnly={modalOnly}
      onOpenChange={(open) => !open && onClose()}
      title={title}
      description={description}
      size={size}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant={tone === 'danger' ? 'danger' : 'primary'} type="submit" form={formId} loading={pending} disabled={disabled}>
            {submitLabel}
          </Button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="flex flex-col gap-3" noValidate>
        {children}
      </form>
    </Dialog>
  )
}
