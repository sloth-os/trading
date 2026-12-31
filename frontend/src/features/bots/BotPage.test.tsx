import { act, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { apiError, mockApi } from '@/features/trade/testing'
import { eventStream } from '@/lib/stream/eventStream'
import { createTestQueryClient, renderRoutes } from '@/test/render'

import { deploymentKeys, registerBotStreamRules } from './api'
import { BotPage } from './BotPage'
import { BotsPage } from './BotsPage'
import type { Deployment, DeploymentRun } from './types'

afterEach(() => {
  eventStream.stop()
  vi.unstubAllGlobals()
})

const bot: Deployment = {
  id: 5,
  name: 'Dip bot',
  account_id: 12,
  strategy_id: 3,
  strategy_version: 2,
  spec: { name: 'Dip buyer', universe: ['SYN-ALFA'] },
  params: {},
  symbols: [],
  status: 'active',
  last_run_ts: '2022-02-15T00:00:00Z',
  consecutive_failures: 0,
  error: '',
  created_at: '2026-03-01T09:00:00Z',
  updated_at: '2026-03-01T09:00:00Z',
}

const run: DeploymentRun = { id: 9, deployment_id: 5, world_ts: '2022-02-15T00:00:00Z', started_at: '2026-03-02T09:00:00Z', finished_at: '2026-03-02T09:00:01Z', status: 'done', signals: {}, order_ids: [], log: '' }

const open = (path: string) => {
  mockApi((call) => {
    if (call.path === '/deployments/5') return { body: bot }
    if (call.path === '/deployments/5/runs') return { body: { items: [run], next_cursor: null } }
    if (call.path === '/deployments') return { body: { items: [bot], next_cursor: null } }
    if (call.path === '/accounts') return { body: [] }
    return undefined
  })
  // The key of a daily bar is midnight UTC: west of it, that instant belongs to the previous day.
  renderRoutes(
    [
      { path: '/bots', element: <BotsPage /> },
      { path: '/bots/:botId', element: <BotPage /> },
    ],
    { path, preferences: { timeZone: 'America/New_York' } },
  )
}

it('names the evaluated bar by its session in every time zone', async () => {
  open('/bots/5')
  const log = await screen.findByRole('table', { name: 'Run log' })
  expect(await within(log).findByText('Feb 15, 2022')).toBeInTheDocument()
  expect(screen.getAllByText('Feb 15, 2022')).toHaveLength(3)
  expect(screen.queryByText(/Feb 14, 2022/)).not.toBeInTheDocument()
})

it('names the last evaluated bar by its session in the list of bots', async () => {
  open('/bots')
  const list = await screen.findByRole('table', { name: 'Bots' })
  expect(await within(list).findByText('Feb 15, 2022')).toBeInTheDocument()
})

it('leads to the version it runs and to the orders of its own account, whichever account is selected', async () => {
  mockApi((call) => {
    if (call.path === '/deployments/5') return { body: bot }
    if (call.path === '/deployments/5/runs') return { body: { items: [{ ...run, order_ids: [41, 42] }], next_cursor: null } }
    if (call.path === '/accounts') return { body: [] }
    return undefined
  })
  renderRoutes([{ path: '/bots/:botId', element: <BotPage /> }], { path: '/bots/5' })
  expect(await screen.findByRole('link', { name: 'Open strategy (version 2)' })).toHaveAttribute('href', '/strategies/3?version=2')
  await userEvent.setup().click(await screen.findByRole('button', { name: /No rule fired/ }))
  expect(screen.getByText('#41, #42')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: /account’s orders/ })).toHaveAttribute('href', '/simulator/accounts/12?tab=orders')
})

