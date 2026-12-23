import { useEffect } from 'react'

const PRODUCT = 'SlothQuant'

/** `page`: the heading of a page or of a whole area. `section`: the open tab of an area. `detail`: one object in it. */
export type TitlePart = 'page' | 'section' | 'detail'

const shown: Partial<Record<TitlePart, { text: string }>> = {}

function write(): void {
  const parts = [shown.detail ?? shown.section, shown.page].flatMap((part) => part?.text ?? [])
  document.title = [...parts, PRODUCT].join(' · ')
}

/**
 * Name the browser tab after what is on screen, the most specific part first: "Spring cup · Simulator · SlothQuant".
 * The headings do it themselves (`PageHeader`, `SectionNav`); a page without one of them calls this.
 */
export function usePageTitle(part: TitlePart, text: string | undefined): void {
  useEffect(() => {
    if (!text) return
    const own = { text }
    shown[part] = own
    write()
    return () => {
      if (shown[part] !== own) return // the next page has taken its place already
      delete shown[part]
      write()
    }
  }, [part, text])
}
