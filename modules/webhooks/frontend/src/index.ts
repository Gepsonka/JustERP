import { defineFrontendModule } from "@justerp/engine";
import { EventTypesWidget } from "./EventTypesWidget.js";
import { WebhookDeliveriesPanel } from "./WebhookDeliveriesPanel.js";

export default defineFrontendModule({
  name: "webhooks",
  widgets: {
    "webhooks.WebhookSubscription.event_types": EventTypesWidget,
  },
  slots: {
    "webhooks.WebhookSubscription.form.footer": WebhookDeliveriesPanel,
  },
  routes: [],
  actions: [],
  navigation: [],
});
