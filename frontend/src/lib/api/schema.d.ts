/**
 * API types for the routes the foundation slice uses.
 *
 * HAND-WRITTEN PLACEHOLDER in the exact shape `openapi-typescript` generates (`paths`, `components`,
 * `operations`). Run `pnpm gen:api` once `../backend/openapi.json` exists to replace this file; callers import
 * only from `./types` (schema aliases) and `./client` (the typed client), so nothing else has to change.
 */

export interface paths {
  '/health': {
    get: operations['health']
  }
  '/meta': {
    get: operations['meta']
  }
  '/auth/register': {
    post: operations['auth_register']
  }
  '/auth/login': {
    post: operations['auth_login']
  }
  '/auth/logout': {
    post: operations['auth_logout']
  }
  '/auth/me': {
    get: operations['auth_me']
    patch: operations['auth_update_me']
    delete: operations['auth_delete_me']
  }
  '/auth/password': {
    post: operations['auth_change_password']
  }
  '/auth/sessions': {
    get: operations['auth_list_sessions']
  }
  '/auth/sessions/{session_id}': {
    delete: operations['auth_revoke_session']
  }
  '/auth/tokens': {
    get: operations['auth_list_tokens']
    post: operations['auth_create_token']
  }
  '/auth/tokens/{token_id}': {
    delete: operations['auth_revoke_token']
  }
  '/notifications': {
    get: operations['notifications_list']
  }
  '/notifications/read': {
    post: operations['notifications_mark_read']
  }
  '/market/search': {
    get: operations['market_search']
  }
  '/worlds': {
    get: operations['worlds_list']
  }
  '/accounts': {
    get: operations['accounts_list']
  }
}

export type webhooks = Record<string, never>

export interface components {
  schemas: {
    ErrorBody: {
      code: string
      message: string
      details?: { [key: string]: unknown }
    }
    ErrorEnvelope: {
      error: components['schemas']['ErrorBody']
    }
    Health: {
      status: string
      database?: string
    }
    Meta: {
      name: string
      version: string
      /** @enum {string} */
      registration_mode: 'open' | 'invite' | 'closed'
      features: { [key: string]: boolean }
      /** Market-data mode in effect: `live`, `hybrid` or `synthetic`. */
      data_mode: string
      /** True when the built-in demo model is offered to users without a provider. */
      demo_llm?: boolean
      disclaimers: string[]
    }
    Preferences: {
      /** @enum {string} */
      theme?: 'system' | 'light' | 'dark'
      /** @enum {string} */
      color_convention?: 'green_up' | 'red_up'
      /** IANA zone, or null to follow the browser. */
      timezone?: string | null
    }
    User: {
      id: number
      username: string
      email: string | null
      display_name: string
      /** @enum {string} */
      role: 'admin' | 'user'
      /** @enum {string} */
      status: 'active' | 'disabled'
      locale: string
      preferences: components['schemas']['Preferences']
      /** Format: date-time */
      created_at: string
      /** Format: date-time */
      last_login_at: string | null
    }
    Me: {
      user: components['schemas']['User']
      csrf_token: string
    }
    RegisterRequest: {
      username: string
      password: string
      email?: string | null
      display_name?: string
      invite_code?: string | null
    }
    LoginRequest: {
      username: string
      password: string
    }
    UpdateMeRequest: {
      display_name?: string
      email?: string | null
      preferences?: components['schemas']['Preferences']
    }
    DeleteMeRequest: {
      password: string
    }
    ChangePasswordRequest: {
      current_password: string
      new_password: string
    }
    AuthSession: {
      id: number
      /** Format: date-time */
      created_at: string
      /** Format: date-time */
      last_seen_at: string
      /** Format: date-time */
      expires_at: string
      ip: string
      user_agent: string
      current: boolean
    }
    /** @enum {string} */
    TokenScope: 'read' | 'trade' | 'quant' | 'ai'
    ApiToken: {
      id: number
      name: string
      prefix: string
      scopes: components['schemas']['TokenScope'][]
      /** Format: date-time */
      created_at: string
      /** Format: date-time */
      last_used_at: string | null
      /** Format: date-time */
      expires_at: string | null
    }
    CreateTokenRequest: {
      name: string
      scopes: components['schemas']['TokenScope'][]
      /** Format: date-time */
      expires_at?: string | null
    }
    CreatedApiToken: components['schemas']['ApiToken'] & {
      /** The secret. Returned once, never again. */
      token: string
    }
    Notification: {
      id: number
      kind: string
      title: string
      body: string
      ref_type: string
      ref_id: string
      /** Format: date-time */
      read_at: string | null
      /** Format: date-time */
      created_at: string
    }
    NotificationPage: {
      items: components['schemas']['Notification'][]
      next_cursor: string | null
      unread_count?: number
    }
    MarkReadRequest: {
      /** Notification ids to mark as read; omit together with `all: true` to mark everything. */
      ids?: number[]
      all?: boolean
    }
    SearchHit: {
      symbol: string
      name: string
      exchange: string
      asset_class: string
      currency: string
      known?: boolean
    }
    SearchPage: {
      items: components['schemas']['SearchHit'][]
      next_cursor?: string | null
    }
    WorldSummary: {
      id: number
      name: string
      /** @enum {string} */
      kind: 'live' | 'replay'
      status?: string
      data_mode?: string
      /** Format: date-time. World time of the last completed bar (replay worlds). */
      cursor_ts?: string | null
    }
    WorldPage: {
      items: components['schemas']['WorldSummary'][]
      next_cursor: string | null
    }
    AccountSummary: {
      id: number
      name: string
      world_id: number
      currency?: string
      equity?: string | null
    }
    AccountPage: {
      items: components['schemas']['AccountSummary'][]
      next_cursor: string | null
    }
    SessionPage: {
      items: components['schemas']['AuthSession'][]
      next_cursor: string | null
    }
    TokenPage: {
      items: components['schemas']['ApiToken'][]
      next_cursor: string | null
    }
  }
  responses: {
    /** The standard error envelope. */
    Error: {
      headers: { [name: string]: unknown }
      content: {
        'application/json': components['schemas']['ErrorEnvelope']
      }
    }
  }
  parameters: never
  requestBodies: never
  headers: never
  pathItems: never
}

