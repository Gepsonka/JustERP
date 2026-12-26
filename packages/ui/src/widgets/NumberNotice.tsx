import type { JSX } from "react";

/** How a pasted number was read that can mean two things, or why it was not taken. */
export function NumberNotice({ text }: { text: string | null }): JSX.Element | null {
  if (text === null) return null;
  return (
    <p role="status" className="text-sm text-muted-foreground">
      {text}
    </p>
  );
}
