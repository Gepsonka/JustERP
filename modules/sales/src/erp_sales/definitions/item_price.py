from erp_core.definitions import (
    Columns,
    Currency,
    Data,
    Date,
    Entity,
    FormView,
    Index,
    Link,
    ListView,
    Naming,
    Section,
    Tab,
    descending,
)


class ItemPrice(Entity):
    """Item Price: the default selling rate of one item in one currency
    (issue #48). The `sales.pricing` service reads these rows when a
    document line leaves `rate` empty: the latest row for the item and
    the document currency whose validity range covers the pricing date
    wins (`valid_from` empty means since forever; `valid_until` empty
    means no end). Tenants replace the service to price differently
    (contracts, price lists); this entity is the simple default.
    """

    table = "sales.item_price"
    submittable = False
    naming = Naming(series="SAL-PRI-.#####")
    title_field = "name"
    search_fields = ["name", "item", "currency_code"]

    item = Link("inventory.Item", required=True, in_list_view=True, in_filter=True)
    currency_code = Data(
        label="Currency",
        required=True,
        default="USD",
        in_list_view=True,
        in_filter=True,
    )
    price = Currency(
        required=True,
        in_list_view=True,
        currency_field="currency_code",
        unit_price=True,
    )
    valid_from = Date(in_list_view=True)
    valid_until = Date()

    checks = {
        "ck_item_price_positive": "price > 0",
        "ck_item_price_range": (
            "valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from"
        ),
    }

    indexes = [
        # The pricing lookup: the latest start on or before the pricing date.
        Index("ix_item_price_lookup", "item", "currency_code", "valid_from"),
    ]


class ItemPriceForm(FormView):
    entity = ItemPrice

    tab_details = Tab("Details")
    sec_main = Section(
        ItemPrice.item,
        ItemPrice.currency_code,
        ItemPrice.price,
        ItemPrice.valid_from,
        ItemPrice.valid_until,
        columns=2,
    )


class ItemPriceList(ListView):
    entity = ItemPrice

    tbl_item_prices = Columns(
        ItemPrice.item,
        ItemPrice.currency_code,
        ItemPrice.price,
        ItemPrice.valid_from,
        sort=descending("modified_at"),
    )
