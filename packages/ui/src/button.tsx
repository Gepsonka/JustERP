import * as React from "react";
import { cn } from "./cn.js";

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "default" | "outline" | "ghost" | "destructive";
}

export function Button({ variant = "default", className, ...props }: ButtonProps): React.JSX.Element {
  return (
    <button
      className={cn(
        "inline-flex items-center justify-center rounded-md px-4 py-2 text-sm font-medium",
        "bg-background text-foreground border border-border",
        "disabled:opacity-50 disabled:pointer-events-none",
        variant === "destructive" && "bg-red-600 text-white border-transparent",
        className,
      )}
      {...props}
    />
  );
}
