import { useCallback, useEffect, useRef } from 'react'

/**
 * Say how a mutation ended, wherever the user is by then:
 *
 *   announce(remove.mutateAsync(id, { onSuccess: () => navigate('/bots') }), {
 *     onSuccess: () => toast.success('Bot deleted'),
 *     onError: (error) => toast.error('Could not delete the bot', error),
 *   })
 *
 * The library drops the callbacks given to `mutate` when their component is gone, or has started another
 * mutation, before the answer arrives. That is right for what belongs to the component (navigate, close a dialog,
 * clear a form) and wrong for a notice: an action that failed would fail in silence.
 */
export function announce<T>(answer: Promise<T>, { onSuccess, onError }: { onSuccess?: (result: T) => void; onError?: (error: unknown) => void }): void {
  // Without `onError` the component shows the error of the mutation itself (see `useWhenGone`).
  void answer.then(onSuccess, onError ?? (() => {}))
}

/**
 * For a form that shows its failure beside its fields: the notice for when the form is gone before the answer.
 * `shown` is the open state of a dialog that stays mounted while it is closed.
 *
 *   announce(save.mutateAsync(body), { onError: whenGone((error) => toast.error('Could not save the bot', error)) })
 */
export function useWhenGone(shown = true): <T>(notice: (value: T) => void) => (value: T) => void {
  const gone = useRef(!shown)
  useEffect(() => {
    gone.current = !shown
    return () => {
      gone.current = true
    }
  }, [shown])
  return useCallback(
    (notice) => (value) => {
      if (gone.current) notice(value)
    },
    [],
  )
}
