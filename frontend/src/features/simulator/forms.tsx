/** Form parts shared by the simulator's dialogs: the frame, the trading rules and the reason a request failed. */
import type { FormEvent, ReactNode } from 'react'

import { errorMessage, isApiError } from '@/lib/api'
import { Button, Callout, Checkbox, Dialog, Field, NumberInput, Select, revealInDialog } from '@/ui'

import type { CommissionKind, RulesState } from './rules'

export function Failure({ error, title }: { error: unknown; title: string }) {
  if (!error) return null
  const fields = isApiError(error) ? Object.entries(error.fieldErrors) : []
  return (
    <div ref={revealInDialog}>
      <Callout tone="danger" title={title}>
        {fields.length > 0 ? (
          <ul className="list-disc pl-4">
            {fields.map(([field, message]) => (
              <li key={field}>{message}</li>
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

const COMMISSION_OPTIONS: { value: CommissionKind; label: string }[] = [
  { value: 'none', label: 'No commission' },
  { value: 'per_share', label: 'Per share' },
  { value: 'percent', label: 'Percent of the order value' },
  { value: 'flat', label: 'Flat fee per order' },
]

export function RulesFields({ rules, kind, currency, guardAlwaysOn = false, onChange }: { rules: RulesState; kind: 'cash' | 'margin'; currency: string; /** The liquidity guard cannot be turned off here. */ guardAlwaysOn?: boolean; onChange: (patch: Partial<RulesState>) => void }) {
  return (
    <fieldset className="flex flex-col gap-3 rounded-md border border-line p-3">
      <legend className="px-1 text-xs font-medium text-muted">Trading rules</legend>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Commission">
          <Select value={rules.commissionKind} onValueChange={(commissionKind) => onChange({ commissionKind })} options={COMMISSION_OPTIONS} />
        </Field>
        {rules.commissionKind !== 'none' ? (
          <>
            <Field label={rules.commissionKind === 'percent' ? 'Commission rate' : rules.commissionKind === 'per_share' ? 'Commission per share' : 'Fee per order'} hint={rules.commissionKind === 'percent' ? 'At most 5%.' : undefined}>
              <NumberInput value={rules.commissionRate} onValueChange={(commissionRate) => onChange({ commissionRate })} maxDecimals={4} min="0" numeric suffix={rules.commissionKind === 'percent' ? '%' : currency} />
            </Field>
            <Field label="Minimum commission per order">
              <NumberInput value={rules.commissionMinimum} onValueChange={(commissionMinimum) => onChange({ commissionMinimum })} maxDecimals={2} min="0" numeric suffix={currency} />
            </Field>
          </>
        ) : null}
        <Field label="Slippage" hint="Basis points against you on every fill (1 bp = 0.01%).">
          <NumberInput value={rules.slippageBps} onValueChange={(slippageBps) => onChange({ slippageBps })} maxDecimals={2} min="0" max="500" numeric suffix="bps" />
        </Field>
        <Field label="Spread" hint="Simulated bid-ask spread in basis points.">
          <NumberInput value={rules.spreadBps} onValueChange={(spreadBps) => onChange({ spreadBps })} maxDecimals={2} min="0" max="500" numeric suffix="bps" />
        </Field>
        <Field label="Limit orders fill when the price">
          <Select
            value={rules.limitFill}
            onValueChange={(limitFill) => onChange({ limitFill })}
            options={[
              { value: 'touch', label: 'Touches the limit' },
              { value: 'through', label: 'Trades through the limit' },
            ]}
          />
        </Field>
      </div>
      <Checkbox checked={rules.allowFractional} onCheckedChange={(allowFractional) => onChange({ allowFractional })} label="Allow fractional quantities" />
      <Checkbox checked={guardAlwaysOn || rules.liquidityGuard} disabled={guardAlwaysOn} onCheckedChange={(liquidityGuard) => onChange({ liquidityGuard })} label="Liquidity guard" description="Reject orders above 10% of the average daily volume or in instruments below 1.00." />
      {kind === 'margin' ? (
        <>
          <Checkbox checked={rules.allowShort} onCheckedChange={(allowShort) => onChange({ allowShort })} label="Allow short selling" description="Selling more than you hold opens a short position and pays a borrow fee." />
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Initial margin" hint="50% means up to 2× leverage.">
              <NumberInput value={rules.initialMargin} onValueChange={(initialMargin) => onChange({ initialMargin })} maxDecimals={2} min="10" max="100" numeric suffix="%" />
            </Field>
            <Field label="Maintenance margin, long">
              <NumberInput value={rules.maintenanceLong} onValueChange={(maintenanceLong) => onChange({ maintenanceLong })} maxDecimals={2} min="5" max="100" numeric suffix="%" />
            </Field>
            <Field label="Maintenance margin, short">
              <NumberInput value={rules.maintenanceShort} onValueChange={(maintenanceShort) => onChange({ maintenanceShort })} maxDecimals={2} min="5" max="100" numeric suffix="%" />
            </Field>
            <Field label="Margin interest per year">
              <NumberInput value={rules.marginRate} onValueChange={(marginRate) => onChange({ marginRate })} maxDecimals={2} min="0" max="100" numeric suffix="%" />
            </Field>
            <Field label="Borrow fee per year">
              <NumberInput value={rules.borrowRate} onValueChange={(borrowRate) => onChange({ borrowRate })} maxDecimals={2} min="0" max="100" numeric suffix="%" />
            </Field>
          </div>
        </>
      ) : null}
    </fieldset>
  )
}

export function FormDialog({ title, description, formId, submitLabel, pending, disabled, onClose, onSubmit, size, tone, children }: { title: string; description?: ReactNode; formId: string; submitLabel: string; pending: boolean; disabled?: boolean; onClose: () => void; onSubmit: () => void; size?: 'sm' | 'md' | 'lg'; tone?: 'danger'; children: ReactNode }) {
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!disabled) onSubmit()
  }
  return (
    <Dialog
      open
      // A long form is not thrown away by a click beside it.
      modalOnly={size === 'lg'}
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
