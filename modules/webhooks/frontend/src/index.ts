import { defineFrontendModule, registerModuleCatalogs, type CatalogLoader } from "@justerp/engine";
import { EventTypesWidget } from "./EventTypesWidget.js";
import { WebhookDeliveriesPanel } from "./WebhookDeliveriesPanel.js";

registerModuleCatalogs(
  "webhooks",
  import.meta.glob("../../src/erp_webhooks/i18n/*.json") as Record<string, CatalogLoader>,
);

export default defineFrontendModule({
  name: "webhooks",
  widgets: {
    "webhooks.WebhookSubscription.event_types": EventTypesWidget,
  },
  slots: {
    "webhooks.WebhookSubscription.form.footer": WebhookDeliveriesPanel,
  },
  routes: [],
  navigation: [],
});
