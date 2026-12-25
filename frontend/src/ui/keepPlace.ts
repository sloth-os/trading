/**
 * Ref of a button that goes away with what it belongs to (the message of "Try again", the row of an order that is
 * canceled): the keyboard goes on from there, in a list with the next row. The browser alone would start again at the
 * top of the page.
 *
 *   <Button ref={keepPlace} onClick={onRetry}>
 */
export function keepPlace(button: HTMLElement | null): (() => void) | undefined {
  if (!button) return undefined
  // Runs before the button is taken out of the page.
  return () => {
    if (document.activeElement !== button) return
    /** The button and everything it stands in, from the inside out, each with its place among its neighbors. */
    const around: { part: HTMLElement; index: number }[] = []
    for (let part: HTMLElement | null = button; part && part !== document.body; part = part.parentElement) {
      around.push({ part, index: part.parentElement ? [...part.parentElement.children].indexOf(part) : 0 })
    }
    const goOn = () => {
      const stays = around.findIndex(({ part }) => part.isConnected)
      const [list, gone] = [around[stays]?.part, around[stays - 1]]
      // Something else may have taken the focus on purpose.
      if (!list || !gone || (document.activeElement && document.activeElement !== document.body)) return
      // Of a list the neighbor that has moved up. A message makes room for what was missing, which can stand anywhere in there.
      const place = (gone.part.matches('tr, li') && (list.children[gone.index] ?? list.lastElementChild)) || list
      if (!(place instanceof HTMLElement)) return
      if (place.tabIndex < 0 && !place.hasAttribute('tabindex')) {
        place.tabIndex = -1
        place.style.outline = 'none' // a place, not a control
        place.addEventListener('blur', () => { place.removeAttribute('tabindex'); place.style.outline = '' }, { once: true })
      }
      place.focus({ preventScroll: true })
    }
    // A list that gives the focus to the neighbor of what is gone (`useKeptFocus`) hears of it in the first round.
    queueMicrotask(() => queueMicrotask(goOn))
  }
}
