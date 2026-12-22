import { screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { mockApi } from '@/features/trade/testing'
import { createTestQueryClient, renderWithProviders } from '@/test/render'

import { DataModeBadges } from './DataModeBadges'

afterEach(() => vi.unstubAllGlobals())

const demo = { id: 1, name: 'Demo model (not an LLM)', enabled: true, system: true, demo: true, is_default: false }
const own = { id: 2, name: 'My endpoint', enabled: true, system: false, demo: false, is_default: true }

describe('DataModeBadges', () => {
  it.each([
    { providers: [demo], labels: ['Synthetic data', 'Demo AI'] },
    { providers: [demo, own], labels: ['Synthetic data'] },
  ])('says that a demo model answers only while it does (%#)', async ({ providers, labels }) => {
    mockApi((call) => {
      if (call.path === '/meta') return { body: { data_mode: 'synthetic', features: { demo_llm: true } } }
      if (call.path === '/llm/providers') return { body: providers }
      return undefined
    })
    const queryClient = createTestQueryClient()
    renderWithProviders(<DataModeBadges />, { queryClient })
    await screen.findByText('Synthetic data')
    await vi.waitFor(() => expect(queryClient.isFetching()).toBe(0))
    expect(screen.getAllByRole('listitem').map((item) => item.textContent)).toEqual(labels)
  })
})
