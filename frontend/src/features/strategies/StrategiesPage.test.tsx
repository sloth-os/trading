import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { renderRoutes } from '@/test/render'

import { mockApi } from '../trade/testing'
import { STARTER_SPEC } from './spec'
import { StrategiesPage } from './StrategiesPage'

afterEach(() => vi.unstubAllGlobals())

it.each([
  { what: 'a template is used', path: '/?tab=templates', press: ['Use template Two averages'] },
  { what: 'a shared strategy is forked', path: '/?tab=gallery', press: ['Actions: Trend', 'Fork into my library'] },
])('leads to the list when nobody knows whether a strategy was created: $what', async ({ path, press }) => {
  const calls = mockApi((call) => {
    if (call.method === 'POST') return Promise.reject(new TypeError('Failed to fetch'))
    if (call.path === '/quant/templates') return { body: [{ key: 'averages', title: 'Two averages', category: 'trend', summary: 'Follows the trend.', spec: STARTER_SPEC }] }
    if (call.path === '/strategies/public') return { body: { items: [{ id: 8, name: 'Trend', description: '', author: 'ada', version: 1, spec: STARTER_SPEC, updated_at: '2026-03-01T09:00:00Z' }], next_cursor: null } }
    return { body: { items: [], next_cursor: null } }
  })
  renderRoutes([{ path: '/', element: <StrategiesPage /> }], { path })
  const user = userEvent.setup()
  for (const name of press) await user.click(await screen.findByRole(name.startsWith('Fork') ? 'menuitem' : 'button', { name }))
  expect(await screen.findByText('The strategy may have been created. Look at the list of your strategies before you create it again.')).toBeVisible()
  expect(calls.filter((call) => call.method === 'POST')).toHaveLength(1)
})
