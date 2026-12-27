import type { JSX } from "react";
import { useUiText } from "../text.js";

/** The name of a dialog's or sheet's close button, in the reader's language. */
export function CloseLabel(): JSX.Element {
  const { t } = useUiText();
  return <>{t("access.common.close")}</>;
}
