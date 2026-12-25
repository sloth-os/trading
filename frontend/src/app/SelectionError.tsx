import { Button, keepPlace } from '@/ui'

import { useSelection } from './selection'

/** For a page that sends something about the selected world or account: why it cannot, as long as they could not be loaded. */
export function SelectionError() {
  const { error, world, retry } = useSelection()
  if (!error) return null
  return (
    <span className="flex flex-wrap items-center gap-1.5">
      <span role="alert" className="text-xs text-danger">
        Your {world ? 'accounts' : 'worlds'} could not be loaded.
      </span>
      <Button ref={keepPlace} size="sm" onClick={retry}>
        Try again
      </Button>
    </span>
  )
}
