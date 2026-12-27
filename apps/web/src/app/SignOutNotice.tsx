import { useI18n } from "@justerp/engine";
import { useEffect, useState, type JSX } from "react";
import { useSignOutPending } from "./pendingSignOut.js";

/** A sign-out is usually confirmed long before this; only a longer wait is worth a word. */
const PATIENCE_MS = 2_000;

/** On the sign-in page: the session on the server has not ended yet, and later that it has. */
export function SignOutNotice(): JSX.Element {
  const { t } = useI18n();
  const pending = useSignOutPending();
  const [told, setTold] = useState(false);

  useEffect(() => {
    if (!pending) return;
    const timer = setTimeout(() => setTold(true), PATIENCE_MS);
    return () => clearTimeout(timer);
  }, [pending]);

  // The region is there from the start, so that screen readers read what comes into it.
  return (
    <div role="status">
      {told && (
        <p className="mt-4 rounded-md bg-warning-soft px-3 py-2 text-sm text-warning-soft-foreground">
          {pending ? (
            <>
              <strong className="block font-semibold">{t("auth.sign_out.pending_title")}</strong>
              {t("auth.sign_out.pending_body")}
            </>
          ) : (
            t("auth.sign_out.confirmed")
          )}
        </p>
      )}
    </div>
  );
}
