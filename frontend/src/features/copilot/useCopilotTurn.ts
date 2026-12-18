/** Runs one copilot turn: posts the message, feeds the stream into the reducer, and can stop it. */
import { useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useReducer, useRef } from 'react'

import { ApiError } from '@/lib/api/errors'
import { postStream } from '@/lib/stream/postStream'

import { usageKeys } from '../providers/api'
import { proposalKeys, threadKeys, type ThreadContext } from './api'
import { IDLE_TURN, reduceTurn, type TurnState } from './stream'

export interface CopilotTurn {
  state: TurnState
  /** The thread the turn belongs to and the text the user sent (shown until the history is reloaded). */
  pending: { threadId: number; text: string } | null
  send: (threadId: number, text: string, context?: ThreadContext) => Promise<void>
  /** Stop the answer: the request is aborted, which cancels the model call on the server. */
  stop: () => void
  reset: () => void
}

export function useCopilotTurn(): CopilotTurn {
  const queryClient = useQueryClient()
  const [state, dispatch] = useReducer(reduceTurn, IDLE_TURN)
  const controller = useRef<AbortController | null>(null)
  const pending = useRef<{ threadId: number; text: string } | null>(null)

  const send = useCallback(
    async (threadId: number, text: string, context?: ThreadContext) => {
      controller.current?.abort()
      const abort = new AbortController()
      controller.current = abort
      pending.current = { threadId, text }
      dispatch({ type: 'begin' })
      try {
        for await (const event of postStream(`/chat/threads/${threadId}/messages`, context ? { text, context } : { text }, { signal: abort.signal })) {
          if (abort.signal.aborted) break
          dispatch({ type: 'event', event: event.event, data: event.data })
        }
        // A stream that ends without `message.end` was cut: treat it as stopped, not as an answer.
        dispatch(abort.signal.aborted ? { type: 'cancel' } : { type: 'error', code: 'stream_closed', message: 'The connection closed before the answer was complete.' })
      } catch (error) {
        if (error instanceof ApiError) dispatch({ type: 'error', code: error.code, message: error.message })
        else dispatch({ type: 'error', code: 'stream_error', message: error instanceof Error ? error.message : 'The answer could not be completed.' })
      } finally {
        if (controller.current === abort) controller.current = null
        // The server stored the turn (also a stopped one, with its completed tool rounds).
        await Promise.all([queryClient.invalidateQueries({ queryKey: threadKeys.detail(threadId) }), queryClient.invalidateQueries({ queryKey: threadKeys.lists() })])
        void queryClient.invalidateQueries({ queryKey: proposalKeys.all })
        void queryClient.invalidateQueries({ queryKey: usageKeys.all })
      }
    },
    [queryClient],
  )

  const stop = useCallback(() => {
    controller.current?.abort()
    dispatch({ type: 'cancel' })
  }, [])

  const reset = useCallback(() => {
    controller.current?.abort()
    pending.current = null
    dispatch({ type: 'reset' })
  }, [])

  // Leaving the page closes the connection, which cancels the model request on the server.
  useEffect(() => () => controller.current?.abort(), [])

  return { state, pending: state.status === 'idle' ? null : pending.current, send, stop, reset }
}
