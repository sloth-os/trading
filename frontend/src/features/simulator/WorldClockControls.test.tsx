import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { renderWithProviders } from '@/test/render'

import { apiError, makeWorld, mockApi, type MockCall, type MockReply } from '../trade/testing'
import type { World } from '../trade/types'
import { WorldClockControls } from './WorldClockControls'

afterEach(() => vi.unstubAllGlobals())

/** A tiny world server: the clock controls change the world it answers with. */
function worldServer(initial: World, extra?: (call: MockCall, world: World) => MockReply) {
  let world = initial
  const calls = mockApi((call) => {
    const override = extra?.(call, world)
    if (override) return override
    if (call.path === '/worlds/2' && call.method === 'GET') return { body: world }
    if (call.path === '/worlds/2/step') {
      world = { ...world, now_ts: '2024-01-04T21:00:00Z', last_session: '2024-01-04' }
      return { body: { world, steps: (call.body as { steps: number }).steps, finished: false, at_present: false } }
    }
    if (call.path === '/worlds/2/play') {
      world = { ...world, status: 'running', speed: (call.body as { speed: number | null }).speed ?? world.speed }
      return { body: world }
    }
    if (call.path === '/worlds/2/pause') {
      world = { ...world, status: 'paused' }
      return { body: world }
    }
    if (call.path === '/worlds/2/run-to') {
      world = { ...world, status: 'running' }
      return { body: world }
    }
    return undefined
  })
  return calls
}

