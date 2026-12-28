from erp_core.definitions import Check, Data, Entity, Index, Json, Naming, Stored


class LabelTemplate(Entity):
    """Label template (issue #90). Two kinds of rows share the table:

    - a template the tenant made: `content` is the whole definition;
    - the tenant's changes to a template a module ships: `base_key` names it
      ("inventory.item") and `content` holds only the differences, so an update
      of the module still reaches the tenant. Deleting the row resets it.

    The `validate` hook (erp_labels.store) checks `content` on every write path.
    """

    table = "labels.label_template"
    submittable = False
    people_only = True
    naming = Naming(series="LTP-.#####")
    title_field = "title"
    search_fields = ["name", "title", "entity_key"]

    title = Data(required=True, in_list_view=True, in_filter=True)
    entity_key = Data(label="Entity", required=True, in_list_view=True, in_filter=True)
    base_key = Data(
        label="Shipped template",
        in_list_view=True,
        help="Set when this row changes a template that a module ships",
    )
    content = Json(required=True, column=Stored(default={}))
    disabled = Check(
        default=False,
        in_list_view=True,
        in_filter=True,
        help="Not offered when printing",
    )

    checks = {
        "ck_label_template_title_length": "char_length(title) BETWEEN 1 AND 200",
        "ck_label_template_content_object": "jsonb_typeof(content) = 'object'",
    }

    indexes = [
        Index(
            "uq_label_template_base_key",
            "base_key",
            unique=True,
            where="deleted_at IS NULL AND base_key IS NOT NULL",
        ),
        Index("ix_label_template_entity", "entity_key", where="deleted_at IS NULL"),
    ]
