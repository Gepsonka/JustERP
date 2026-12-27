import { ApiError, MY_FILES_KEY, saveLink, useI18n, useSessionStore } from "@justerp/engine";
import { toast } from "@justerp/ui";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { type FailureReason, FAILURE_REASONS } from "./printingApi.js";

/** What a single print and a batch have in common. */
interface Progress {
  status: "queued" | "rendering" | "done" | "failed";
  error: FailureReason | null;
  download_url: string | null;
}

const POLL_MS = 1000;
/** So many questions, then the screen stops asking and says so. */
export const MAX_POLLS = 90;

/** Why a request of a print was refused, in the person's language. */
export function refusalText(caught: unknown, t: (key: string) => string): string {
  if (!(caught instanceof ApiError)) return t("printing.jobs.request_failed");
  const reason = caught.details?.reason;
  if (reason === "anonymizing") return t("printing.error.anonymizing");
  // The server's words for this one are for whoever edits the format.
  if (reason === "template_error") return t("printing.jobs.error.template_error");
  return caught.message;
}

export interface Print<T extends Progress> {
  /** `waiting`: still not ready, and no longer asking. */
  phase: "idle" | "working" | "waiting" | "failed";
  current: T | null;
  /** What to tell the person; `null` when there is nothing to say. */
  message: string | null;
  /** Queue a print, follow it and download the file. */
  start: (queue: () => Promise<T>) => Promise<void>;
  /** Hand the page to something else that prints it, such as the browser. */
  hand: (over: () => Promise<void>) => Promise<void>;
  /** Ask about the same print again. */
  checkAgain: () => Promise<void>;
  /** Drop what an ended print said, for a new choice. */
  forget: () => void;
}

/** Tell the person about a print whose button is gone. */
function announce(
  phase: "idle" | "waiting" | "failed",
  message: string,
  t: (key: string) => string,
  checkAgain: () => void,
): void {
  if (phase === "failed") {
    toast.error(t("printing.jobs.failed"), { description: message });
  } else if (phase === "waiting") {
    const action = { label: t("printing.jobs.check_again"), onClick: checkAgain };
    toast(message, { action, duration: Infinity });
  } else {
    toast(message);
  }
}

/**
 * Follow a queued print until it ends, for a limited time, and download it.
 *
 * With `outlives`, a print goes on when its button disappears, and a toast says
 * how it ended; without, there is nobody to tell and it is no longer followed.
 */
export function usePrint<T extends Progress>(
  refresh: (print: T) => Promise<T>,
  { outlives = false }: { outlives?: boolean } = {},
): Print<T> {
  const { t } = useI18n();
  const queryClient = useQueryClient();
  const [phase, setPhase] = useState<Print<T>["phase"]>("idle");
  const [current, setCurrent] = useState<T | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const mounted = useRef(true);
  /** The tenant the print belongs to. */
  const tenant = useRef<string | null>(null);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  /** Signed out, or in another tenant: the print is no longer this person's to see. */
  const elsewhere = (): boolean => useSessionStore.getState().tenantId !== tenant.current;
  /** Nobody to tell, or nothing to tell them. */
  const left = (): boolean => (!mounted.current && !outlives) || elsewhere();

  function end(phase: "idle" | "waiting" | "failed", message: string | null, last?: T): void {
    setPhase(phase);
    setMessage(message);
    if (mounted.current || !outlives || message === null) return;
    announce(phase, message, t, () => {
      if (last !== undefined) void run(() => followFrom(() => refresh(last)));
    });
  }

  async function follow(first: T): Promise<void> {
    let print = first;
    for (let asked = 0; asked < MAX_POLLS; asked += 1) {
      if (print.status === "failed") {
        // A newer server may know a reason that has no text here.
        const reason = FAILURE_REASONS.find((known) => known === print.error) ?? "no_file";
        end("failed", t(`printing.jobs.error.${reason}`));
        return;
      }
      if (print.status === "done") {
        if (print.download_url) saveLink(print.download_url);
        end("idle", t(print.download_url ? "printing.jobs.ready" : "printing.jobs.no_link"));
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
      if (left()) {
        end("idle", null);
        return;
      }
      print = await refresh(print);
      if (left()) {
        end("idle", null);
        return;
      }
      setCurrent(print);
    }
    end("waiting", t("printing.jobs.still_waiting"), print);
  }

  async function run(work: () => Promise<void>): Promise<void> {
    tenant.current = useSessionStore.getState().tenantId;
    setPhase("working");
    setMessage(null);
    try {
      await work();
    } catch (caught) {
      if (elsewhere()) end("idle", null);
      else end("failed", refusalText(caught, t));
    }
  }

  async function followFrom(first: () => Promise<T>): Promise<void> {
    const print = await first();
    setCurrent(print);
    await follow(print);
  }

  return {
    phase,
    current,
    message,
    start: async (queue) => {
      setCurrent(null);
      await run(() =>
        followFrom(async () => {
          const queued = await queue();
          void queryClient.invalidateQueries({ queryKey: MY_FILES_KEY });
          return queued;
        }),
      );
    },
    hand: async (over) => {
      setCurrent(null);
      await run(async () => {
        await over();
        end("idle", null);
      });
    },
    checkAgain: async () => {
      if (current !== null) await run(() => followFrom(() => refresh(current)));
    },
    forget: () => {
      setCurrent(null);
      end("idle", null);
    },
  };
}
