import { useState } from 'react'
import { useNavigate } from 'react-router'

import { ApiError } from '@/lib/api/errors'
import { useSession, useUser } from '@/lib/session'
import { Button, Card, ConfirmDialog, Field, Input, useToast } from '@/ui'

/** The danger zone: deleting the account needs the password and the user name typed out. */
export function AccountSection() {
  const user = useUser()
  const { deleteAccount } = useSession()
  const navigate = useNavigate()
  const toast = useToast()
  const [open, setOpen] = useState(false)
  const [password, setPassword] = useState('')
  const [typed, setTyped] = useState('')
  const [passwordError, setPasswordError] = useState<string | undefined>()

  const setDialog = (next: boolean) => {
    setOpen(next)
    if (!next) {
      setPassword('')
      setTyped('')
      setPasswordError(undefined)
    }
  }

  const onConfirm = async () => {
    setPasswordError(undefined)
    try {
      await deleteAccount(password)
    } catch (error) {
      if (error instanceof ApiError && error.code === 'invalid_credentials') {
        setPasswordError('That is not your password.')
        // Keep the dialog open without the generic error text: the field explains it.
        throw new Error('Check your password and try again.', { cause: error })
      }
      throw error
    }
    toast.success('Your account was deleted')
    navigate('/sign-in', { replace: true })
  }

  return (
    <Card title="Delete account" description="Removes your profile, paper accounts, orders, strategies, backtests, conversations, model providers and API tokens from this server.">
      <p className="mb-3 max-w-prose text-sm text-muted">This cannot be undone. The log of the administrators keeps your user name with the time and the network address of the deletion.</p>
      <Button variant="danger" onClick={() => setDialog(true)}>
        Delete my account
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setDialog}
        tone="danger"
        title="Delete your account?"
        description="Everything that belongs to you on this server is removed permanently."
        confirmLabel="Delete account"
        confirmDisabled={!password || typed.trim().toLowerCase() !== user.username}
        onConfirm={onConfirm}
      >
        <div className="flex flex-col gap-3">
          <Field label="Password" error={passwordError} required>
            <Input name="password" type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} />
          </Field>
          <Field label={`Type your user name (${user.username}) to confirm`} required>
            <Input name="confirm_username" autoComplete="off" autoCapitalize="none" spellCheck={false} value={typed} onChange={(event) => setTyped(event.target.value)} />
          </Field>
        </div>
      </ConfirmDialog>
    </Card>
  )
}
