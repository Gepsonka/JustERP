import type * as React from "react";
import { cn } from "../cn.js";
import { Badge, type BadgeProps } from "./ui/badge.js";

export type StatusTone = "success" | "info" | "warning" | "danger" | "neutral";

const toneToVariant: Record<StatusTone, BadgeProps["variant"]> = {
  success: "success",
  info: "info",
  warning: "warning",
  danger: "danger",
  neutral: "secondary",
};

export interface StatusBadgeProps extends Omit<BadgeProps, "variant"> {
  tone?: StatusTone;
}

function StatusBadge({
  tone = "neutral",
  className,
  ...props
}: StatusBadgeProps): React.JSX.Element {
  return <Badge variant={toneToVariant[tone]} className={cn(className)} {...props} />;
}

export { StatusBadge };
