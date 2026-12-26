/**
 * For `onCloseAutoFocus` of a menu or dialog that starts an action: true, and
 * the focus stays, when it has already moved out of the closing content. The
 * action failed then, and the page shows the problem (`useRevealProblem`).
 */
export function keepMovedFocus(event: Event): boolean {
  const focused = document.activeElement;
  const moved =
    focused !== null &&
    focused !== document.body &&
    event.currentTarget instanceof HTMLElement &&
    !event.currentTarget.contains(focused);
  if (moved) event.preventDefault();
  return moved;
}
