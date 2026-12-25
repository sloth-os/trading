import { ApiError, NO_ANSWER, UNREACHABLE } from '@/lib/api/errors'

export interface FormFailure {
  /** About the form as a whole. */
  message: string
  /** `warning` for "wait and retry" situations (lockout, rate limit), `danger` otherwise. */
  tone: 'danger' | 'warning'
  title?: string
  /** Messages for single fields, keyed by field name. */
  fields: Record<string, string>
  /** Seconds until another attempt makes sense. */
  retryAfter: number | null
}

/** The rules a new password is checked against, for the hint below its field. */
export function newPasswordHint(minLength: number): string {
  return `At least ${minLength} characters. Common passwords and variants of your name are refused.`
}

export const PASSWORD_MAY_BE_CHANGED = `${NO_ANSWER.title}. The new password may count already: if the old one is refused, use the new one.`

/**
 * Turn a failed sign-in or registration into what the form shows. `unsure` is for a request without an answer that may
 * have been carried out all the same; without it, trying again does no harm.
 */
export function describeAuthError(error: unknown, unsure = UNREACHABLE): FormFailure {
  if (!(error instanceof ApiError)) {
    return { message: 'Something went wrong. Try again.', tone: 'danger', fields: {}, retryAfter: null }
  }
  if (error.maybeDone) return { message: unsure, tone: 'danger', fields: {}, retryAfter: null }
  if (error.code === 'account_locked') {
    // No countdown: the pause concerns this account only, another user can sign in here meanwhile.
    return { title: 'Signing in is paused', message: error.message, tone: 'warning', fields: {}, retryAfter: null }
  }
  if (error.code === 'temporary_password_expired') {
    return { title: 'Temporary password expired', message: error.message, tone: 'warning', fields: {}, retryAfter: null }
  }
  if (error.isRateLimited) {
    // Without the seconds: the button of the form counts them down, this text stays.
    return { title: 'Too many attempts', message: 'This address sent too many requests. Wait a moment and try again.', tone: 'warning', fields: {}, retryAfter: error.retryAfter }
  }
  if (error.isValidation) {
    const fields = error.fieldErrors
    const known = Object.keys(fields).length > 0
    return { message: known ? 'Check the highlighted fields.' : error.message, tone: 'danger', fields, retryAfter: null }
  }
  if (error.code === 'invalid_invite' || error.code === 'invite_required') {
    return { message: error.message, tone: 'danger', fields: { invite_code: error.message }, retryAfter: null }
  }
  return { message: error.message, tone: 'danger', fields: {}, retryAfter: null }
}
