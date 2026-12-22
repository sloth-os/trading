import { useQuery } from '@tanstack/react-query'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { expect, it } from 'vitest'

import { createTestQueryClient, renderWithProviders } from '@/test/render'

import { RefreshFailed } from './RefreshFailed'

it('says that a refresh failed, keeps the data and tries again on request', async () => {
  let answer = () => Promise.resolve('first')
  function Page() {
    const query = useQuery({ queryKey: ['report'], queryFn: () => answer() })
    const other = useQuery({ queryKey: ['never'], queryFn: () => Promise.reject(new Error('no data yet')) })
    return (
      <>
        <RefreshFailed queries={[query, other]} />
        <p>{query.data ?? 'loading'}</p>
        <p>{other.error ? 'other failed' : 'other loading'}</p>
      </>
    )
  }
  const queryClient = createTestQueryClient()
  renderWithProviders(<Page />, { queryClient })
  expect(await screen.findByText('first')).toBeInTheDocument()
  // A query without data has its own error message on the page.
  expect(await screen.findByText('other failed')).toBeInTheDocument()
  expect(screen.queryByText(/Could not refresh/)).not.toBeInTheDocument()

  answer = () => Promise.reject(new Error('The server is restarting.'))
  await act(() => queryClient.refetchQueries({ queryKey: ['report'] }))
  expect(await screen.findByRole('status')).toHaveTextContent(/Could not refresh\. Shown as of .*\d/)
  expect(screen.getByText('first')).toBeInTheDocument()

  answer = () => Promise.resolve('second')
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(await screen.findByText('second')).toBeInTheDocument()
  await waitFor(() => expect(screen.queryByText(/Could not refresh/)).not.toBeInTheDocument())
})
