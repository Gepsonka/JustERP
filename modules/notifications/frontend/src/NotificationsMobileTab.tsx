import type { JSX } from "react";
import { useNavigate } from "react-router-dom";
import { Bell } from "lucide-react";
import { useFeature, useI18n } from "@justerp/engine";

/**
 * Bottom-bar alerts tab for narrow viewports (issues #54, #225). Contributed by the notifications
 * module through the `app.mobile.tabs` slot, so a build without the module shows no tab and makes
 * no inbox request. It opens the inbox page; the label comes from the kernel catalog.
 */
export function NotificationsMobileTab(): JSX.Element | null {
  const navigate = useNavigate();
  const { t } = useI18n();
  const { available } = useFeature("notifications.inbox");
  if (!available) return null;
  return (
    <button
      type="button"
      aria-label={t("shell.nav.mobile_alerts")}
      onClick={() => navigate("/app/notifications")}
      className="flex min-h-[44px] flex-1 flex-col items-center justify-center gap-0.5 text-xs text-muted-foreground"
    >
      <Bell className="size-5" aria-hidden="true" />
      {t("shell.nav.mobile_alerts")}
    </button>
  );
}
