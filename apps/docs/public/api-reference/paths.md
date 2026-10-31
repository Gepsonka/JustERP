---
title: "REST endpoints"
sidebar_position: 2
---

<!--
GENERATED — do not edit by hand. Regenerate with:
`uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py`
-->

# REST endpoints

Every path of the global OpenAPI document (`GET /openapi.json`). Per-tenant differences — grant-gated operations, custom fields, module routes — are described in the [API guide](../api/index.md).

OpenAPI version: `3.1.0`.

## `/api/v1/me`

### `GET /api/v1/me`

Me

Operation ID: `me_api_v1_me_get`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

## `/api/v1/meta/navigation`

### `GET /api/v1/meta/navigation`

Read Navigation

Operation ID: `read_navigation_api_v1_meta_navigation_get`

Tags: `meta`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `304` | Navigation unchanged (ETag match) |

## `/api/v1/meta/{entity}`

### `GET /api/v1/meta/{entity}`

Read Entity Metadata

Operation ID: `read_entity_metadata_api_v1_meta__entity__get`

Tags: `meta`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `304` | Compiled metadata unchanged (ETag match) |
| `404` | Unknown entity |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/custom-fields`

### `GET /api/v1/meta/{entity}/custom-fields`

List the tenant's custom fields for one entity

Operation ID: `list_custom_fields_api_v1_meta__entity__custom_fields_get`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Missing the entity read grant. |
| `404` | Unknown entity. |
| `422` | Validation Error |

### `POST /api/v1/meta/{entity}/custom-fields`

Add a tenant custom field

Operation ID: `create_custom_field_api_v1_meta__entity__custom_fields_post`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

Request body: `CustomFieldCreate`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Invalid name, type, label, or options. |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity. |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/custom-fields/{field_name}`

### `PATCH /api/v1/meta/{entity}/custom-fields/{field_name}`

Update a tenant custom field (type and name are immutable)

Operation ID: `update_custom_field_api_v1_meta__entity__custom_fields__field_name__patch`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `field_name` | path | yes | `string` |

Request body: `CustomFieldPatch`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Invalid label, options, or flags. |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity or field. |
| `422` | Validation Error |

### `DELETE /api/v1/meta/{entity}/custom-fields/{field_name}`

Deactivate a tenant custom field (stored values stay)

Operation ID: `delete_custom_field_api_v1_meta__entity__custom_fields__field_name__delete`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `field_name` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity or field. |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/views/{view_type}`

### `GET /api/v1/meta/{entity}/views/{view_type}`

Read Entity View

Operation ID: `read_entity_view_api_v1_meta__entity__views__view_type__get`

Tags: `meta`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `view_type` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `304` | Compiled view unchanged (ETag match) |
| `404` | Unknown entity or view type |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/views/{view_type}/preferences`

### `GET /api/v1/meta/{entity}/views/{view_type}/preferences`

Read the caller's view preferences (column order, filters, sort)

Operation ID: `read_preferences_api_v1_meta__entity__views__view_type__preferences_get`

Tags: `preferences`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `view_type` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown entity or view type. |
| `422` | Validation Error |

### `PUT /api/v1/meta/{entity}/views/{view_type}/preferences`

Replace the caller's view preferences

Operation ID: `write_preferences_api_v1_meta__entity__views__view_type__preferences_put`

Tags: `preferences`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `view_type` | path | yes | `string` |

Request body: `PreferencesPut`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Unknown field, bad filter, or oversized payload. |
| `404` | Unknown entity or view type. |
| `422` | Validation Error |

## `/api/v1/openapi.json`

### `GET /api/v1/openapi.json`

Read Tenant Openapi

Operation ID: `read_tenant_openapi_api_v1_openapi_json_get`

Tags: `meta`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `304` | Document unchanged (ETag match) |

## `/api/v1/resource/{entity}`

### `GET /api/v1/resource/{entity}`

List Resources

Operation ID: `list_resources_api_v1_resource__entity__get`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `filters` | query | no | `string \| null` |
| `fields` | query | no | `string \| null` |
| `order_by` | query | no | `string \| null` |
| `limit` | query | no | `integer` |
| `cursor` | query | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad filter, fields, order_by, limit or cursor |
| `404` | Unknown entity |
| `422` | Validation Error |

### `POST /api/v1/resource/{entity}`

Create Resource

Operation ID: `create_resource_api_v1_resource__entity__post`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Validation failed |
| `404` | Unknown entity |
| `422` | Validation Error |

## `/api/v1/resource/{entity}/aggregate`

### `GET /api/v1/resource/{entity}/aggregate`

Aggregate Resources

Operation ID: `aggregate_resources_api_v1_resource__entity__aggregate_get`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `group_by` | query | yes | `string` |
| `measure` | query | no | `string` |
| `field` | query | no | `string \| null` |
| `bucket` | query | no | `string \| null` |
| `limit` | query | no | `integer` |
| `filters` | query | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad group_by, measure, field, bucket, limit or filters |
| `404` | Unknown entity |
| `422` | Validation Error |

## `/api/v1/resource/{entity}/bulk`

### `POST /api/v1/resource/{entity}/bulk`

Bulk Resources

Operation ID: `bulk_resources_api_v1_resource__entity__bulk_post`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `atomic` | query | no | `boolean` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad mode, too many items, or an item failed (atomic) |
| `404` | Unknown entity |
| `409` | An item is stale or conflicts (atomic) |
| `422` | Validation Error |

