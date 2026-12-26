import { useI18n, useSessionStore } from "@justerp/engine";
import { ConfirmDialog, useIsCompact } from "@justerp/ui";
import { useContext, useEffect, useRef, useState, type JSX } from "react";
import {
  NavigationType,
  UNSAFE_DataRouterContext,
  useBlocker,
  type BlockerFunction,
} from "react-router-dom";
import {
  cancelPendingLeave,
  forgetUnsavedChanges,
  hasUnsavedChanges,
  useHasUnsavedChanges,
  usePendingLeave,
} from "./unsavedChanges.js";

const OPEN_LAYER = ["dialog", "alertdialog", "menu", "listbox"]
  .map((role) => `[role="${role}"][data-state="open"]`)
  .join();

/** Close the topmost sheet, dialog or menu the way the Escape key does. */
function closeTopLayer(): void {
  (document.activeElement ?? document.body).dispatchEvent(
    new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
  );
}

/** Reloading or closing the tab: only the browser itself can ask there. */
function useReloadWarning(): void {
  useEffect(() => {
    function onBeforeUnload(event: BeforeUnloadEvent): void {
      if (hasUnsavedChanges()) event.preventDefault();
    }
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, []);
}

/**
 * Keeps unsaved input from getting lost: links, the Back button and signing
 * out ask first. On phones, where Back is how people close things, it closes
 * an open sheet or dialog before it leaves the page.
 */
export function NavigationGuard(): JSX.Element {
  // Tests and module previews mount the shell in a plain router, which can
  // not hold a navigation back; the rest of the guard works there too.
  const canBlock = useContext(UNSAFE_DataRouterContext) !== null;
  const pendingLeave = usePendingLeave();
  useReloadWarning();
  return (
    <>
      {canBlock && <RouteGuard />}
      <LeaveDialog
        open={pendingLeave !== null}
        onStay={cancelPendingLeave}
        onLeave={() => {
          // The input stays protected until that step has really left.
          cancelPendingLeave();
          pendingLeave?.();
        }}
      />
    </>
  );
}

function isSignedIn(): boolean {
  const { accessToken, tenantId } = useSessionStore.getState();
  return accessToken !== null && (tenantId ?? "") !== "";
}

type HeldBy = "layer" | "input";

function RouteGuard(): JSX.Element {
  const compact = useIsCompact();
  const [heldBy, setHeldBy] = useState<HeldBy>("input");
  const shouldBlock: BlockerFunction = ({ currentLocation, nextLocation, historyAction }) => {
    if (
      compact &&
      historyAction === NavigationType.Pop &&
      document.querySelector(OPEN_LAYER) !== null
    ) {
      setHeldBy("layer");
      return true;
    }
    setHeldBy("input");
    // Without a session there is nowhere to save to: the sign-in page wins.
    return (
      currentLocation.pathname !== nextLocation.pathname && isSignedIn() && hasUnsavedChanges()
    );
  };
  const blocker = useBlocker(shouldBlock);
  useEffect(() => {
    if (heldBy !== "layer" || blocker.state !== "blocked") return;
    closeTopLayer();
    blocker.reset();
  }, [heldBy, blocker]);
  return (
    <LeaveDialog
      open={blocker.state === "blocked" && heldBy === "input"}
      onStay={() => blocker.reset?.()}
      onLeave={() => {
        forgetUnsavedChanges();
        blocker.proceed?.();
      }}
    />
  );
}

/** Asks whether unsaved input may go; without any (left) it just goes on. */
function LeaveDialog({
  open,
  onStay,
  onLeave,
}: {
  open: boolean;
  onStay: () => void;
  onLeave: () => void;
}): JSX.Element {
  const { t } = useI18n();
  const unsaved = useHasUnsavedChanges();
  // One answer per question: the dialog also reports itself closed right
  // after the confirmation, and the input is gone by then.
  const answered = useRef(false);
  const leave = useRef(onLeave);
  useEffect(() => {
    leave.current = onLeave;
    if (!open) answered.current = false;
  });
  function leaveOnce(): void {
    if (answered.current) return;
    answered.current = true;
    leave.current();
  }
  // A save that was under way has finished: there is nothing left to ask.
  const settled = open && !unsaved;
  useEffect(() => {
    if (settled && !answered.current) {
      answered.current = true;
      leave.current();
    }
  }, [settled]);
  return (
    <ConfirmDialog
      open={open && unsaved}
      onOpenChange={(next) => {
        if (!next && !answered.current) onStay();
      }}
      title={t("form.leave.title")}
      description={t("form.leave.body")}
      confirmLabel={t("form.leave.confirm")}
      cancelLabel={t("form.leave.stay")}
      onConfirm={leaveOnce}
    />
  );
}
