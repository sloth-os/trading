/** Deploy a strategy version on a paper account as a bot. */
import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router'

import { isApiError, isUnanswered } from '@/lib/api'
import { tryDecimal } from '@/lib/format'
import { announce, useWhenGone } from '@/lib/mutations'
import { Button, Callout, Dialog, ErrorState, Field, Input, NumberInput, Select, Switch, revealInDialog, useToast } from '@/ui'

import { useAccounts, useWorlds } from '../simulator/api'
import { Failure, noticeFailure } from '../simulator/forms'
import { cleanSymbol, isSymbol, sellsShort } from '../strategies/spec'
import { StrategyPicker, usePickedSpec, type PickedStrategy } from '../strategies/StrategyPicker'
import { useDeploymentMutations } from './api'
import type { Deployment } from './types'

const maybeDeployed = (active: boolean) => `The bot may have been deployed${active ? ', and then it trades already' : ''}. Look at the list of bots before you try again.`

export interface DeployDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** Preselected strategy (coming from the editor or a backtest). */
  initial?: PickedStrategy
  /** Preselected account (the one chosen in the header). */
  accountId?: number | null
  onDeployed: (deployment: Deployment) => void
}

/** `"aapl, brk/b"` → `['AAPL', 'BRK.B']`. */
export function parseSymbols(text: string): string[] {
  return [...new Set(text.split(/[\s,;]+/).map(cleanSymbol).filter(Boolean))]
}

