import { cn } from '@/lib/cn'
import { DEFAULT_EXCHANGE_ZONE, formatDateTime, formatTime, isSameClock, toIsoDate } from '@/lib/format'
import { usePreferences } from '@/lib/preferences'
import { Button, ChevronDownIcon, DropdownMenu, GlobeIcon, RefreshIcon, TrophyIcon, WalletIcon, type MenuItem } from '@/ui'

import { useSelection } from '../selection'

/** World and account pickers of the header. Hidden while the server has no simulator routes. */
export function WorldAccountSelectors({ className }: { className?: string }) {
  const selection = useSelection()
  const line = cn('flex min-w-0 items-center gap-1.5', className)
  if (!selection.available) {
    // Without a world the pages show the live market: that the worlds are missing has to be seen on every one of them.
    return selection.error ? (
      <div className={line}>
        <Button size="sm" leftIcon={<RefreshIcon size={14} />} onClick={selection.retry} className="min-w-0 !shrink">
          <span className="truncate">Worlds not loaded, try again</span>
        </Button>
      </div>
    ) : null
  }

  const worldItems: MenuItem[] = [
    { type: 'label', label: 'World' },
    ...selection.worlds.map<MenuItem>((world) => ({
      label: world.name,
      hint: world.kind === 'live' ? 'Live' : world.competition_id != null ? 'Competition' : 'Replay',
      checked: world.id === selection.worldId,
      onSelect: () => selection.setWorld(world.id),
    })),
  ]
  // What the account picker says while there is nothing to choose.
  const [noAccount, reason] = selection.error
    ? ['Not loaded', 'Your accounts could not be loaded.']
    : selection.loading
      ? ['Loading', 'Your accounts are being loaded.']
      : ['No account', selection.world?.competition_id != null ? 'You have no open account in this competition.' : 'This world has no account yet. Create one under Simulator.']
  const accountItems: MenuItem[] =
    selection.accounts.length > 0
      ? [
          { type: 'label', label: 'Account' },
          ...selection.accounts.map<MenuItem>((account) => ({
            label: account.name,
            hint: account.competition_id != null ? 'Competition' : account.currency,
            checked: account.id === selection.accountId,
            onSelect: () => selection.setAccount(account.id),
          })),
        ]
      : [{ type: 'label', label: reason }, ...(selection.error ? [{ label: 'Try again', onSelect: selection.retry }] : [])]

  return (
    <div className={line}>
      <DropdownMenu
        trigger={
          <Button size="sm" leftIcon={<GlobeIcon size={14} />} rightIcon={<ChevronDownIcon size={14} />} aria-label={`World: ${selection.world?.name ?? 'none'}`} className="min-w-0 !shrink max-sm:flex-1 max-sm:justify-between sm:max-w-40">
            <span className="truncate">{selection.world?.name ?? 'World'}</span>
          </Button>
        }
        items={worldItems}
      />
      <DropdownMenu
        trigger={
          <Button size="sm" leftIcon={selection.account?.competition_id != null ? <TrophyIcon size={14} /> : <WalletIcon size={14} />} rightIcon={<ChevronDownIcon size={14} />} aria-label={`Account: ${selection.account?.name ?? noAccount}${selection.account?.competition_id != null ? ' (competition)' : ''}`} className="min-w-0 !shrink max-sm:flex-1 max-sm:justify-between sm:max-w-44">
            <span className="truncate">{selection.account?.name ?? noAccount}</span>
          </Button>
        }
        items={accountItems}
      />
    </div>
  )
}

/** The simulated time on the exchange's clock and, when it differs, on the user's, which the pages use. */
function WorldClock({ value }: { value: string }) {
  const { timeZone } = usePreferences()
  return (
    <time dateTime={value} className="tnum font-medium text-fg">
      {formatDateTime(value, { timeZone: DEFAULT_EXCHANGE_ZONE, zone: true })}
      {isSameClock(timeZone) ? null : <span className="font-normal"> ({ownTime(value, timeZone)})</span>}
    </time>
  )
}

/** With the date only where it is another day than at the exchange. */
function ownTime(value: string, timeZone: string): string {
  const sameDay = toIsoDate(value, timeZone) === toIsoDate(value, DEFAULT_EXCHANGE_ZONE)
  return `${sameDay ? formatTime(value, { timeZone, zone: true }) : formatDateTime(value, { timeZone, zone: true })} on your clock`
}

/** Persistent notice while a replay world is selected: simulated time must be unmistakable. */
export function ReplayBanner() {
  const { world, isReplay } = useSelection()
  if (!isReplay || !world) return null
  return (
    <div role="status" className="flex flex-wrap items-center gap-x-2 gap-y-0.5 border-b border-line bg-warning-soft px-4 py-1.5 text-xs text-fg">
      <span className="font-semibold text-warning">Replay world</span>
      <span className="font-medium wrap-anywhere">{world.name}</span>
      <span className="text-muted">
        Simulated time{(world.now_ts ?? world.cursor_ts) ? ': ' : ''}
        {(world.now_ts ?? world.cursor_ts) ? <WorldClock value={(world.now_ts ?? world.cursor_ts) as string} /> : ' has not started'}. Prices, orders and fills follow this world&apos;s clock, not today&apos;s market.
      </span>
    </div>
  )
}
