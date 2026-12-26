/**
 * A button that stays focused while it cannot be used. A `disabled` one
 * drops the keyboard focus to the top of the page the moment it is pressed.
 */
import { Button } from "@justerp/ui";
import type { ComponentProps, JSX } from "react";

export function KeepFocusButton({
  disabled = false,
  onClick,
  ...props
}: ComponentProps<typeof Button>): JSX.Element {
  return (
    <Button
      type="button"
      {...props}
      aria-disabled={disabled}
      onClick={disabled ? undefined : onClick}
      className="aria-disabled:pointer-events-none aria-disabled:opacity-50"
    />
  );
}
