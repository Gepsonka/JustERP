import * as React from "react";
import { cn } from "../../cn.js";

// Deviation from stock shadcn: phone widths (`max-md:`) get 44px touch targets
// and 16px control text (iOS zooms the page into smaller inputs).

export type InputProps = React.InputHTMLAttributes<HTMLInputElement>;

const Input = React.forwardRef<HTMLInputElement, InputProps>(
  ({ className, type, ...props }, ref) => (
    <input
      ref={ref}
      type={type}
      className={cn(
        "flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm transition-colors file:border-0 file:bg-transparent file:text-sm file:font-medium file:text-foreground placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background disabled:cursor-not-allowed disabled:opacity-50 max-md:min-h-[44px] max-md:text-base",
        className,
      )}
      {...props}
    />
  ),
);
Input.displayName = "Input";

export { Input };