## `/api/v1/resource/{entity}/search`

### `GET /api/v1/resource/{entity}/search`

Search Resources

Operation ID: `search_resources_api_v1_resource__entity__search_get`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `q` | query | no | `string` |
| `limit` | query | no | `integer` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad q, limit or unknown entity |
| `404` | Unknown entity |
| `422` | Validation Error |

## `/api/v1/resource/{entity}/{document_id}`

### `GET /api/v1/resource/{entity}/{document_id}`

Get Resource

Operation ID: `get_resource_api_v1_resource__entity___document_id__get`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown entity or document |
| `422` | Validation Error |

### `PATCH /api/v1/resource/{entity}/{document_id}`

Patch Resource

Operation ID: `patch_resource_api_v1_resource__entity___document_id__patch`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Validation failed or version missing |
| `404` | Unknown entity or document |
| `409` | Stale version or non-editable document |
| `422` | Validation Error |

### `DELETE /api/v1/resource/{entity}/{document_id}`

Delete Resource

Operation ID: `delete_resource_api_v1_resource__entity___document_id__delete`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Missing version or submitted document |
| `404` | Unknown entity or document |
| `409` | Stale version |
| `422` | Validation Error |

## `/api/v1/resource/{entity}/{document_id}/actions/{action}`

### `POST /api/v1/resource/{entity}/{document_id}/actions/{action}`

Run Lifecycle Action

Operation ID: `run_lifecycle_action_api_v1_resource__entity___document_id__actions__action__post`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |
| `action` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Wrong state, non-submittable entity or bad version |
| `404` | Unknown entity, document or action |
| `409` | Stale version or name clash on amend |
| `422` | Validation Error |

## `/api/v1/resource/{entity}/{document_id}/comments`

### `GET /api/v1/resource/{entity}/{document_id}/comments`

List Resource Comments

Operation ID: `list_resource_comments_api_v1_resource__entity___document_id__comments_get`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |
| `limit` | query | no | `integer` |
| `cursor` | query | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad limit or cursor |
| `404` | Unknown entity or document |
| `422` | Validation Error |

### `POST /api/v1/resource/{entity}/{document_id}/comments`

Create Resource Comment

Operation ID: `create_resource_comment_api_v1_resource__entity___document_id__comments_post`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Validation failed |
| `404` | Unknown entity or document |
| `422` | Validation Error |

## `/api/v1/resource/{entity}/{document_id}/comments/{comment_id}`

### `PATCH /api/v1/resource/{entity}/{document_id}/comments/{comment_id}`

Patch Resource Comment

Operation ID: `patch_resource_comment_api_v1_resource__entity___document_id__comments__comment_id__patch`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |
| `comment_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Validation failed |
| `404` | Unknown entity, document or comment |
| `422` | Validation Error |

### `DELETE /api/v1/resource/{entity}/{document_id}/comments/{comment_id}`

Delete Resource Comment

Operation ID: `delete_resource_comment_api_v1_resource__entity___document_id__comments__comment_id__delete`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |
| `comment_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown entity, document or comment |
| `422` | Validation Error |

## `/api/v1/resource/{entity}/{document_id}/mentionable`

### `GET /api/v1/resource/{entity}/{document_id}/mentionable`

List Resource Mentionable

Operation ID: `list_resource_mentionable_api_v1_resource__entity___document_id__mentionable_get`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |
| `q` | query | no | `string \| null` |
| `limit` | query | no | `integer` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad q or limit |
| `404` | Unknown entity or document |
| `422` | Validation Error |

## `/api/v1/resource/{entity}/{document_id}/timeline`

### `GET /api/v1/resource/{entity}/{document_id}/timeline`

Get Timeline

Operation ID: `get_timeline_api_v1_resource__entity___document_id__timeline_get`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |
| `limit` | query | no | `integer` |
| `cursor` | query | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad limit or cursor |
| `404` | Unknown entity or document |
| `422` | Validation Error |

## `/api/v1/session/switch-tenant`

### `POST /api/v1/session/switch-tenant`

Switch the active tenant

Operation ID: `switch_tenant_api_v1_session_switch_tenant_post`

Tags: `session`

Request body: `SwitchTenantRequest`

| Status | Description |
| --- | --- |
| `204` | Active tenant switched. |
| `401` | Missing/invalid token, or a service account. |
| `403` | Not a member of the requested tenant. |
| `422` | Request body is not a valid tenant id. |

## `/api/v1/session/tenants`

### `GET /api/v1/session/tenants`

List the caller's tenant memberships

Operation ID: `list_tenants_api_v1_session_tenants_get`

Tags: `session`

| Status | Description |
| --- | --- |
| `200` | Membership list (possibly empty for service accounts). |
| `401` | Missing or invalid token. |

## `/api/v1/settings/{entity}`

### `GET /api/v1/settings/{entity}`

Read Settings

Operation ID: `read_settings_api_v1_settings__entity__get`

Tags: `settings`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Not a singleton entity |
| `404` | Unknown entity |
| `422` | Validation Error |

### `PATCH /api/v1/settings/{entity}`

Patch Settings

Operation ID: `patch_settings_api_v1_settings__entity__patch`

Tags: `settings`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Validation failed or version missing |
| `404` | Unknown entity |
| `409` | Stale version |
| `422` | Validation Error |

## `/health`

### `GET /health`

Health

Operation ID: `health_health_get`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
