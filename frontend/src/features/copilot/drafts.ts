/**
 * What a user has written in a conversation and not sent yet. It is kept as long as the client is open, so a look at
 * another conversation or page, or a closed panel, loses nothing, and no text moves to another conversation.
 */
import { useSyncExternalStore } from 'react'

import type { ProviderChoice } from '../providers/answering'
import type { ThreadDetail, TradePermission } from './api'

export interface ConversationSettings {
  choice: ProviderChoice
  permission: TradePermission
}

export interface Draft {
  text: string
  /** The settings of a conversation that is not stored yet: they are saved with its first message. */
  settings: ConversationSettings
}

const NOTHING: Draft = { text: '', settings: { choice: { providerId: null, model: '' }, permission: 'propose' } }

const drafts = new Map<string, Draft>()
const listeners = new Set<() => void>()

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** The settings of a stored conversation. */
export function settingsOf(thread: ThreadDetail): ConversationSettings {
  return { choice: { providerId: thread.provider_id, model: thread.model }, permission: thread.trade_permission }
}

/** `threadId` null: the conversation that starts with the next message. */
export function draftKey(userId: number, threadId: number | null): string {
  return `${userId}/${threadId ?? 'new'}`
}

export function readDraft(key: string): Draft {
  return drafts.get(key) ?? NOTHING
}

export function writeDraft(key: string, changes: Partial<Draft>): void {
  drafts.set(key, { ...readDraft(key), ...changes })
  for (const listener of listeners) listener()
}

/** A refused message in front of what was typed since. */
export function putBack(message: string, typedSince: string): string {
  return typedSince === '' || /^\s/.test(typedSince) ? message + typedSince : `${message}\n${typedSince}`
}

/** `text` goes to another conversation, in front of what waits in its field, and so do the settings where they are known. */
export function moveDraft(from: string, to: string, text: string, settings: ConversationSettings | null): void {
  const waiting = readDraft(to)
  drafts.delete(from)
  writeDraft(to, { text: text && waiting.text ? putBack(text, waiting.text) : text || waiting.text, settings: settings ?? waiting.settings })
}

/** Forget everything (tests). */
export function clearDrafts(): void {
  drafts.clear()
}

export function useDraft(key: string): Draft {
  return useSyncExternalStore(subscribe, () => readDraft(key))
}
