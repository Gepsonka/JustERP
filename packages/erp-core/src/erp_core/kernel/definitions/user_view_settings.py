from erp_core.definitions import Data, Entity, Index, Json, Stored


class UserViewSettings(Entity):
    table = "core.user_view_settings"
    submittable = False
    people_only = True

    # Users are no entity, so a link cannot name them.
    user_id = Data(label="User", required=True, in_list_view=True, column=Stored(type="uuid"))
    entity_key = Data(label="Entity", required=True, in_list_view=True)
    view_type = Data(required=True, in_list_view=True)
    settings = Json(column=Stored(default={}))

    checks = {
        "ck_user_view_settings_view_type_length": "char_length(view_type) BETWEEN 1 AND 32",
        "ck_user_view_settings_settings_object": "jsonb_typeof(settings) = 'object'",
    }

    indexes = [
        Index("ux_user_view_settings_owner", "user_id", "entity_key", "view_type", unique=True),
    ]
