import { onlineManager, useMutation, useQuery } from '@tanstack/react-query'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { ApiError, networkError } from '@/lib/api/errors'
import { renderWithProviders } from '@/test/render'

import { createQueryClient, pollWhile } from './query'

afterEach(() => {
  vi.useRealTimers()
  onlineManager.setOnline(true)
})

/** A bot that somebody pauses. `read` answers what it is doing, `pause` what became of the action. */
function Bot({ read, pause }: { read: () => Promise<string>; pause: () => Promise<void> }) {
  const status = useQuery({ queryKey: ['bot'], queryFn: read })
  const change = useMutation({ mutationFn: pause })
  return (
    <button aria-busy={change.isPending} onClick={() => change.mutate()}>
      {status.data}
      {change.error ? `, ${change.error.message}` : null}
    </button>
  )
}

const bot = () => screen.getByRole('button')

it.each([
  { answer: 'none', error: networkError(undefined, true), reads: 2, shows: /^paused, No answer from the server/ },
  { answer: 'a failure of the server', error: new ApiError({ status: 503, code: 'database_unavailable', message: 'No database.' }), reads: 2, shows: 'paused, No database.' },
  { answer: 'its object is in another state', error: new ApiError({ status: 409, code: 'conflict', message: 'Not now.' }), reads: 2, shows: 'paused, Not now.' },
  { answer: 'its object is gone', error: new ApiError({ status: 404, code: 'not_found', message: 'No such bot.' }), reads: 2, shows: 'paused, No such bot.' },
  { answer: 'its values are wrong', error: new ApiError({ status: 422, code: 'validation_failed', message: 'Not so.' }), reads: 1, shows: 'active, Not so.' },
])('reads again what is on the screen when an action has shown that it may be outdated (answer: $answer)', async ({ error, reads, shows }) => {
  const read = vi.fn<() => Promise<string>>().mockResolvedValue('paused').mockResolvedValueOnce('active')
  renderWithProviders(<Bot read={read} pause={() => Promise.reject(error)} />)
  await waitFor(() => expect(bot()).toHaveTextContent('active'))
  fireEvent.click(bot())
  // The failure appears together with the state of now.
  await waitFor(() => expect(bot()).toHaveTextContent(error.message))
  expect(bot()).toHaveTextContent(shows)
  expect(read).toHaveBeenCalledTimes(reads)
})

it('asks again while an answer says that it is worth it, but not for something that is gone', () => {
  const every = pollWhile(2_000, (status: string) => status === 'running')
  expect(every({ state: { data: undefined, error: null } })).toBe(false)
  expect(every({ state: { data: 'done', error: null } })).toBe(false)
  expect(every({ state: { data: 'running', error: null } })).toBe(2_000)
  expect(every({ state: { data: 'running', error: networkError() } })).toBe(2_000)
  expect(every({ state: { data: 'running', error: new ApiError({ status: 404, code: 'not_found', message: 'No such run.' }) } })).toBe(false)
})

it('tells the failure after three seconds when nothing can be read either', async () => {
  const read = vi.fn<() => Promise<string>>().mockReturnValue(new Promise(() => {})).mockResolvedValueOnce('active')
  renderWithProviders(<Bot read={read} pause={() => Promise.reject(networkError(undefined, true))} />)
  await waitFor(() => expect(bot()).toHaveTextContent('active'))
  vi.useFakeTimers({ shouldAdvanceTime: true })
  fireEvent.click(bot())
  await vi.advanceTimersByTimeAsync(2_900)
  expect(bot()).toHaveAttribute('aria-busy', 'true')
  await vi.advanceTimersByTimeAsync(200)
  await waitFor(() => expect(bot()).toHaveTextContent('active, No answer from the server.'))
})

it('sends an action at once also when the browser sees no network, and never later', async () => {
  const pause = vi.fn<() => Promise<void>>().mockRejectedValueOnce(networkError(undefined, true)).mockResolvedValue()
  // The server on this computer can be read all the same.
  onlineManager.setOnline(false)
  renderWithProviders(<Bot read={() => Promise.resolve('active')} pause={pause} />, { queryClient: createQueryClient() })
  await waitFor(() => expect(bot()).toHaveTextContent('active'))
  fireEvent.click(bot())
  await waitFor(() => expect(bot()).toHaveTextContent('active, No answer from the server.'))
  onlineManager.setOnline(true)
  await new Promise((resolve) => setTimeout(resolve, 50))
  expect(pause).toHaveBeenCalledTimes(1)
})
