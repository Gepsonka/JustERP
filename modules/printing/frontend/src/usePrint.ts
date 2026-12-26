import { ApiError, useI18n } from "@justerp/engine";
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

function download(url: string): void {
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.rel = "noopener";
  anchor.download = "";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}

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

/** Follow a queued print until it ends, for a limited time, and download it. */
export function usePrint<T extends Progress>(refresh: (print: T) => Promise<T>): Print<T> {
  const { t } = useI18n();
  const [phase, setPhase] = useState<Print<T>["phase"]>("idle");
  const [current, setCurrent] = useState<T | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  /** The page was left while waiting: there is nobody to tell. */
  const left = (): boolean => !mounted.current;

  function end(phase: Print<T>["phase"], message: string | null): void {
    setPhase(phase);
    setMessage(message);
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
        if (print.download_url) download(print.download_url);
        end("idle", t(print.download_url ? "printing.jobs.ready" : "printing.jobs.no_link"));
        return;
      }
      await new Promise((resolve) => setTimeout(resolve, POLL_MS));
      if (left()) return;
      print = await refresh(print);
      if (left()) return;
      setCurrent(print);
    }
    end("waiting", t("printing.jobs.still_waiting"));
  }

  async function run(work: () => Promise<void>): Promise<void> {
    setPhase("working");
    setMessage(null);
    try {
      await work();
    } catch (caught) {
      end("failed", refusalText(caught, t));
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
      await run(() => followFrom(queue));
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
