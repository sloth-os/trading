import { useRuntimeSettings } from './api'
import { UsersPanel } from './UsersPanel'

/** Administration > Users: the table knows the server's default allowance to explain "Default". */
export function UsersPage() {
  const settings = useRuntimeSettings()
  return <UsersPanel defaultLimit={settings.data?.llm_default_daily_token_limit ?? null} />
}
