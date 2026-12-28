import { useI18n } from "@justerp/engine";
import type { JSX } from "react";

/** What keeps this server from signing: no key, a broken one, or another one than before. */
export type KeyProblem = "key_missing" | "key_invalid" | "secret_unreadable";

export function KeyNotice({ problem }: { problem: KeyProblem }): JSX.Element {
  const { t } = useI18n();
  return (
    <p
      role="status"
      className="rounded-md border border-border bg-warning-soft p-3 text-sm text-warning-soft-foreground"
    >
      {t(`webhooks.error.${problem}`)}
    </p>
  );
}