it('follows what is done to the bot elsewhere, and says when it was deleted with its account', async () => {
  let stored: Deployment | null = bot
  mockApi((call) => {
    if (call.path === '/deployments/5') return stored ? { body: stored } : apiError(404, 'deployment_not_found', 'Bot not found.')
    if (call.path === '/deployments/5/runs') return { body: { items: [run], next_cursor: null } }
    if (call.path === '/accounts') return { body: [] }
    return undefined
  })
  class SilentSource {
    readyState = 1
    onopen = null
    onerror = null
    addEventListener(): void {}
    close(): void {}
  }
  vi.stubGlobal('EventSource', SilentSource)
  const queryClient = createTestQueryClient()
  registerBotStreamRules()
  eventStream.start(queryClient)
  renderRoutes([{ path: '/bots/:botId', element: <BotPage /> }], { path: '/bots/5', queryClient })
  await screen.findByRole('button', { name: 'Pause' })
  stored = { ...bot, status: 'paused' }
  eventStream.dispatch('account', { account_id: 12, listed: true })
  expect(await screen.findByRole('button', { name: 'Resume' })).toBeInTheDocument()
  stored = null
  eventStream.dispatch('account', { account_id: 12, listed: true })
  expect(await screen.findByText('This bot does not exist')).toBeInTheDocument()
})

it('says in words why an order was refused, also for runs that were stored with the code only', async () => {
  const rejections = [
    { symbol: 'SYN-ALFA', side: 'sell', reason: 'insufficient_position', message: 'The account does not hold enough to sell and cannot go short.' },
    { symbol: 'SYN-BYTE', side: 'sell', reason: 'not_shortable' },
    { symbol: 'SYN-CORE', side: 'buy', reason: 'provider_unavailable' },
  ]
  mockApi((call) => {
    if (call.path === '/deployments/5') return { body: bot }
    if (call.path === '/deployments/5/runs') return { body: { items: [{ ...run, signals: { rejections } }], next_cursor: null } }
    if (call.path === '/accounts') return { body: [] }
    return undefined
  })
  renderRoutes([{ path: '/bots/:botId', element: <BotPage /> }], { path: '/bots/5' })
  const refused = (await screen.findByText('3 orders were refused')).closest('[role="status"]') as HTMLElement
  expect(within(refused).getAllByRole('listitem').map((item) => item.textContent)).toEqual([
    'SYN-ALFA sell: The account does not hold enough to sell and cannot go short.',
    'SYN-BYTE sell: This instrument cannot be sold short. You can sell what the account holds and other sell orders do not cover yet.',
    'SYN-CORE buy: provider unavailable',
  ])
})

it('stops a bot under a name that leaves the way back open', async () => {
  open('/bots/5')
  await userEvent.setup().click(await screen.findByRole('button', { name: 'More actions' }))
  expect((await screen.findAllByRole('menuitem')).map((item) => item.textContent)).toContain('Stop')
})

it('starts anew when the address changes to another bot', async () => {
  let answer = () => {}
  const loaded = new Promise<void>((resolve) => (answer = resolve))
  const calls = mockApi(async (call) => {
    if (call.path === '/deployments/5') return { body: bot }
    if (call.path === '/deployments/5/runs') return { body: { items: [{ ...run, log: 'first bot' }], next_cursor: 'older-of-5' } }
    if (call.path === '/deployments/6') return { body: { ...bot, id: 6, name: 'Other bot' } }
    if (call.path === '/deployments/6/runs') {
      await loaded
      return { body: { items: [], next_cursor: null } }
    }
    if (call.path === '/accounts') return { body: [] }
    return undefined
  })
  const queryClient = createTestQueryClient()
  queryClient.setQueryData(deploymentKeys.detail(6), { ...bot, id: 6, name: 'Other bot' })
  const { router } = renderRoutes([{ path: '/bots/:botId', element: <BotPage /> }], { path: '/bots/5', queryClient, preferences: { timeZone: 'America/New_York' } })
  await screen.findAllByText('Feb 15, 2022')
  await userEvent.setup().click(screen.getByRole('button', { name: 'Next' }))
  await screen.findByText('Page 2 · 1 row')
  // A notification links to the other bot.
  await act(() => router.navigate('/bots/6'))
  expect(await screen.findByRole('heading', { level: 1, name: /Other bot/ })).toBeInTheDocument()
  expect(within(screen.getByRole('table', { name: 'Run log' })).queryByText('Feb 15, 2022')).not.toBeInTheDocument()
  await act(async () => answer())
  expect(await screen.findByText('No runs yet')).toBeInTheDocument()
  expect(calls.filter((call) => call.path === '/deployments/6/runs').map((call) => call.query.get('cursor'))).toEqual([null])
})
