/**
 * Named aliases for API schemas. Feature code imports types from here, never from `schema.d.ts` directly,
 * so the hand-written schema can be swapped for the generated one in a single place.
 */
import type { components } from './schema'

type Schemas = components['schemas']

export type ErrorBody = Schemas['ErrorBody']
export type ErrorEnvelope = Schemas['ErrorEnvelope']
export type Meta = Schemas['Meta']
export type Preferences = Schemas['Preferences']
export type User = Schemas['User']
export type Me = Schemas['Me']
export type RegisterRequest = Schemas['RegisterRequest']
export type LoginRequest = Schemas['LoginRequest']
export type UpdateMeRequest = Schemas['UpdateMeRequest']
export type AuthSession = Schemas['AuthSession']
export type TokenScope = Schemas['TokenScope']
export type ApiToken = Schemas['ApiToken']
export type CreateTokenRequest = Schemas['CreateTokenRequest']
export type CreatedApiToken = Schemas['CreatedApiToken']
export type Notification = Schemas['Notification']
export type NotificationPage = Schemas['NotificationPage']
export type SearchHit = Schemas['SearchHit']
export type WorldSummary = Schemas['WorldSummary']
export type AccountSummary = Schemas['AccountSummary']

/** The API's pagination envelope: newest first, `next_cursor` is null on the last page. */
export interface Page<T> {
  items: T[]
  next_cursor: string | null
}

/** Accept either the pagination envelope or a bare array (some small lists are not paginated). */
export function itemsOf<T>(value: Page<T> | { items: T[] } | T[] | null | undefined): T[] {
  if (!value) return []
  if (Array.isArray(value)) return value
  return Array.isArray(value.items) ? value.items : []
}

export const TOKEN_SCOPES: readonly TokenScope[] = ['read', 'trade', 'quant', 'ai']
