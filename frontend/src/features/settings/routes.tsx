import { defineFeature, NAV_ORDER } from '@/app/feature'
import { lazySection } from '@/app/lazySection'
import { SettingsIcon } from '@/ui'

/** Orders of the settings tabs owned here; other features slot theirs in between (model providers: 30). */
export default defineFeature({
  id: 'settings',
  nav: [{ id: 'settings', label: 'Settings', to: '/settings', icon: SettingsIcon, order: NAV_ORDER.settings }],
  settings: [
    { id: 'profile', label: 'Profile', path: 'profile', order: 10, element: lazySection(async () => (await import('./ProfileSection')).ProfileSection) },
    { id: 'appearance', label: 'Appearance', path: 'appearance', order: 20, element: lazySection(async () => (await import('./AppearanceSection')).AppearanceSection) },
    { id: 'security', label: 'Password and sessions', path: 'security', order: 40, element: lazySection(async () => (await import('./SecuritySection')).SecuritySection) },
    { id: 'tokens', label: 'API tokens', path: 'tokens', order: 50, element: lazySection(async () => (await import('./TokensSection')).TokensSection) },
    { id: 'account', label: 'Delete account', path: 'account', order: 90, element: lazySection(async () => (await import('./AccountSection')).AccountSection) },
  ],
})
