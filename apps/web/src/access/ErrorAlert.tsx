import { ApiError } from "@justerp/engine";
import type { JSX } from "react";

/** Why the server refused: its detail says more than the title. */
export function ErrorAlert({ error }: { error: Error | null }): JSX.Element | null {
  if (error === null) return null;
  return (
    <p role="alert" className="text-sm text-destructive">
      {(error instanceof ApiError ? error.detail : null) ?? error.message}
    </p>
  );
}
