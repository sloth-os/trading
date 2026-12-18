/**
 * What the current page is about (symbol, account, strategy ...), for the docked side panel.
 * A page declares it with `useProvidePageContext({ symbol })`; the panel reads it with `usePageContext()`.
 */
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'

export interface PageContext {
  /** A short name of the page: "Symbol", "Backtest result". */
  page?: string
  symbol?: string
  accountId?: number
  worldId?: number
  strategyId?: number
  backtestId?: number
  /** Anything else the page wants to tell the panel (small, serializable). */
  extra?: Record<string, unknown>
}

interface PageContextStore {
  context: PageContext
  setContext: (context: PageContext) => void
}

const Store = createContext<PageContextStore>({ context: {}, setContext: () => {} })

export function PageContextProvider({ children }: { children: ReactNode }) {
  const [context, setContext] = useState<PageContext>({})
  const value = useMemo(() => ({ context, setContext }), [context])
  return <Store.Provider value={value}>{children}</Store.Provider>
}

/** Read the context of the page that is on screen. */
export function usePageContext(): PageContext {
  return useContext(Store).context
}

/** Declare the page's context while the component is mounted. Compared by value, so an inline object is fine. */
export function useProvidePageContext(context: PageContext): void {
  const { setContext } = useContext(Store)
  const serialized = JSON.stringify(context)
  useEffect(() => {
    setContext(JSON.parse(serialized) as PageContext)
    return () => setContext({})
  }, [serialized, setContext])
}
