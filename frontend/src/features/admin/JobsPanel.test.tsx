import { screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { makeUser, renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import type { AdminJob } from './api'
import { JobsPanel } from './JobsPanel'

afterEach(() => vi.unstubAllGlobals())

it('names the user a job belongs to', async () => {
  const job = (id: number, user_id: number | null, username: string | null): AdminJob => ({ id, kind: 'backtest', status: 'done', progress: 1, message: '', ref_type: 'backtest', ref_id: id, result: {}, error: '', cancel_requested: false, created_at: '2026-12-22T10:00:00Z', started_at: null, finished_at: null, attempts: 1, user_id, username })
  mockApi(() => ({ body: { items: [job(12, 2, 'ben'), job(11, null, null)], next_cursor: null } }))
  renderRoutes([{ path: '/', element: <JobsPanel /> }], { session: { user: makeUser({ role: 'admin' }) } })
  expect((await screen.findByText('#12')).closest('tr')).toHaveTextContent('ben (user 2)')
  expect(screen.getByText('#11').closest('tr')).toHaveTextContent('System')
})
