from erp_core.definitions import Check, Data, Entity, MultiSelect, Naming, Stored


class WebhookSubscription(Entity):
    table = "webhooks.webhook_subscription"
    label = "Webhook subscription"
    submittable = False
    people_only = True
    naming = Naming(series="WH-.#####")
    title_field = "title"
    search_fields = ["title", "target_url"]

    title = Data(label="Subscription title", required=True, in_list_view=True, in_filter=True)
    target_url = Data(label="Target URL", required=True, in_list_view=True)
    event_types = MultiSelect(required=True, in_list_view=True, column=Stored(default=[]))
    active = Check(default=True, in_list_view=True, in_filter=True)
