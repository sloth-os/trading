import { QueryClient, QueryObserver } from '@tanstack/react-query'
import { afterEach, expect, it } from 'vitest'

import { makeWorld } from '@/features/trade/testing'

import { applyWorld } from './lists'
import { worldKeys } from './query'
import type { ServerEventMap } from './stream/eventStream'

const queryClient = new QueryClient()
afterEach(() => queryClient.clear())

const EVENT = {
  world_id: 2,
  name: 'Renamed',
  cursor_ts: '2024-02-01T00:00:00Z',
  now_ts: '2024-02-01T21:00:00Z',
  last_session: '2024-02-01',
  end: '2024-12-20',
  speed: 4,
  status: 'running',
  phase: 'idle',
} satisfies ServerEventMap['world']

const list = () => queryClient.getQueryData<{ id: number }[]>(worldKeys.list())
const detail = () => queryClient.getQueryData(worldKeys.detail(2))

it('writes the whole state of the world into the list and the open world, and touches no other', () => {
  const live = makeWorld({ id: 1, kind: 'live', name: 'Live' })
  queryClient.setQueryData(worldKeys.list(), [live, makeWorld()], { updatedAt: 1_000 })
  queryClient.setQueryData(worldKeys.detail(2), makeWorld(), { updatedAt: 2_000 })
  queryClient.setQueryData(worldKeys.detail(1), live)
  expect(applyWorld(queryClient, EVENT)).toBe(true)
  const { world_id: _id, ...changes } = EVENT
  expect(detail()).toEqual({ ...makeWorld(), ...changes })
  expect(list()).toEqual([live, { ...makeWorld(), ...changes }])
  expect(queryClient.getQueryData(worldKeys.detail(1))).toEqual(live)
  // What the event does not say is as old as before.
  expect(queryClient.getQueryState(worldKeys.list())?.dataUpdatedAt).toBe(1_000)
  expect(queryClient.getQueryState(worldKeys.detail(2))?.dataUpdatedAt).toBe(2_000)
})

it('leaves it to a request when the event does not say everything or the world is new', () => {
  queryClient.setQueryData(worldKeys.list(), [makeWorld()])
  expect(applyWorld(queryClient, { world_id: 2, cursor_ts: null, status: 'paused' })).toBe(false)
  expect(applyWorld(queryClient, { ...EVENT, world_id: 9 })).toBe(false)
  expect(list()).toEqual([makeWorld()])
})

it('is not undone by an answer from before the event, and does not hide that something is out of date', async () => {
  queryClient.setQueryData(worldKeys.list(), [makeWorld()])
  let answer: (worlds: unknown[]) => void = () => {}
  const queryFn = () => new Promise<unknown[]>((resolve) => (answer = resolve))
  const request = queryClient.fetchQuery({ queryKey: worldKeys.list(), queryFn })
  expect(applyWorld(queryClient, EVENT)).toBe(false)
  answer([makeWorld()])
  await request
  expect(applyWorld(queryClient, EVENT)).toBe(true)

  // Marked as out of date while nobody looked: it stays so, and whoever opens it asks for it.
  await queryClient.invalidateQueries({ queryKey: worldKeys.all })
  expect(applyWorld(queryClient, { ...EVENT, name: 'Again' })).toBe(true)
  expect(queryClient.getQueryState(worldKeys.list())?.isInvalidated).toBe(true)
  // On screen it is asked for at once.
  const close = new QueryObserver(queryClient, { queryKey: worldKeys.list(), queryFn: () => Promise.reject(new Error('offline')), retry: false }).subscribe(() => {})
  await new Promise((resolve) => setTimeout(resolve, 10))
  expect(applyWorld(queryClient, EVENT)).toBe(false)
  close()
})
