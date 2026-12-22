import { defineFeature } from '@/app/feature'
import { NEW_PASSWORD_PATH } from '@/app/guards'

import { PageLoading } from '../trade/PageLoading'

export default defineFeature({
  id: 'auth',
  publicRoutes: [
    { path: '/sign-in', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./SignInPage')).SignInPage }) },
    { path: '/register', hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./RegisterPage')).RegisterPage }) },
  ],
  passwordChangeRoutes: [{ path: NEW_PASSWORD_PATH, hydrateFallbackElement: <PageLoading />, lazy: async () => ({ Component: (await import('./NewPasswordPage')).NewPasswordPage }) }],
})
