import { defineFeature, NAV_ORDER } from '@/app/feature'
import { SettingsIcon } from '@/ui'

import { AccountSection } from './AccountSection'
import { AppearanceSection } from './AppearanceSection'
import { ProfileSection } from './ProfileSection'
import { SecuritySection } from './SecuritySection'
import { TokensSection } from './TokensSection'

/** Orders of the settings tabs owned here; other features slot theirs in between (model providers: 30). */
export default defineFeature({
  id: 'settings',
  nav: [{ id: 'settings', label: 'Settings', to: '/settings', icon: SettingsIcon, order: NAV_ORDER.settings }],
  settings: [
    { id: 'profile', label: 'Profile', path: 'profile', order: 10, element: <ProfileSection /> },
    { id: 'appearance', label: 'Appearance', path: 'appearance', order: 20, element: <AppearanceSection /> },
    { id: 'security', label: 'Password and sessions', path: 'security', order: 40, element: <SecuritySection /> },
    { id: 'tokens', label: 'API tokens', path: 'tokens', order: 50, element: <TokensSection /> },
    { id: 'account', label: 'Delete account', path: 'account', order: 90, element: <AccountSection /> },
  ],
})
