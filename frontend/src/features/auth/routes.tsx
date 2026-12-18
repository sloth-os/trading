import { defineFeature } from '@/app/feature'

import { RegisterPage } from './RegisterPage'
import { SignInPage } from './SignInPage'

export default defineFeature({
  id: 'auth',
  publicRoutes: [
    { path: '/sign-in', element: <SignInPage /> },
    { path: '/register', element: <RegisterPage /> },
  ],
})
