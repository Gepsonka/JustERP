from erp_core.definitions import Check, Entity, Naming, Text


class Note(Entity):
    table = "notes.note"
    submittable = False
    people_only = False  # a scope may open it to programs
    naming = Naming(series="NOTE-.#####")
    title_field = "title"
    search_fields = ["title"]

    title = Text(required=True, in_list_view=True, in_filter=True)
    body = Text()
    is_pinned = Check(default=False, in_list_view=True)
