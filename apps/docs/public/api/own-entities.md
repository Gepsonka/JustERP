---
title: Making your own entities
sidebar_position: 4
---

A company can add record types of its own, for example vehicles or
contracts, without a module and without a restart. For now this works
through the API; pages for it follow. What you make has forms, lists, filters,
search, rows, numbering, submit and cancel, comments, files and a history, and the
[generic API](conventions.md) serves it like any other record type. Only your
company sees it.

## From draft to use

1. **Create a draft** with `POST /api/v1/entity-definitions`. It is saved, whatever
   is wrong with it, and nobody can use it yet.
2. **Check** it with `POST /api/v1/entity-definitions/{key}/check`. The answer lists
   every problem with the place where it is, what applying would change, and
   what will be slow.
3. **Apply** it with `POST /api/v1/entity-definitions/{key}/apply` and the `version`
   that you checked. If somebody saved the draft since, the answer is a 409
   and nothing happens. Otherwise the entity is in use at once.

```http
POST /api/v1/entity-definitions
Content-Type: application/json

{
  "definition": {
    "entity": "Vehicle",
    "label": "Vehicle",
    "title_field": "title",
    "search_fields": ["title"],
    "naming": { "series": "VEH-.####" },
    "fields": [
      { "name": "title", "type": "data", "label": "Title", "required": true, "in_list_view": true },
      { "name": "plate", "type": "data", "label": "Plate", "unique": true, "in_filter": true },
      { "name": "driver", "type": "link", "label": "Driver", "target": "crm.Contact" }
    ]
  },
  "permissions": [{ "role": "Sales User", "rights": ["read", "write", "create"] }]
}
```

The key is `custom.` and the name: `custom.Vehicle`. Its records are at
`/api/v1/resource/custom.Vehicle`. The name can change until the first apply.

A definition has the options that a [module's entity](../authoring/entities.md) has.
`GET /api/v1/entity-definitions/schema` gives them as JSON Schema. Some need a module
and are refused with the reason: checks in SQL, ledgers, computed fields, settings
pages and tables of its own.

**Rows** are an entity with `is_child: true`. Apply it first, then give the document a
field of the type `table` with the target `custom.<Name>`.

## Links

A field of the type `link` can point to a shipped record type or to one of your own. The
other way round, a [custom field](../administration/custom-fields.md) of a shipped
record type can point to yours:

```http
POST /api/v1/meta/crm.Customer/custom-fields

{ "name": "vehicle", "type": "link", "label": "Vehicle", "target": "custom.Vehicle" }
```

A record that something links to cannot be deleted.

## Who may do what

- **Making entities:** administrators, and the roles they name with
  `PUT /api/v1/entity-definitions/access`. A [service account](service-accounts.md) needs
  a scope on `custom.entities`.
- **Seeing the records:** only administrators, until the definition's `permissions`
  name other roles. After the first apply only an administrator can change what decides
  who sees what: the permissions, `people_only`, the permission level of a field,
  `ignore_user_permissions` of a link, and a series that shows a field with a permission level.
  Nor can anybody else remove a field that has such a setting, or add a removed one
  again with another.
- **Before the first apply** whoever may make entities decides all of this, also in a
  draft that an administrator prepared. If a setting has to stay as it is, apply the
  entity yourself.
  A service account never counts as an administrator here.

## Changing one that is in use

`PUT /api/v1/entity-definitions/{key}` saves a new draft beside the version in use.
New fields, texts and options that fit all records can be applied at any time.
What the records would not survive waits until there are none: removing a field,
another type or target, making a field required or unique, fewer choices, a shorter length,
another currency field. The check says so. It also says when a new link would hide the
existing records from people who may see only certain records of its target. Somebody who saves a record in the
moment of an apply gets a 409 and saves again.

`GET /api/v1/entity-definitions/{key}/versions` lists what was in use,
`GET /api/v1/entity-definitions/{key}/versions/{version}` shows one of them, and
`POST /api/v1/entity-definitions/{key}/restore` makes an old version the draft again.

## Numbers

Without a `naming` the records are called `VEHICLE_00001`, `VEHICLE_00002` and so on.
A series of your own must not be able to count together with that of another
record type of the company; the check names the other one.

## Limits

- A company can make 200 entities, a definition can have 200,000 characters and a
  field 500 choices. Whoever runs the installation can change that.
- An entity has at most three `unique` fields.
- Lists filter and sort fast by up to 8 texts, 6 numbers, 4 dates, 2 points in time and
  8 links. More work too, but slower; the check names them. After a change, a field is
  slower until the system has prepared the existing records.
- A `datetime` on 9999-12-31 or in the year 1 counts as empty in filters, sorts and
  reports; the record keeps it. For "until further notice" use a `date`, where 9999-12-31
  is a day like any other.
- A text that lists use holds at most 500 characters.
- Not possible yet: deleting an entity, approval steps, labels, webhooks, and the exports
  and the anonymization of [personal data](../administration/compliance.md). Those name
  the entities they leave out: look through these by hand.
- The messages of the check are in English only.