export function DeployDialog({ open, onOpenChange, initial, accountId, onDeployed }: DeployDialogProps) {
  const toast = useToast()
  const whenGone = useWhenGone(open)
  const [picked, setPicked] = useState<PickedStrategy>(initial ?? { strategyId: null, version: null })
  const [account, setAccount] = useState<string>(accountId ? String(accountId) : '')
  const [name, setName] = useState('')
  const [symbols, setSymbols] = useState('')
  const [params, setParams] = useState<Record<string, string>>({})
  const [active, setActive] = useState(true)
  const [submitted, setSubmitted] = useState(false)
  const accounts = useAccounts()
  const worlds = useWorlds()
  const { spec, name: strategyName, loading } = usePickedSpec(picked)
  const { create } = useDeploymentMutations()
  const reset = create.reset

  useEffect(() => {
    if (!open) return
    setPicked(initial ?? { strategyId: null, version: null })
    setAccount(accountId ? String(accountId) : '')
    setName('')
    setSymbols('')
    setParams({})
    setActive(true)
    setSubmitted(false)
    reset()
    // Reset only when the dialog opens: the preselection must not overwrite what the user changes later.
    // oxlint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  // The header's account may arrive after the dialog opened (a direct link): adopt it while nothing is chosen.
  useEffect(() => {
    if (open && accountId) setAccount((current) => (current === '' ? String(accountId) : current))
  }, [open, accountId])

  const accountOptions = useMemo(() => {
    const worldName = new Map((worlds.data ?? []).map((world) => [world.id, world.kind === 'live' ? 'Live world' : world.name]))
    return (accounts.data ?? []).map((item) => ({ value: String(item.id), label: `${item.name} · ${worldName.get(item.world_id) ?? `World ${item.world_id}`}`, disabled: item.automation !== null && item.automation !== undefined }))
  }, [accounts.data, worlds.data])
  const chosen = (accounts.data ?? []).find((item) => String(item.id) === account)
  const generated = (worlds.data ?? []).find((world) => world.id === chosen?.world_id)?.data_mode === 'synthetic'
  const universe = Array.isArray(spec?.universe) ? spec.universe : []
  const overrides = parseSymbols(symbols)
  const wrongSymbol = overrides.find((symbol) => !isSymbol(symbol))
  // Only what the chosen version declares: values typed for a strategy picked before are not on screen.
  const typedParams = Object.entries(params).filter(([key, text]) => text.trim() !== '' && spec?.params?.[key] !== undefined)
  const badParam = typedParams.some(([, text]) => !tryDecimal(text))
  const errors = {
    strategy: picked.strategyId === null ? 'Choose the strategy to deploy.' : undefined,
    account: account === '' ? 'Choose the account the bot trades on.' : undefined,
    symbols: wrongSymbol !== undefined ? `“${wrongSymbol}” is not a symbol. Enter symbols, such as AAPL, MSFT, separated by commas.` : overrides.length > 50 ? 'At most 50 symbols.' : undefined,
    params: badParam ? 'Parameter values must be numbers.' : undefined,
  }
  const invalid = Object.values(errors).some(Boolean)

  const submit = () => {
    setSubmitted(true)
    if (invalid || picked.strategyId === null) return
    const bot = { name: name.trim() || strategyName || 'Bot', strategy_id: picked.strategyId, version: picked.version, account_id: Number(account), symbols: overrides.length > 0 ? overrides : null, params: Object.fromEntries(typedParams.map(([key, text]) => [key, Number(text)])), active }
    announce(create.mutateAsync(bot, { onSuccess: onDeployed }), {
      onSuccess: (deployment) => toast.success('Bot deployed', deployment.status === 'active' ? 'It evaluates the next completed bar.' : 'It is paused: resume it to start trading.'),
      onError: whenGone(noticeFailure(toast, 'Could not deploy the bot', maybeDeployed(active))),
    })
  }

  return (
    <Dialog
      open={open}
      onOpenChange={onOpenChange}
      size="lg"
      modalOnly
      title="Deploy a bot"
      description="The bot evaluates one strategy version on every completed bar of the account’s world and submits simulated orders through the normal order checks."
      footer={
        <>
          <Button onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button type="submit" form="deploy-bot" variant="primary" loading={create.isPending} disabled={loading}>
            Deploy bot
          </Button>
        </>
      }
    >
      <form
        id="deploy-bot"
        className="flex flex-col gap-3"
        noValidate
        onSubmit={(event) => {
          event.preventDefault()
          submit()
        }}
      >
        <StrategyPicker value={picked} onChange={setPicked} error={submitted ? errors.strategy : undefined} />
        <Field
          label="Account"
          required
          error={submitted ? errors.account : undefined}
          hint={
            !accounts.isPending && accountOptions.length === 0 ? (
              <>
                You have no paper account yet. <Link to="/simulator/accounts" className="text-accent-text underline">Create one</Link> first.
              </>
            ) : (
              'An account runs one automation at a time; accounts that already have one are not selectable.'
            )
          }
        >
          <Select value={account} placeholder={accounts.isPending ? 'Loading…' : 'Choose an account'} options={accountOptions} onValueChange={setAccount} />
        </Field>
        {chosen && sellsShort(spec) && !(chosen.kind === 'margin' && chosen.settings.allow_short === true) ? (
          <Callout tone="warning" title="This strategy sells short, which the account does not allow">
            Its short entries will be refused. Short selling takes a margin account with “Allow short selling” switched on in its trading rules.
          </Callout>
        ) : null}
        <Field label="Bot name" labelAside="optional" hint="Defaults to the strategy’s name.">
          <Input value={name} maxLength={100} placeholder={strategyName ?? ''} onChange={(event) => setName(event.target.value)} />
        </Field>
        <Field label="Symbols" labelAside="optional" error={submitted ? errors.symbols : undefined} hint={universe.length > 0 ? `Empty: the strategy’s universe (${universe.slice(0, 6).join(', ')}${universe.length > 6 ? ', …' : ''}).` : 'Empty: the strategy’s universe. Separate symbols with commas.'}>
          <Input value={symbols} className="font-mono uppercase" placeholder="Strategy universe" onChange={(event) => setSymbols(event.target.value)} />
        </Field>
        {Object.keys(spec?.params ?? {}).length > 0 ? (
          <fieldset>
            <legend className="mb-1 text-xs font-medium text-fg">Parameters</legend>
            <p className="mb-2 text-xs text-muted">Empty fields use the strategy’s values.</p>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
              {Object.entries(spec?.params ?? {}).map(([key, param]) => (
                <Field key={key} label={<span className="font-mono">{key}</span>}>
                  <NumberInput value={params[key] ?? ''} allowNegative maxDecimals={param?.type === 'int' ? 0 : 8} placeholder={String(param?.value ?? '')} onValueChange={(text) => setParams((current) => ({ ...current, [key]: text }))} />
                </Field>
              ))}
            </div>
            {submitted && errors.params ? (
              <p role="alert" className="mt-1 text-xs text-danger">
                {errors.params}
              </p>
            ) : null}
          </fieldset>
        ) : null}
        <Switch label="Start trading at once" description="Off: the bot is created paused and trades only after you resume it." checked={active} onCheckedChange={setActive} />
        {isUnanswered(create.error) ? <Failure error={create.error} title="The bot could not be deployed" unsure={maybeDeployed(create.variables?.active === true)} /> : create.error ? <ErrorState compact error={create.error} title="The bot could not be deployed" /> : null}
        {generated && isApiError(create.error) && create.error.code === 'unknown_symbol' ? (
          <div ref={revealInDialog}>
            <Callout tone="info">The market of this world is generated and has instruments of its own, such as SYN-ALFA and SYN-BYTE. Enter the ones the bot should trade under Symbols.</Callout>
          </div>
        ) : null}
      </form>
    </Dialog>
  )
}
