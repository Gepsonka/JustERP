import { defineFrontendModule } from "@justerp/engine";
import { EventTypesWidget } from "./EventTypesWidget.js";
import { WebhookDeliveriesPanel } from "./WebhookDeliveriesPanel.js";

export default defineFrontendModule({
  name: "core",
  widgets: {
    "core.WebhookSubscription.event_types": EventTypesWidget,
  },
  slots: {
    "core.WebhookSubscription.form.footer": WebhookDeliveriesPanel,
  },
  routes: [],
  actions: [],
  navigation: [],
});
