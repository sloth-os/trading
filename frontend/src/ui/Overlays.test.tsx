import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState, type FormEvent, type ReactNode } from 'react'
import { expect, it, vi } from 'vitest'

import { renderWithProviders } from '@/test/render'

import { Button } from './Button'
import { Checkbox } from './Choice'
import { Input, Select, Textarea } from './Input'
import { ConfirmDialog, Dialog, DropdownMenu, useConfirm } from './Overlays'
import { Pagination } from './Table'

function Page() {
  const [open, setOpen] = useState<'form' | 'secret' | null>(null)
  const confirm = useConfirm()
  return (
    <>
      <Button onClick={() => setOpen('form')}>New token</Button>
      <DropdownMenu
        trigger={<Button>Actions</Button>}
        items={[
          { label: 'Edit', onSelect: () => setOpen('form') },
          { label: 'Delete', onSelect: () => void confirm({ title: 'Delete it?' }) },
        ]}
      />
      {open === 'form' ? (
        <Dialog open onOpenChange={() => setOpen(null)} title="Form" footer={<Button onClick={() => setOpen('secret')}>Create</Button>}>
          <Input aria-label="Name" autoFocus />
        </Dialog>
      ) : null}
      {open === 'secret' ? (
        <Dialog open onOpenChange={() => setOpen(null)} title="Secret">
          Copy it
        </Dialog>
      ) : null}
    </>
  )
}

it('gives the focus back to the control a dialog was opened from', async () => {
  renderWithProviders(<Page />)
  const user = userEvent.setup()
  const create = screen.getByRole('button', { name: 'New token' })
  create.focus()
  await user.keyboard('{Enter}')
  expect(await screen.findByLabelText('Name')).toHaveFocus()
  await user.keyboard('{Escape}')
  await waitFor(() => expect(create).toHaveFocus())

  // One dialog follows the other: the way back leads to the page, not to the button that is gone.
  await user.keyboard('{Enter}')
  await user.click(await screen.findByRole('button', { name: 'Create' }))
  await screen.findByRole('dialog', { name: 'Secret' })
  await user.keyboard('{Escape}')
  await waitFor(() => expect(create).toHaveFocus())
})

it('leads to the page when the control a dialog was opened from takes no focus any more', async () => {
  function Bot() {
    const [state, setState] = useState<'running' | 'asked' | 'stopped'>('running')
    return (
      <main id="main" tabIndex={-1}>
        <Button disabled={state === 'stopped'} onClick={() => setState('asked')}>
          Stop
        </Button>
        <ConfirmDialog open={state === 'asked'} onOpenChange={() => {}} title="Stop the bot?" confirmLabel="Yes" onConfirm={() => setState('stopped')} />
      </main>
    )
  }
  renderWithProviders(<Bot />)
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: 'Stop' }))
  await user.click(await screen.findByRole('button', { name: 'Yes' }))
  await waitFor(() => expect(screen.getByRole('main')).toHaveFocus())
})

it('gives the focus back to the button of the menu a dialog was opened from', async () => {
  renderWithProviders(<Page />)
  const user = userEvent.setup()
  const actions = screen.getByRole('button', { name: 'Actions' })
  for (const [item, role] of [['Edit', 'dialog'], ['Delete', 'alertdialog']] as const) {
    actions.focus()
    await user.keyboard('{Enter}')
    await user.click(await screen.findByRole('menuitem', { name: item }))
    await screen.findByRole(role)
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole(role)).not.toBeInTheDocument())
    await waitFor(() => expect(actions).toHaveFocus())
  }
})

/** A dialog that opens from a button and from a menu. */
function openFrom(how: 'button' | 'menu', dialog: (close: () => void) => ReactNode) {
  function Opener() {
    const [open, setOpen] = useState(false)
    return (
      <>
        <Button onClick={() => setOpen(true)}>Open</Button>
        <DropdownMenu trigger={<Button>Actions</Button>} items={[{ label: 'Open it', onSelect: () => setOpen(true) }]} />
        {open ? dialog(() => setOpen(false)) : null}
      </>
    )
  }
  renderWithProviders(<Opener />)
  const user = userEvent.setup()
  const start = async () => {
    screen.getByRole('button', { name: how === 'button' ? 'Open' : 'Actions' }).focus()
    await user.keyboard('{Enter}')
    if (how === 'menu') await user.keyboard('{Enter}')
    return within(await screen.findByRole('dialog'))
  }
  return { user, start }
}

