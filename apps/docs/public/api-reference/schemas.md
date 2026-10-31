---
title: "Schemas"
sidebar_position: 3
---

<!--
GENERATED — do not edit by hand. Regenerate with:
`uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py`
-->

# Schemas

Component schemas of the global OpenAPI document (`GET /openapi.json`). Tenant documents add per-entity `Create`/`Update` models that carry the tenant's custom fields — see the [API guide](../api/index.md).

## `CompiledEntity`

Type: `object`

Required: `key`, `module`, `table`, `label`, `metadata_version`

| Property | Type |
| --- | --- |
| `fields` | `array[CompiledField]` |
| `is_child` | `boolean` |
| `is_submittable` | `boolean` |
| `key` | `string` |
| `label` | `string` |
| `metadata_version` | `integer` |
| `module` | `string` |
| `naming` | `object \| null` |
| `search_fields` | `array[string]` |
| `singleton` | `boolean` |
| `table` | `string` |
| `title_field` | `string \| null` |
| `views` | `object` |

## `CompiledField`

Type: `object`

Required: `name`, `type`, `label`, `storage`, `module`

| Property | Type |
| --- | --- |
| `allow_on_submit` | `boolean` |
| `default` | `JsonValue` |
| `depends_on` | `string \| null` |
| `in_filter` | `boolean` |
| `in_list_view` | `boolean` |
| `label` | `string` |
| `module` | `string` |
| `name` | `string` |
| `options` | `object \| null` |
| `permlevel` | `integer` |
| `read_only` | `boolean` |
| `required` | `boolean` |
| `storage` | `string` |
| `target` | `string \| null` |
| `type` | `string` |
| `unique` | `boolean` |

## `CompiledView`

Type: `object`

Required: `key`, `view_type`, `layout`

| Property | Type |
| --- | --- |
| `key` | `string` |
| `layout` | `array[object]` |
| `view_type` | `string` |

## `CustomFieldCreate`

Type: `object`

Required: `name`, `type`, `label`

| Property | Type |
| --- | --- |
| `help_text` | `string \| null` |
| `in_filter` | `boolean \| null` |
| `in_list_view` | `boolean` |
| `label` | `string` |
| `name` | `string` |
| `options` | `array[string] \| null` |
| `required` | `boolean` |
| `type` | `string` |

## `CustomFieldPatch`

Type: `object`

| Property | Type |
| --- | --- |
| `help_text` | `string \| null` |
| `in_filter` | `boolean \| null` |
| `in_list_view` | `boolean \| null` |
| `label` | `string \| null` |
| `options` | `array[string] \| null` |
| `required` | `boolean \| null` |

## `CustomFieldResponse`

Type: `object`

Required: `name`, `type`, `label`

| Property | Type |
| --- | --- |
| `help_text` | `string \| null` |
| `in_filter` | `boolean` |
| `in_list_view` | `boolean` |
| `label` | `string` |
| `name` | `string` |
| `options` | `array[string] \| null` |
| `orphaned` | `boolean` |
| `required` | `boolean` |
| `type` | `string` |

## `HTTPValidationError`

Type: `object`

| Property | Type |
| --- | --- |
| `detail` | `array[ValidationError]` |

## `JsonValue`

Type: `string | integer | number | boolean | array[JsonValue] | object | null`

## `NavigationEntryOut`

Type: `object`

Required: `section`, `label`, `path`

| Property | Type |
| --- | --- |
| `icon` | `string \| null` |
| `label` | `string` |
| `path` | `string` |
| `section` | `string` |
| `singleton` | `boolean \| null` |

## `NavigationResponse`

Type: `object`

Required: `navigation`

| Property | Type |
| --- | --- |
| `enabled_modules` | `array[string]` |
| `navigation` | `array[NavigationEntryOut]` |

## `PreferencesPut`

Type: `object`

| Property | Type |
| --- | --- |
| `columns` | `array[string] \| null` |
| `default_sort` | `SortSpec \| null` |
| `saved_filters` | `array[SavedFilter]` |

## `PreferencesResponse`

Type: `object`

| Property | Type |
| --- | --- |
| `columns` | `array[string] \| null` |
| `default_sort` | `SortSpec \| null` |
| `saved_filters` | `array[SavedFilter]` |

## `SavedFilter`

Type: `object`

Required: `name`, `filter`

| Property | Type |
| --- | --- |
| `filter` | `object` |
| `name` | `string` |

## `SortSpec`

Type: `object`

Required: `field`

| Property | Type |
| --- | --- |
| `direction` | `string` |
| `field` | `string` |

## `SwitchTenantRequest`

Type: `object`

Required: `tenant_id`

| Property | Type |
| --- | --- |
| `tenant_id` | `string (uuid)` |

## `TenantMembership`

Type: `object`

Required: `id`, `name`, `slug`, `current`

| Property | Type |
| --- | --- |
| `current` | `boolean` |
| `id` | `string (uuid)` |
| `name` | `string` |
| `slug` | `string` |

## `ValidationError`

Type: `object`

Required: `loc`, `msg`, `type`

| Property | Type |
| --- | --- |
| `ctx` | `object` |
| `input` | `object` |
| `loc` | `array[string \| integer]` |
| `msg` | `string` |
| `type` | `string` |
