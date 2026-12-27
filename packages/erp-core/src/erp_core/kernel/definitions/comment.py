from erp_core.definitions import (
    Data,
    DateTime,
    DynamicLink,
    Entity,
    Index,
    Json,
    LongText,
    Naming,
    Stored,
    descending,
)


class Comment(Entity):
    table = "core.comment"
    submittable = False
    people_only = True
    naming = Naming(series="COMM-.#####")

    reference_entity = Data(required=True, in_list_view=True)
    reference_id = DynamicLink(
        label="Reference document",
        required=True,
        in_list_view=True,
        entity_field="reference_entity",
    )
    body = LongText(required=True, in_list_view=True)
    mentions = Json(column=Stored(default=[]))
    edited_at = DateTime(read_only=True)

    checks = {"ck_comment_body_length": "char_length(body) BETWEEN 1 AND 10000"}

    indexes = [
        # The comments of one document, newest first.
        Index(
            "ix_comment_reference",
            "reference_entity",
            "reference_id",
            descending("created_at"),
            descending("id"),
        ),
    ]
