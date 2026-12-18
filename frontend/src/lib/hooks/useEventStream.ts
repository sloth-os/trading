import { useEffect, useRef, useSyncExternalStore } from 'react'

import { eventStream, type ServerEventKind, type ServerEventMap, type StreamStatus } from '../stream/eventStream'

/**
 * React to one kind of server event while the component is mounted:
 * `useEventStream('order', (e) => { if (e.account_id === accountId) flash(e.order_id) })`.
 * The handler may change between renders; the subscription is kept.
 */
export function useEventStream<K extends ServerEventKind>(kind: K, handler: (data: ServerEventMap[K]) => void, enabled = true): void {
  const latest = useRef(handler)
  useEffect(() => {
    latest.current = handler
  })
  useEffect(() => {
    if (!enabled) return
    return eventStream.subscribe(kind, (data) => latest.current(data))
  }, [kind, enabled])
}

/** Connection state of the tab's stream, for a "reconnecting" indicator. */
export function useEventStreamStatus(): StreamStatus {
  return useSyncExternalStore(
    (listener) => eventStream.onStatus(listener),
    () => eventStream.status,
    () => 'idle' as StreamStatus,
  )
}
