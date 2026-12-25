/** Asking a signed-in user for the password once more, before something that outlasts the session. */
import { useState } from 'react'

import { ApiError } from '@/lib/api/errors'
import { ConfirmDialog, Field, Input } from '@/ui'

/** What the password field says about a refused request; `null` when the failure is about something else. */
export function passwordProblem(error: unknown): string | null {
  if (!(error instanceof ApiError)) return null
  if (error.code === 'invalid_credentials') return 'That is not your password.'
  return error.isValidation ? (error.fieldErrors.current_password ?? null) : null
}

export interface PasswordAgainFieldProps {
  /** Why it is asked, in a few words. */
  reason: string
  value: string
  onChange: (value: string) => void
  error?: string | null
}

export function PasswordAgainField({ reason, value, onChange, error }: PasswordAgainFieldProps) {
  return (
    <Field label="Your password" error={error} hint={reason} required>
      <Input name="current_password" type="password" autoComplete="current-password" value={value} onChange={(event) => onChange(event.target.value)} />
    </Field>
  )
}

export interface ConfirmWithPasswordProps {
  title: string
  description: string
  confirmLabel: string
  reason: string
  /** What may have happened, and where to look, when nobody knows whether it was done. */
  unsure?: string
  /** Rejects when the server refuses; the dialog then stays open and says why. */
  onConfirm: (password: string) => Promise<void>
  onClose: () => void
}

/** A confirmation that needs the password of the person who confirms. Mount it to open it. */
export function ConfirmWithPassword({ title, description, confirmLabel, reason, unsure, onConfirm, onClose }: ConfirmWithPasswordProps) {
  const [password, setPassword] = useState('')
  const [problem, setProblem] = useState<string | null>(null)
  const confirm = async () => {
    setProblem(null)
    try {
      await onConfirm(password)
    } catch (error) {
      const refused = passwordProblem(error)
      if (refused === null) throw error
      setProblem(refused)
      // The field says what is wrong; the dialog needs an error to stay open.
      throw new Error('Check your password and try again.', { cause: error })
    }
  }
  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      tone="danger"
      title={title}
      description={description}
      confirmLabel={confirmLabel}
      confirmDisabled={!password}
      unsure={unsure}
      onConfirm={confirm}
    >
      <PasswordAgainField reason={reason} value={password} onChange={setPassword} error={problem} />
    </ConfirmDialog>
  )
}