export type $defs = Record<string, never>

type JsonResponse<T> = {
  headers: { [name: string]: unknown }
  content: { 'application/json': T }
}
type NoContent = {
  headers: { [name: string]: unknown }
  content?: never
}
type NoParams = { query?: never; header?: never; path?: never; cookie?: never }
type JsonBody<T> = { content: { 'application/json': T } }
type PageQuery = { limit?: number; cursor?: string }

export interface operations {
  health: {
    parameters: NoParams
    requestBody?: never
    responses: { 200: JsonResponse<components['schemas']['Health']>; default: components['responses']['Error'] }
  }
  meta: {
    parameters: NoParams
    requestBody?: never
    responses: { 200: JsonResponse<components['schemas']['Meta']>; default: components['responses']['Error'] }
  }
  auth_register: {
    parameters: NoParams
    requestBody: JsonBody<components['schemas']['RegisterRequest']>
    responses: { 200: JsonResponse<components['schemas']['Me']>; default: components['responses']['Error'] }
  }
  auth_login: {
    parameters: NoParams
    requestBody: JsonBody<components['schemas']['LoginRequest']>
    responses: { 200: JsonResponse<components['schemas']['Me']>; default: components['responses']['Error'] }
  }
  auth_logout: {
    parameters: NoParams
    requestBody?: never
    responses: { 204: NoContent; default: components['responses']['Error'] }
  }
  auth_me: {
    parameters: NoParams
    requestBody?: never
    responses: { 200: JsonResponse<components['schemas']['Me']>; default: components['responses']['Error'] }
  }
  auth_update_me: {
    parameters: NoParams
    requestBody: JsonBody<components['schemas']['UpdateMeRequest']>
    responses: { 200: JsonResponse<components['schemas']['Me']>; default: components['responses']['Error'] }
  }
  auth_delete_me: {
    parameters: NoParams
    requestBody: JsonBody<components['schemas']['DeleteMeRequest']>
    responses: { 204: NoContent; default: components['responses']['Error'] }
  }
  auth_change_password: {
    parameters: NoParams
    requestBody: JsonBody<components['schemas']['ChangePasswordRequest']>
    responses: { 204: NoContent; default: components['responses']['Error'] }
  }
  auth_list_sessions: {
    parameters: NoParams
    requestBody?: never
    responses: { 200: JsonResponse<components['schemas']['SessionPage']>; default: components['responses']['Error'] }
  }
  auth_revoke_session: {
    parameters: { query?: never; header?: never; path: { session_id: number }; cookie?: never }
    requestBody?: never
    responses: { 204: NoContent; default: components['responses']['Error'] }
  }
  auth_list_tokens: {
    parameters: NoParams
    requestBody?: never
    responses: { 200: JsonResponse<components['schemas']['TokenPage']>; default: components['responses']['Error'] }
  }
  auth_create_token: {
    parameters: NoParams
    requestBody: JsonBody<components['schemas']['CreateTokenRequest']>
    responses: { 201: JsonResponse<components['schemas']['CreatedApiToken']>; default: components['responses']['Error'] }
  }
  auth_revoke_token: {
    parameters: { query?: never; header?: never; path: { token_id: number }; cookie?: never }
    requestBody?: never
    responses: { 204: NoContent; default: components['responses']['Error'] }
  }
  notifications_list: {
    parameters: { query?: PageQuery & { unread?: boolean }; header?: never; path?: never; cookie?: never }
    requestBody?: never
    responses: { 200: JsonResponse<components['schemas']['NotificationPage']>; default: components['responses']['Error'] }
  }
  notifications_mark_read: {
    parameters: NoParams
    requestBody: JsonBody<components['schemas']['MarkReadRequest']>
    responses: { 204: NoContent; default: components['responses']['Error'] }
  }
  market_search: {
    parameters: { query: { q: string; limit?: number; world_id?: number }; header?: never; path?: never; cookie?: never }
    requestBody?: never
    responses: { 200: JsonResponse<components['schemas']['SearchPage']>; default: components['responses']['Error'] }
  }
  worlds_list: {
    parameters: { query?: PageQuery; header?: never; path?: never; cookie?: never }
    requestBody?: never
    responses: { 200: JsonResponse<components['schemas']['WorldPage']>; default: components['responses']['Error'] }
  }
  accounts_list: {
    parameters: { query?: PageQuery & { world_id?: number }; header?: never; path?: never; cookie?: never }
    requestBody?: never
    responses: { 200: JsonResponse<components['schemas']['AccountPage']>; default: components['responses']['Error'] }
  }
}
