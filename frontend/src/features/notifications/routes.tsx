import { defineFeature } from '@/app/feature'

import { NotificationsPage } from './NotificationsPage'

export default defineFeature({
  id: 'notifications',
  routes: [{ path: 'notifications', element: <NotificationsPage /> }],
})
