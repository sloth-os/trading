import type { ReactNode } from 'react'

import { Footer } from '@/app/shell/Footer'
import { usePageTitle } from '@/lib/hooks/usePageTitle'
import { LogoMark } from '@/ui'

/** The frame of the sign-in and registration pages. */
export function AuthLayout({ title, description, children, aside }: { title: string; description?: ReactNode; children: ReactNode; aside?: ReactNode }) {
  usePageTitle('page', title)
  return (
    <div className="flex min-h-dvh flex-col items-center bg-bg px-4 py-10">
      <main className="flex w-full max-w-sm flex-1 flex-col justify-center gap-6">
        <div className="flex items-center gap-2.5">
          <LogoMark size={32} />
          <div>
            <p className="text-lg leading-6 font-semibold text-fg">SlothQuant</p>
            <p className="text-xs text-muted">Trading simulator and quant workbench on simulated money</p>
          </div>
        </div>
        <section aria-labelledby="auth-title" className="rounded-lg border border-line bg-surface p-5 shadow-sm">
          <h1 id="auth-title" className="text-base font-semibold text-fg">
            {title}
          </h1>
          {description ? <p className="mt-1 text-sm text-muted">{description}</p> : null}
          <div className="mt-4">{children}</div>
        </section>
        {aside ? <div className="text-center text-sm text-muted">{aside}</div> : null}
      </main>
      <Footer className="mt-8 max-w-sm text-center" />
    </div>
  )
}
