import { useRef, type RefObject } from "react";
import { keepMovedFocus } from "../views/keepMovedFocus.js";

interface ReturnFocus {
  /** The button that opens the dialog. Safari doesn't focus a button that is clicked. */
  openedBy: (button: HTMLElement) => void;
  /** For `onCloseAutoFocus` of the dialog, which has no trigger Radix knows of. */
  onCloseAutoFocus: (event: Event) => void;
  /** Once the action of the dialog is done, and its button may be gone with it. */
  afterwards: () => void;
}

function canTakeFocus(element: HTMLElement | null): element is HTMLElement {
  return element?.isConnected === true && !element.matches(":disabled");
}

/**
 * The focus goes back to the button that opened a dialog, or to `next` when that
 * button can't have it any more. Otherwise it would fall to the top of the page.
 */
export function useReturnFocus(next: RefObject<HTMLElement | null>): ReturnFocus {
  const opener = useRef<HTMLElement | null>(null);

  function giveBack(): void {
    (canTakeFocus(opener.current) ? opener.current : next.current)?.focus();
  }

  return {
    openedBy: (button) => {
      opener.current = button;
    },
    onCloseAutoFocus: (event) => {
      if (keepMovedFocus(event)) return;
      event.preventDefault();
      giveBack();
    },
    afterwards: () => {
      const focused = document.activeElement;
      // Whoever went on to something else in the meantime stays there.
      const lost = focused === null || focused === document.body || focused === opener.current;
      if (lost) next.current?.focus();
    },
  };
}