describe('WorldClockControls', () => {
  it('shows the simulated time and steps the world', async () => {
    const calls = worldServer(makeWorld())
    renderWithProviders(<WorldClockControls worldId={2} />)
    const user = userEvent.setup()
    const region = await screen.findByRole('region', { name: 'Clock of Time machine' })
    expect(region).toHaveTextContent('Jan 3, 2024')
    expect(region).toHaveTextContent('sim')
    expect(region).toHaveTextContent('Paused')

    await user.click(screen.getByRole('button', { name: 'Step 1 day' }))
    await waitFor(() => expect(region).toHaveTextContent('Jan 4, 2024'))
    expect(calls.find((call) => call.path === '/worlds/2/step')?.body).toEqual({ steps: 1 })

    const days = screen.getByLabelText('Number of days to step')
    await user.clear(days)
    await user.type(days, '20')
    await user.click(screen.getByRole('button', { name: 'Step 20 days' }))
    await waitFor(() => expect(calls.filter((call) => call.path === '/worlds/2/step').at(-1)?.body).toEqual({ steps: 20 }))
    await user.clear(days)
    await user.type(days, '999')
    expect(screen.getByRole('button', { name: /^Step\s+days$/ })).toBeDisabled()
  })

  it('plays at the chosen speed, pauses, and locks stepping while playing', async () => {
    const calls = worldServer(makeWorld())
    renderWithProviders(<WorldClockControls worldId={2} />)
    const user = userEvent.setup()
    await screen.findByRole('region', { name: 'Clock of Time machine' })
    await user.selectOptions(screen.getByLabelText('Play speed'), '5')
    await user.click(screen.getByRole('button', { name: 'Play' }))
    const pause = await screen.findByRole('button', { name: 'Pause' })
    expect(calls.find((call) => call.path === '/worlds/2/play')?.body).toEqual({ speed: 5 })
    expect(screen.getByText('Playing')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Step 1 day' })).toBeDisabled()

    await user.click(pause)
    expect(await screen.findByRole('button', { name: 'Play' })).toBeInTheDocument()
    expect(calls.some((call) => call.path === '/worlds/2/pause' && call.method === 'POST')).toBe(true)
    expect(screen.getByRole('button', { name: 'Step 1 day' })).toBeEnabled()
  })

  it('runs to a later date only, and reports a refusal with its code', async () => {
    const calls = worldServer(makeWorld(), (call) => (call.path === '/worlds/2/run-to' ? apiError(409, 'world_busy', 'The world is settling; try again in a moment.') : undefined))
    renderWithProviders(<WorldClockControls worldId={2} />)
    const user = userEvent.setup()
    await screen.findByRole('region', { name: 'Clock of Time machine' })
    const run = screen.getByRole('button', { name: 'Run to date' })
    expect(run).toBeDisabled()
    const date = screen.getByLabelText('Run to date')
    await user.type(date, '2024-01-03')
    expect(run).toBeDisabled()
    await user.clear(date)
    await user.type(date, '2024-03-01')
    expect(run).toBeEnabled()
    await user.click(run)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('The world is settling; try again in a moment.')
    expect(alert).toHaveTextContent('world_busy')
    expect(calls.find((call) => call.path === '/worlds/2/run-to')?.body).toEqual({ date: '2024-03-01' })
  })

  it('does not claim that the clock stood still when the answer to a step is lost, and shows the time of now', async () => {
    const world = makeWorld()
    const calls = worldServer(world, (call) => {
      if (call.path !== '/worlds/2/step') return undefined
      Object.assign(world, { now_ts: '2024-01-04T21:00:00Z', last_session: '2024-01-04' })
      throw new TypeError('Failed to fetch')
    })
    renderWithProviders(<WorldClockControls worldId={2} />)
    const user = userEvent.setup()
    const region = await screen.findByRole('region', { name: 'Clock of Time machine' })
    expect(region).toHaveTextContent('Jan 3, 2024')
    await user.click(screen.getByRole('button', { name: 'Step 1 day' }))
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('No answer from the simulator')
    expect(alert).toHaveTextContent('The clock may have moved. Look at the simulated time above before you try again.')
    expect(region).toHaveTextContent('Jan 4, 2024')
    expect(calls.filter((call) => call.path === '/worlds/2/step')).toHaveLength(1)
  })

  it('has no controls for the live world, a finished world or a world owned by someone else', async () => {
    const liveCalls = worldServer(makeWorld({ kind: 'live', name: 'Live market' }))
    const live = renderWithProviders(<WorldClockControls worldId={2} />)
    await waitFor(() => expect(liveCalls).toHaveLength(1))
    await waitFor(() => expect(live.container.querySelector('.animate-pulse-soft')).toBeNull())
    expect(screen.queryByRole('region', { name: /Clock of/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Play' })).not.toBeInTheDocument()
    live.unmount()

    worldServer(makeWorld({ status: 'finished', end: '2024-01-03' }))
    const finished = renderWithProviders(<WorldClockControls worldId={2} />)
    expect(await screen.findByText(/This world reached its end \(Jan 3, 2024\)\./)).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    // The end is no warning: the badge wears the check mark of something that is complete.
    expect(screen.getByText('Finished')).toHaveClass('text-success')
    finished.unmount()

    worldServer(makeWorld({ status: 'finished', end: '2024-01-03', owned: false, can_control: false, competition_id: 5 }))
    const over = renderWithProviders(<WorldClockControls worldId={2} />)
    expect(await screen.findByText(/The competition is over\./)).toBeInTheDocument()
    expect(screen.queryByText('The organizer of the competition moves this clock.')).not.toBeInTheDocument()
    over.unmount()

    worldServer(makeWorld({ owned: false, can_control: false }))
    renderWithProviders(<WorldClockControls worldId={2} />)
    expect(await screen.findByText('This world is advanced by its owner.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Play' })).not.toBeInTheDocument()
  })

  it('keeps the notice, speed and target date of one world out of the next', async () => {
    const worlds: Record<string, World> = { '/worlds/2': makeWorld(), '/worlds/3': makeWorld({ id: 3, name: 'Second world' }) }
    mockApi((call) => (call.path === '/worlds/2/step' ? apiError(409, 'world_busy', 'The world is busy.') : call.path in worlds ? { body: worlds[call.path] } : undefined))
    function Page() {
      const [worldId, setWorldId] = useState(2)
      return (
        <>
          <button onClick={() => setWorldId(3)}>Other world</button>
          <WorldClockControls worldId={worldId} />
        </>
      )
    }
    renderWithProviders(<Page />)
    const user = userEvent.setup()
    await user.selectOptions(await screen.findByLabelText('Play speed'), '10')
    await user.click(screen.getByRole('button', { name: 'Step 1 day' }))
    expect(await screen.findByText('The clock did not move')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Other world' }))
    expect(await screen.findByRole('region', { name: 'Clock of Second world' })).toBeInTheDocument()
    expect(screen.queryByText('The clock did not move')).not.toBeInTheDocument()
    expect(screen.getByLabelText('Play speed')).toHaveValue('1')
  })
})
