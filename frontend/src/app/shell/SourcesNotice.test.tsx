import { act, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { mockApi } from '@/features/trade/testing'
import { createTestQueryClient, renderWithProviders } from '@/test/render'
import { eventStream } from '@/lib/stream/eventStream'

import { registerCoreInvalidations } from '../providers'
import { SourcesNotice } from './SourcesNotice'

class FakeEventSource {
  addEventListener(): void {}
  close(): void {}
}

afterEach(() => {
  eventStream.stop()
  vi.unstubAllGlobals()
})

it('says in one sentence that the sources do not answer, for as long as that lasts', async () => {
  vi.stubGlobal('EventSource', FakeEventSource)
  let meta = { data_mode: 'live', sources_answering: false }
  mockApi((call) => (call.path === '/meta' ? { body: meta } : undefined))
  const queryClient = createTestQueryClient()
  const off = registerCoreInvalidations()
  eventStream.start(queryClient)
  renderWithProviders(<SourcesNotice />, { queryClient })
  expect(await screen.findByRole('status')).toHaveTextContent(/^The sources of market prices do not answer at the moment/)

  // A change of the prices makes everything on the screen stale.
  meta = { data_mode: 'live', sources_answering: true }
  act(() => eventStream.dispatch('market_mode', { data_mode: 'live' }))
  await waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument())
  off()
})
