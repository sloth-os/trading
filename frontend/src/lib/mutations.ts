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
  // Without `onError` the component shows the error of the mutation itself.
  void answer.then(onSuccess, onError ?? (() => {}))
}
