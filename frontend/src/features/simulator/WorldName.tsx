/** Names the world something belongs to, on pages that are also open while another world is selected. */
import { useSelection } from '@/app/selection'

import { useWorlds } from './api'

/** `name(id)` and `isReplay(id)` for any world of the user; a world that is gone has a name that says so. */
export function useWorldNames() {
  const worlds = useWorlds()
  const find = (id: number | undefined) => worlds.data?.find((world) => world.id === id)
  return {
    name: (id: number | undefined): string => {
      const world = find(id)
      if (world) return world.kind === 'live' ? 'Live market' : world.name
      return worlds.isPending ? '…' : 'A deleted world'
    },
    /** Also for a world that is gone: only replays can be deleted, and their times stay simulated ones. */
    isReplay: (id: number | undefined): boolean => {
      const world = find(id)
      return world ? world.kind === 'replay' : id !== undefined && worlds.data !== undefined
    },
  }
}

/** The name, and a remark when the header of the page shows another world. */
export function WorldName({ worldId }: { worldId: number }) {
  const { name } = useWorldNames()
  const selected = useSelection().worldId
  return (
    <>
      <span className="break-words">{name(worldId)}</span>
      {selected !== null && selected !== worldId ? <span className="text-muted"> (another one is selected above)</span> : null}
    </>
  )
}
