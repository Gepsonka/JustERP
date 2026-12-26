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
  usePendingLeave,
} from "./unsavedChanges.js";

const OPEN_LAYER = '[role="dialog"][data-state="open"], [role="alertdialog"][data-state="open"]';

/** Close the topmost sheet or dialog the way the Escape key does. */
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
          forgetUnsavedChanges();
          pendingLeave?.();
        }}
      />
    </>
  );
}

function RouteGuard(): JSX.Element {
  const compact = useIsCompact();
  const [closing, setClosing] = useState(false);
  const shouldBlock: BlockerFunction = ({ currentLocation, nextLocation, historyAction }) => {
    if (
      compact &&
      historyAction === NavigationType.Pop &&
      document.querySelector(OPEN_LAYER) !== null
    ) {
      setClosing(true);
      return true;
    }
    // Without a session there is nowhere to save to: the sign-in page wins.
    return (
      currentLocation.pathname !== nextLocation.pathname &&
      useSessionStore.getState().accessToken !== null &&
      hasUnsavedChanges()
    );
  };
  const blocker = useBlocker(shouldBlock);
  const blocked = blocker.state === "blocked";
  useEffect(() => {
    if (!closing || !blocked) return;
    closeTopLayer();
    blocker.reset();
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the router reports the held navigation as state; this answers it
    setClosing(false);
  }, [closing, blocked, blocker]);
  return (
    <LeaveDialog
      open={blocked && !closing}
      onStay={() => blocker.reset?.()}
      onLeave={() => {
        forgetUnsavedChanges();
        blocker.proceed?.();
      }}
    />
  );
}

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
  // The dialog also reports itself closed right after the confirmation.
  const leaving = useRef(false);
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={(next) => {
        if (!next && !leaving.current) onStay();
        leaving.current = false;
      }}
      title={t("form.leave.title")}
      description={t("form.leave.body")}
      confirmLabel={t("form.leave.confirm")}
      cancelLabel={t("form.leave.stay")}
      onConfirm={() => {
        leaving.current = true;
        onLeave();
      }}
    />
  );
}
