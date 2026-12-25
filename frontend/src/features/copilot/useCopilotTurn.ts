/** Runs one copilot turn: posts the message, feeds the stream into the reducer, and can stop it. */
import { useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useReducer, useRef, useState } from 'react'

import { ApiError, networkError } from '@/lib/api/errors'
import { postStream } from '@/lib/stream/postStream'

import { usageKeys } from '../providers/api'
import { strategyKeys } from '../strategies/api'
import { isStored, proposalKeys, threadKeys, type ThreadContext } from './api'
import { IDLE_TURN, reduceTurn, type TurnState } from './stream'

const CUT = 'The connection closed before the answer was complete.'

export interface TurnOptions {
  context: ThreadContext
  /** The provider the page names: the server refuses the message when another one would answer by now. */
  expectedProviderId: number | null
  /** The last message of the conversation before this one. */
  lastSeq: number
  /** Called once the server has the message. */
  onTaken?: () => void
}

export interface CopilotTurn {
  state: TurnState
  /** The thread the turn belongs to and the text the user sent (shown until the history is reloaded). */
  pending: { threadId: number; text: string } | null
  /** True once the history was reloaded after the end of the turn: from then on it can replace the live turn. */
  settled: boolean
  /**
   * Resolves at the end of the turn; with the reason when the message was refused and there was no turn. When nobody knows
   * whether it arrived, the reason is `maybeDone`.
   */
  send: (threadId: number, text: string, options: TurnOptions) => Promise<ApiError | null>
  /** Stop the answer: the request is aborted, which cancels the model call on the server. */
  stop: () => void
  reset: () => void
}

export function useCopilotTurn(): CopilotTurn {
  const queryClient = useQueryClient()
  const [state, dispatch] = useReducer(reduceTurn, IDLE_TURN)
  const controller = useRef<AbortController | null>(null)
  const pending = useRef<{ threadId: number; text: string } | null>(null)
  /** Set while the server has not confirmed the message. */
  const taken = useRef<(() => void) | null>(null)
  const [settled, setSettled] = useState(false)

  const send = useCallback(
    async (threadId: number, text: string, { context, expectedProviderId, lastSeq, onTaken }: TurnOptions) => {
      controller.current?.abort()
      const abort = new AbortController()
      controller.current = abort
      pending.current = { threadId, text }
      const confirm = () => {
        if (taken.current !== confirm) return
        taken.current = null
        onTaken?.()
      }
      taken.current = confirm
      setSettled(false)
      dispatch({ type: 'begin' })
      try {
        for await (const event of postStream(`/chat/threads/${threadId}/messages`, { text, context, expected_provider_id: expectedProviderId }, { signal: abort.signal, changes: true })) {
          if (abort.signal.aborted) break
          confirm()
          dispatch({ type: 'event', event: event.event, data: event.data })
        }
        if (!abort.signal.aborted) confirm()
        // A stream that ends without `message.end` was cut: treat it as stopped, not as an answer.
        dispatch(abort.signal.aborted ? { type: 'cancel' } : { type: 'error', code: 'stream_closed', message: CUT })
      } catch (error) {
        const failure = error instanceof ApiError ? error : new ApiError({ status: 0, code: 'stream_error', message: error instanceof Error ? error.message : 'The answer could not be completed.' })
        // Without any answer the conversation tells whether the message arrived: then it was a turn that was cut.
        const arrived = failure.maybeDone && taken.current === confirm ? await isStored(queryClient, threadId, text, lastSeq) : false
        if (arrived) confirm()
        if (taken.current === confirm) {
          taken.current = null
          controller.current = null
          pending.current = null
          dispatch({ type: 'reset' })
          return failure.maybeDone && arrived === false ? networkError(failure) : failure
        }
        dispatch(abort.signal.aborted ? { type: 'cancel' } : { type: 'error', code: failure.code, message: arrived ? CUT : failure.message })
      }
      if (controller.current === abort) controller.current = null
      // The server stored the turn (also a stopped one, with its completed tool rounds).
      // A load that started during the turn may miss its end, and an invalidation joins a first load that is
      // still running instead of repeating it: cancel it, so that what is loaded now is the finished turn.
      await queryClient.cancelQueries({ queryKey: threadKeys.detail(threadId) })
      await Promise.all([queryClient.invalidateQueries({ queryKey: threadKeys.detail(threadId) }), queryClient.invalidateQueries({ queryKey: threadKeys.lists() })])
      if (pending.current?.threadId === threadId && controller.current === null) setSettled(true)
      void queryClient.invalidateQueries({ queryKey: proposalKeys.all })
      void queryClient.invalidateQueries({ queryKey: usageKeys.all })
      // A tool of the turn may have saved a strategy or a new version of one.
      void queryClient.invalidateQueries({ queryKey: strategyKeys.all })
      return null
    },
    [queryClient],
  )

  const stop = useCallback(() => {
    // A message that is stopped before the first sign of the server may be stored already: its conversation stays.
    taken.current?.()
    controller.current?.abort()
    dispatch({ type: 'cancel' })
  }, [])

  const reset = useCallback(() => {
    taken.current = null
    controller.current?.abort()
    pending.current = null
    dispatch({ type: 'reset' })
  }, [])

  // Leaving the page closes the connection, which cancels the model request on the server.
  useEffect(
    () => () => {
      taken.current = null
      controller.current?.abort()
    },
    [],
  )

  return { state, pending: state.status === 'idle' ? null : pending.current, settled, send, stop, reset }
}
