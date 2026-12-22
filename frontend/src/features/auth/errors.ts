import { ApiError } from '@/lib/api/errors'
import { formatDuration } from '@/lib/format'

export interface FormFailure {
  /** Shown above the form. */
  message: string
  /** `warning` for "wait and retry" situations (lockout, rate limit), `danger` otherwise. */
  tone: 'danger' | 'warning'
  title?: string
  /** Messages for single fields, keyed by field name. */
  fields: Record<string, string>
  /** Seconds until another attempt makes sense. */
  retryAfter: number | null
}

/** Turn a failed sign-in or registration into what the form shows. */
export function describeAuthError(error: unknown): FormFailure {
  if (!(error instanceof ApiError)) {
    return { message: 'Something went wrong. Try again.', tone: 'danger', fields: {}, retryAfter: null }
  }
  if (error.code === 'account_locked') {
    return {
      title: 'Account locked',
      message: `${error.message} Wait a while before you try again; more attempts do not unlock it sooner.`,
      tone: 'warning',
      fields: {},
      retryAfter: error.retryAfter,
    }
  }
  if (error.code === 'temporary_password_expired') {
    return { title: 'Temporary password expired', message: error.message, tone: 'warning', fields: {}, retryAfter: null }
  }
  if (error.isRateLimited) {
    const wait = error.retryAfter ? ` Try again in ${formatDuration(error.retryAfter * 1000)}.` : ' Wait a moment and try again.'
    return { title: 'Too many attempts', message: `This address sent too many requests.${wait}`, tone: 'warning', fields: {}, retryAfter: error.retryAfter }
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
