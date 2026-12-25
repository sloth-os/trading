import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'

import { mockApi } from '@/features/trade/testing'
import { renderRoutes } from '@/test/render'

import { BotsPage } from './BotsPage'
import type { Deployment } from './types'

afterEach(() => vi.unstubAllGlobals())

const makeBot = (id: number, overrides: Partial<Deployment> = {}): Deployment => ({
  id,
  name: `Bot ${id}`,
  account_id: 12,
  strategy_id: 3,
  strategy_version: 2,
  spec: { name: 'Dip buyer', universe: ['SYN-ALFA', 'SYN-BYTE', 'SYN-WATT'] },
  params: {},
  symbols: [],
  status: 'active',
  last_run_ts: null,
  consecutive_failures: 0,
  error: '',
  created_at: '2026-03-01T09:00:00Z',
  updated_at: '2026-03-01T09:00:00Z',
  ...overrides,
})

/** 28 bots, 25 to a page; the last one is the only one that is paused. */
const bots = Array.from({ length: 28 }, (_, index) => makeBot(28 - index, { status: index === 27 ? 'paused' : 'stopped' }))

function openList(list: Deployment[] = bots) {
  const calls = mockApi((call) => {
    if (call.path === '/accounts') return { body: { items: [], next_cursor: null } }
    if (call.path !== '/deployments') return undefined
    const status = call.query.get('status')
    const found = list.filter((bot) => status === null || bot.status === status)
    const from = Number(call.query.get('cursor') ?? 0)
    const next = from + Number(call.query.get('limit'))
    return { body: { items: found.slice(from, next), next_cursor: next < found.length ? String(next) : null } }
  })
  renderRoutes([{ path: '/bots', element: <BotsPage /> }], { path: '/bots' })
  return calls
}

const names = async () => within(await screen.findByRole('table', { name: 'Bots' })).findAllByRole('link', { name: /^Bot \d+$/ })

it('leads to every bot, also when there are more than fit on one page', async () => {
  openList()
  await waitFor(async () => expect(await names()).toHaveLength(25))
  expect(screen.queryByRole('link', { name: 'Bot 1' })).not.toBeInTheDocument()
  await userEvent.setup().click(screen.getByRole('button', { name: 'Next' }))
  expect(await screen.findByRole('link', { name: 'Bot 1' })).toHaveAttribute('href', '/bots/1')
  expect(await names()).toHaveLength(3)
})

it('shows the bots of one status, from the first page on', async () => {
  openList()
  const user = userEvent.setup()
  await waitFor(async () => expect(await names()).toHaveLength(25))
  await user.click(screen.getByRole('button', { name: 'Next' }))
  await screen.findByRole('link', { name: 'Bot 1' })
  await user.selectOptions(screen.getByRole('combobox', { name: 'Filter by status' }), 'Paused')
  await waitFor(async () => expect((await names()).map((link) => link.textContent)).toEqual(['Bot 1']))
  await user.selectOptions(screen.getByRole('combobox', { name: 'Filter by status' }), 'Error')
  expect(await screen.findByText('No bot has this status')).toBeInTheDocument()
})

it('counts the symbols of the strategy for a bot without symbols of its own', async () => {
  openList([makeBot(1), makeBot(2, { symbols: ['SYN-ALFA'] })])
  const table = await screen.findByRole('table', { name: 'Bots' })
  expect(await within(table).findByTitle('SYN-ALFA, SYN-BYTE, SYN-WATT')).toHaveTextContent(/^3$/)
  expect(within(table).getByTitle('SYN-ALFA')).toHaveTextContent(/^1$/)
})

it('leads to the version of the strategy that the bot runs', async () => {
  openList([makeBot(1)])
  expect(await screen.findByRole('link', { name: 'Dip buyer v2' })).toHaveAttribute('href', '/strategies/3?version=2')
})

it('shows what became of a bot when the answer to "Pause" is lost', async () => {
  const bot = makeBot(1)
  mockApi((call) => {
    if (call.method === 'PATCH') {
      bot.status = 'paused'
      return Promise.reject(new TypeError('Failed to fetch'))
    }
    return { body: { items: call.path === '/deployments' ? [bot] : [], next_cursor: null } }
  })
  renderRoutes([{ path: '/bots', element: <BotsPage /> }], { path: '/bots' })
  const user = userEvent.setup()
  const menu = await screen.findByRole('button', { name: 'Actions: Bot 1' })
  await user.click(menu)
  await user.click(await screen.findByRole('menuitem', { name: 'Pause' }))
  expect(await screen.findByText('No answer from the server')).toBeInTheDocument()
  expect(screen.queryByText(/could not/i)).not.toBeInTheDocument()
  expect(screen.getByRole('row', { name: /Bot 1/ })).toHaveTextContent('Paused')
})
