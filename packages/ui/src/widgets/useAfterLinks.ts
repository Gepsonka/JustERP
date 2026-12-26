import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { PendingLinks } from "./pending-links.js";

export interface AfterLinks {
  /** For the `PendingLinksScope` around the link fields. */
  links: PendingLinks;
  /** Runs the action as soon as every typed name has its record. */
  run: () => void;
  /** True from `run` until the action starts: disable the button and the fields. */
  waiting: boolean;
}

/**
 * For a dialog or panel with link fields that sends them itself. A link field
 * shows what was typed last, and its value follows when the search answers: a
 * button that sends the value at once would send another record than the one
 * on the screen. Put the fields into `<PendingLinksScope links={links}>` and
 * give `run` to the button:
 *
 * - it waits for searches that are still running,
 * - it does nothing when a name has no clear match (its field says so), or
 *   when the dialog was closed meanwhile,
 * - the `action` is the one of the latest render, so it reads the new values.
 */
export function useAfterLinks(action: () => void): AfterLinks {
  const [links] = useState(() => new PendingLinks());
  const [state, setState] = useState<"idle" | "waiting" | "due">("idle");
  const latest = useRef(action);
  useLayoutEffect(() => {
    latest.current = action;
  });
  // Not right after the wait: the record that was found is in the caller's
  // state only with the next render.
  useEffect(() => {
    if (state !== "due") return;

    setState("idle");
    latest.current();
  }, [state]);
  const run = useCallback(() => {
    if (links.all().size === 0) {
      latest.current();
      return;
    }
    setState("waiting");
    void links.settled().then((outcome) => setState(outcome === "found" ? "due" : "idle"));
  }, [links]);
  return { links, run, waiting: state !== "idle" };
}
