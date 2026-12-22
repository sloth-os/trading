import { useMutation } from '@tanstack/react-query'
import { fireEvent, screen } from '@testing-library/react'
import { useState } from 'react'
import { expect, it, vi } from 'vitest'

import { renderWithProviders } from '@/test/render'
import { useToast } from '@/ui'

import { announce, useWhenGone } from './mutations'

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

function Form({ shown, answer }: { shown: boolean; answer: Promise<void> }) {
  const toast = useToast()
  const whenGone = useWhenGone(shown)
  return <button onClick={() => announce(answer, { onError: whenGone((error) => toast.error('Could not save', error)) })}>Save</button>
}

it('shows the failure of a form as a notice only when the form is not on screen any more', async () => {
  let fail = () => {}
  const answer = new Promise<void>((_, reject) => (fail = () => reject(new Error('offline'))))
  const refused = Promise.reject(new Error('refused'))
  refused.catch(() => {})
  function Host() {
    const [shown, setShown] = useState(true)
    return (
      <>
        <button onClick={() => setShown(false)}>Close</button>
        <Form shown answer={refused} />
        <Form shown={shown} answer={answer} />
      </>
    )
  }
  renderWithProviders(<Host />)
  for (const button of screen.getAllByRole('button', { name: 'Save' })) fireEvent.click(button)
  fireEvent.click(screen.getByRole('button', { name: 'Close' }))
  fail()
  expect(await screen.findByText('Could not save')).toBeInTheDocument()
  expect(screen.getAllByText('Could not save')).toHaveLength(1)
})