it.each(['button', 'menu'] as const)('starts in the field that is marked for it when a dialog is opened from a %s', async (how) => {
  const { user, start } = openFrom(how, (close) => (
    <Dialog open onOpenChange={close} title="Deposit">
      <Input aria-label="Note" />
      <Input aria-label="Amount" autoFocus />
    </Dialog>
  ))
  const dialog = await start()
  await waitFor(() => expect(dialog.getByLabelText('Amount')).toHaveFocus())
  await user.keyboard('500 units')
  expect(dialog.getByLabelText('Amount')).toHaveValue('500 units')
})

it.each(['button', 'menu'] as const)('starts in the first field that can be filled in when none is marked and a dialog is opened from a %s', async (how) => {
  const { user, start } = openFrom(how, (close) => (
    <Dialog open onOpenChange={close} title="Settings">
      <Checkbox checked={false} onCheckedChange={() => {}} label="Public" />
      <Select aria-label="World" value="" onValueChange={() => {}} options={[]} disabled />
      <Input aria-label="Name" defaultValue="Practice" />
    </Dialog>
  ))
  const dialog = await start()
  await waitFor(() => expect(dialog.getByLabelText('Name')).toHaveFocus())
  // What is there is selected: typing replaces it.
  await user.keyboard('Momentum')
  expect(dialog.getByLabelText('Name')).toHaveValue('Momentum')
})

it('does not let the first key replace a text of several lines', async () => {
  const { user, start } = openFrom('button', (close) => (
    <Dialog open onOpenChange={close} title="Description">
      <Textarea aria-label="Description" defaultValue="Buys strength." />
    </Dialog>
  ))
  const field = (await start()).getByLabelText<HTMLTextAreaElement>('Description')
  await waitFor(() => expect(field).toHaveFocus())
  await user.keyboard('x')
  expect(field.value).toContain('Buys strength.')
})

it('starts on a button when a dialog only shows a list', async () => {
  const { start } = openFrom('menu', (close) => (
    <Dialog open onOpenChange={close} title="Uses">
      <Pagination hasPrevious={false} hasNext={false} onPrevious={() => {}} onNext={() => {}} pageSize={25} onPageSizeChange={() => {}} />
    </Dialog>
  ))
  const dialog = await start()
  await waitFor(() => expect(dialog.getByRole('button', { name: 'Close' })).toHaveFocus())
})

it('keeps what is shown only once when Enter is pressed again', async () => {
  const { user, start } = openFrom('menu', (close) => (
    <Dialog open modalOnly onOpenChange={close} title="Your token" footer={<Button onClick={close}>I have copied it</Button>}>
      sq_123
    </Dialog>
  ))
  await start()
  await waitFor(() => expect(screen.getByRole('dialog')).toHaveFocus())
  await user.keyboard('{Enter} ')
  expect(screen.getByRole('dialog')).toHaveTextContent('sq_123')
})

it('lets a confirmation with a field be typed and confirmed with the keyboard alone', async () => {
  const [confirmed, outer] = [vi.fn(), vi.fn((event: FormEvent) => event.preventDefault())]
  function Question() {
    const [password, setPassword] = useState('')
    return (
      <form onSubmit={outer}>
        <ConfirmDialog open onOpenChange={() => {}} title="Reset?" confirmDisabled={!password} onConfirm={() => confirmed(password)}>
          <input aria-label="Your password" type="password" value={password} onChange={(event) => setPassword(event.target.value)} />
        </ConfirmDialog>
      </form>
    )
  }
  renderWithProviders(<Question />)
  const user = userEvent.setup()
  const dialog = await screen.findByRole('alertdialog')
  await waitFor(() => expect(within(dialog).getByLabelText('Your password')).toHaveFocus())
  await user.keyboard('secret{Enter}')
  await waitFor(() => expect(confirmed).toHaveBeenCalledExactlyOnceWith('secret'))
  expect(outer).not.toHaveBeenCalled()
})
