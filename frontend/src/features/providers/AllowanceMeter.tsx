/** How much of a daily token allowance is used, as a bar that changes colour when it runs out. */
export function AllowanceMeter({ label, used, limit }: { label: string; used: number; limit: number }) {
  const share = Math.min(1, used / limit)
  return (
    <span role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={limit} aria-valuenow={Math.min(used, limit)} className="block h-1.5 w-full overflow-hidden rounded-full bg-surface-3">
      <span className={share >= 1 ? 'block h-full bg-status-critical' : share >= 0.8 ? 'block h-full bg-status-warning' : 'block h-full bg-accent'} style={{ width: `${Math.round(share * 100)}%` }} />
    </span>
  )
}
