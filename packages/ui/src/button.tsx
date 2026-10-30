import * as React from "react";
import { cn } from "./cn.js";

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "default" | "outline" | "ghost" | "destructive";
}

export function Button({
  variant = "default",
  className,
  ...props
}: ButtonProps): React.JSX.Element {
  return (
    <button
      className={cn(
        "inline-flex items-center justify-center rounded-md px-4 py-2 text-sm font-medium border",
        "disabled:opacity-50 disabled:pointer-events-none",
        // One color set per variant: stacking both would let the stylesheet
        // order (not the variant) decide which color wins.
        variant === "destructive"
          ? "bg-destructive text-destructive-foreground border-transparent"
          : "bg-background text-foreground border-border",
        className,
      )}
      {...props}
    />
  );
}
