import { useMutation } from '@tanstack/react-query'
import { fireEvent, screen } from '@testing-library/react'
import { useState } from 'react'
import { expect, it, vi } from 'vitest'

import { renderWithProviders } from '@/test/render'
import { useToast } from '@/ui'

import { announce } from './mutations'

function Row({ request, leave }: { request: () => Promise<string>; leave: () => void }) {
  const remove = useMutation({ mutationFn: request })
  const toast = useToast()
  const start = () => announce(remove.mutateAsync(undefined, { onSuccess: leave }), { onSuccess: () => toast.success('Deleted'), onError: (error) => toast.error('Could not delete', error) })
  return <button onClick={start}>Delete</button>
}

function Page({ request, leave }: { request: () => Promise<string>; leave: () => void }) {
  const [open, setOpen] = useState(true)
  return (
    <>
      <button onClick={() => setOpen(false)}>Leave</button>
      {open ? <Row request={request} leave={leave} /> : null}
    </>
  )
}

it.each([
  { outcome: 'success', settle: () => Promise.resolve('ok'), notice: 'Deleted' },
  { outcome: 'failure', settle: () => Promise.reject(new Error('offline')), notice: 'Could not delete' },
])('tells the $outcome of an action whose component is gone, without doing what belonged to the component', async ({ settle, notice }) => {
  let answer = () => {}
  const leave = vi.fn()
  renderWithProviders(<Page request={() => new Promise<void>((resolve) => (answer = resolve)).then(settle)} leave={leave} />)
  fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
  await new Promise((resolve) => setTimeout(resolve, 0))
  fireEvent.click(screen.getByRole('button', { name: 'Leave' }))
  answer()
  expect(await screen.findByText(notice)).toBeInTheDocument()
  expect(leave).not.toHaveBeenCalled()
})
