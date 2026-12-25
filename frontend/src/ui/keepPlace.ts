/**
 * Ref of a button that goes away with what it belongs to (the message of "Try again", the row of an order that is
 * canceled): the keyboard goes on from there. The browser alone would start again at the top of the page.
 *
 *   <Button ref={keepPlace} onClick={onRetry}>
 */
export function keepPlace(button: HTMLElement | null): (() => void) | undefined {
  if (!button) return undefined
  // Runs before the button is taken out of the page.
  return () => {
    if (document.activeElement !== button) return
    const around: HTMLElement[] = []
    for (let part = button.parentElement; part && part !== document.body; part = part.parentElement) around.push(part)
    const goOn = () => {
      const place = around.find((part) => part.isConnected)
      // Something else may have taken the focus on purpose.
      if (!place || (document.activeElement && document.activeElement !== document.body)) return
      if (!place.hasAttribute('tabindex')) {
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
