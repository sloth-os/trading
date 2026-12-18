import { Link, useNavigate } from 'react-router'

import { usePreferences, type ThemeChoice } from '@/lib/preferences'
import { useSession } from '@/lib/session'
import { Button, ChevronDownIcon, DropdownMenu, MonitorIcon, MoonIcon, SettingsIcon, SignOutIcon, SunIcon, UserIcon, useToast, type MenuItem } from '@/ui'

const THEMES: { value: ThemeChoice; label: string; icon: React.ReactNode }[] = [
  { value: 'light', label: 'Light', icon: <SunIcon size={14} /> },
  { value: 'dark', label: 'Dark', icon: <MoonIcon size={14} /> },
  { value: 'system', label: 'Match system', icon: <MonitorIcon size={14} /> },
]

export function UserMenu() {
  const { user, signOut } = useSession()
  const preferences = usePreferences()
  const navigate = useNavigate()
  const toast = useToast()
  if (!user) return null
  const name = user.display_name || user.username

  const items: MenuItem[] = [
    { label: 'Settings', icon: <SettingsIcon size={14} />, render: (content) => <Link to="/settings">{content}</Link> },
    { type: 'separator' },
    { type: 'label', label: 'Theme' },
    ...THEMES.map<MenuItem>((theme) => ({
      label: theme.label,
      icon: theme.icon,
      checked: preferences.theme === theme.value,
      onSelect: () => {
        preferences.setTheme(theme.value).catch((error: unknown) => toast.error('Could not save the theme', error))
      },
    })),
    { type: 'separator' },
    {
      label: 'Sign out',
      icon: <SignOutIcon size={14} />,
      onSelect: () => {
        signOut()
          .then(() => navigate('/sign-in', { replace: true }))
          .catch((error: unknown) => toast.error('Could not sign out', error))
      },
    },
  ]

  return (
    <DropdownMenu
      trigger={
        <Button variant="ghost" size="sm" leftIcon={<UserIcon size={16} />} rightIcon={<ChevronDownIcon size={14} />} aria-label={`Account menu for ${name}`} className="max-w-44">
          <span className="hidden truncate sm:inline">{name}</span>
        </Button>
      }
      header={
        <div className="min-w-0">
          <p className="truncate text-sm font-medium text-fg">{name}</p>
          <p className="truncate text-xs text-muted">
            @{user.username}
            {user.role === 'admin' ? ' · Administrator' : ''}
          </p>
        </div>
      }
      items={items}
    />
  )
}
