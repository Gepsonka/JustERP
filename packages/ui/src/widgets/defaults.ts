import type { FrontendRegistry } from "@justerp/engine";
import { AttachmentWidget, ImageWidget } from "./AttachmentWidget.js";
import { CheckWidget } from "./CheckWidget.js";
import { ComputedWidget } from "./ComputedWidget.js";
import { DataWidget } from "./DataWidget.js";
import { DateTimeWidget, DateWidget, TimeWidget } from "./DateWidgets.js";
import { DynamicLinkWidget } from "./DynamicLinkWidget.js";
import { IntWidget } from "./IntWidget.js";
import { JsonWidget } from "./JsonWidget.js";
import { LinkWidget } from "./LinkWidget.js";
import { MultiSelectWidget } from "./MultiSelectWidget.js";
import { CurrencyWidget, DecimalWidget, PercentWidget, QuantityWidget } from "./NumberWidget.js";
import { RichTextWidget } from "./RichTextWidget.js";
import { SelectWidget } from "./SelectWidget.js";
import { TableWidget } from "./TableWidget.js";
import { TextWidget } from "./TextWidget.js";

/**
 * Default widget for every data field type in ARCHITECTURE.md §7.2.
 * Layout-only types (`section`, `tab`, `column`) have no widget: the form
 * renderer handles them as containers.
 */
export function registerDefaultWidgets(registry: FrontendRegistry): void {
  registry.registerTypeDefault("data", DataWidget);
  registry.registerTypeDefault("text", TextWidget);
  registry.registerTypeDefault("long_text", TextWidget);
  registry.registerTypeDefault("rich_text", RichTextWidget);
  registry.registerTypeDefault("int", IntWidget);
  registry.registerTypeDefault("decimal", DecimalWidget);
  registry.registerTypeDefault("currency", CurrencyWidget);
  registry.registerTypeDefault("percent", PercentWidget);
  registry.registerTypeDefault("quantity", QuantityWidget);
  registry.registerTypeDefault("check", CheckWidget);
  registry.registerTypeDefault("date", DateWidget);
  registry.registerTypeDefault("datetime", DateTimeWidget);
  registry.registerTypeDefault("time", TimeWidget);
  registry.registerTypeDefault("select", SelectWidget);
  registry.registerTypeDefault("multi_select", MultiSelectWidget);
  registry.registerTypeDefault("link", LinkWidget);
  registry.registerTypeDefault("dynamic_link", DynamicLinkWidget);
  registry.registerTypeDefault("table", TableWidget);
  registry.registerTypeDefault("attachment", AttachmentWidget);
  registry.registerTypeDefault("image", ImageWidget);
  registry.registerTypeDefault("json", JsonWidget);
  registry.registerTypeDefault("computed", ComputedWidget);
}
