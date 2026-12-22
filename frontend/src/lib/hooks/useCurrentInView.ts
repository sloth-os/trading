import { useEffect, type RefObject } from 'react'

/** Room left beside the current tab, so that a part of its neighbour shows that the bar goes on. */
const PEEK = 24

/**
 * Keeps the current tab of a bar that is wider than the screen in view: when another one becomes current (`key`),
 * and when the bar gets narrower or its labels are laid out anew. Scrolling by hand is left alone.
 */
export function useCurrentInView(bar: RefObject<HTMLElement | null>, selector: string, key: unknown): void {
  useEffect(() => {
    const element = bar.current
    if (!element) return
    const show = () => {
      const current = element.querySelector<HTMLElement>(selector)
      if (!current) return
      const [outer, inner] = [element.getBoundingClientRect(), current.getBoundingClientRect()]
      if (inner.left < outer.left) element.scrollLeft += inner.left - outer.left - PEEK
      else if (inner.right > outer.right) element.scrollLeft += inner.right - outer.right + PEEK
    }
    show()
    const observer = new ResizeObserver(show)
    observer.observe(element)
    for (const tab of element.children) observer.observe(tab)
    return () => observer.disconnect()
  }, [bar, selector, key])
}
