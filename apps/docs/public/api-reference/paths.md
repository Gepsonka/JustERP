---
title: "REST endpoints"
sidebar_position: 2
---

<!--
GENERATED — do not edit by hand. Regenerate with:
`uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py`
-->

# REST endpoints

Every path of the distribution OpenAPI document. Per-tenant differences — grant-gated operations and custom fields — are described in the [API guide](../api/index.md); each optional module's operations also have their own page (see the [reference index](index.md)).

OpenAPI version: `3.1.0`.

## `/api/v1/access/matrix`

### `GET /api/v1/access/matrix`

Get Matrix

Operation ID: `get_matrix_api_v1_access_matrix_get`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | query | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown entity. |
| `422` | Validation Error |

## `/api/v1/access/matrix/cells`

### `PUT /api/v1/access/matrix/cells`

Save Matrix Cell

Operation ID: `save_matrix_cell_api_v1_access_matrix_cells_put`

Tags: `access`

Request body: `MatrixCellSave`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Unknown role, bad level, or above the ceiling. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown entity. |
| `422` | Validation Error |

### `DELETE /api/v1/access/matrix/cells`

Reset Matrix Cell

Operation ID: `reset_matrix_cell_api_v1_access_matrix_cells_delete`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | query | yes | `string` |
| `role` | query | yes | `string` |
| `permlevel` | query | yes | `integer` |
| `if_owner` | query | no | `boolean` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown entity, or no tenant override. |
| `422` | Validation Error |

## `/api/v1/access/module-profiles`

### `GET /api/v1/access/module-profiles`

List Module Profiles

Operation ID: `list_module_profiles_api_v1_access_module_profiles_get`

Tags: `access`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Caller is not a tenant admin. |

### `POST /api/v1/access/module-profiles`

Create Module Profile

Operation ID: `create_module_profile_api_v1_access_module_profiles_post`

Tags: `access`

Request body: `ModuleProfileCreate`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Blank or duplicate name, or bad module name. |
| `403` | Caller is not a tenant admin. |
| `422` | Validation Error |

## `/api/v1/access/module-profiles/{profile_id}`

### `GET /api/v1/access/module-profiles/{profile_id}`

Get Module Profile

Operation ID: `get_module_profile_api_v1_access_module_profiles__profile_id__get`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `profile_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown module profile. |
| `422` | Validation Error |

### `PATCH /api/v1/access/module-profiles/{profile_id}`

Update Module Profile

Operation ID: `update_module_profile_api_v1_access_module_profiles__profile_id__patch`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `profile_id` | path | yes | `string (uuid)` |

Request body: `ModuleProfilePatch`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Duplicate name or bad module name. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown module profile. |
| `422` | Validation Error |

### `DELETE /api/v1/access/module-profiles/{profile_id}`

Delete Module Profile

Operation ID: `delete_module_profile_api_v1_access_module_profiles__profile_id__delete`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `profile_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown module profile. |
| `422` | Validation Error |

## `/api/v1/access/module-profiles/{profile_id}/members`

### `POST /api/v1/access/module-profiles/{profile_id}/members`

Assign Module Profile

Operation ID: `assign_module_profile_api_v1_access_module_profiles__profile_id__members_post`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `profile_id` | path | yes | `string (uuid)` |

Request body: `MemberBody`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Unknown user, or already assigned. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown module profile. |
| `422` | Validation Error |

## `/api/v1/access/module-profiles/{profile_id}/members/{user_id}`

### `DELETE /api/v1/access/module-profiles/{profile_id}/members/{user_id}`

Unassign Module Profile

Operation ID: `unassign_module_profile_api_v1_access_module_profiles__profile_id__members__user_id__delete`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `profile_id` | path | yes | `string (uuid)` |
| `user_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown module profile or assignment. |
| `422` | Validation Error |

## `/api/v1/access/role-profiles`

### `GET /api/v1/access/role-profiles`

List Role Profiles

Operation ID: `list_role_profiles_api_v1_access_role_profiles_get`

Tags: `access`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Caller is not a tenant admin. |

### `POST /api/v1/access/role-profiles`

Create Role Profile

Operation ID: `create_role_profile_api_v1_access_role_profiles_post`

Tags: `access`

Request body: `RoleProfileCreate`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Blank or duplicate name, or unknown role. |
| `403` | Caller is not a tenant admin. |
| `422` | Validation Error |

## `/api/v1/access/role-profiles/{profile_id}`

### `GET /api/v1/access/role-profiles/{profile_id}`

Get Role Profile

Operation ID: `get_role_profile_api_v1_access_role_profiles__profile_id__get`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `profile_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown role profile. |
| `422` | Validation Error |

### `PATCH /api/v1/access/role-profiles/{profile_id}`

Update Role Profile

Operation ID: `update_role_profile_api_v1_access_role_profiles__profile_id__patch`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `profile_id` | path | yes | `string (uuid)` |

Request body: `RoleProfilePatch`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Duplicate name or unknown role. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown role profile. |
| `422` | Validation Error |

### `DELETE /api/v1/access/role-profiles/{profile_id}`

Delete Role Profile

Operation ID: `delete_role_profile_api_v1_access_role_profiles__profile_id__delete`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `profile_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `400` | Its grants would remove the last active administrator. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown role profile. |
| `422` | Validation Error |

## `/api/v1/access/role-profiles/{profile_id}/members`

### `POST /api/v1/access/role-profiles/{profile_id}/members`

Assign Role Profile

Operation ID: `assign_role_profile_api_v1_access_role_profiles__profile_id__members_post`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `profile_id` | path | yes | `string (uuid)` |

Request body: `MemberBody`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Unknown user, or already assigned. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown role profile. |
| `422` | Validation Error |

## `/api/v1/access/role-profiles/{profile_id}/members/{user_id}`

### `DELETE /api/v1/access/role-profiles/{profile_id}/members/{user_id}`

Unassign Role Profile

Operation ID: `unassign_role_profile_api_v1_access_role_profiles__profile_id__members__user_id__delete`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `profile_id` | path | yes | `string (uuid)` |
| `user_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `400` | Removing the last Administrator. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown role profile or assignment. |
| `422` | Validation Error |

## `/api/v1/access/roles`

### `GET /api/v1/access/roles`

List Roles

Operation ID: `list_roles_api_v1_access_roles_get`

Tags: `access`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Caller is not a tenant admin. |

### `POST /api/v1/access/roles`

Create Role

Operation ID: `create_role_api_v1_access_roles_post`

Tags: `access`

Request body: `RoleCreate`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Blank, reserved, or duplicate name. |
| `403` | Caller is not a tenant admin. |
| `422` | Validation Error |

## `/api/v1/access/roles/{role_id}`

### `PATCH /api/v1/access/roles/{role_id}`

Update Role

Operation ID: `update_role_api_v1_access_roles__role_id__patch`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `role_id` | path | yes | `string (uuid)` |

Request body: `RolePatch`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Standard role rename, or duplicate name. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown role. |
| `422` | Validation Error |

### `DELETE /api/v1/access/roles/{role_id}`

Delete Role

Operation ID: `delete_role_api_v1_access_roles__role_id__delete`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `role_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `400` | Standard role, or the last Administrator grant. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown role. |
| `422` | Validation Error |

## `/api/v1/access/service-accounts`

### `GET /api/v1/access/service-accounts`

List the service accounts

Operation ID: `list_service_accounts_api_v1_access_service_accounts_get`

Tags: `service accounts`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

### `POST /api/v1/access/service-accounts`

Create a service account

Operation ID: `create_service_account_api_v1_access_service_accounts_post`

Tags: `service accounts`

Request body: `ServiceAccountCreate`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `422` | Validation Error |

## `/api/v1/access/service-accounts/record-types`

### `GET /api/v1/access/service-accounts/record-types`

List what you can give an account

Operation ID: `list_record_types_api_v1_access_service_accounts_record_types_get`

Tags: `service accounts`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

## `/api/v1/access/service-accounts/{account_id}`

### `GET /api/v1/access/service-accounts/{account_id}`

Read a service account

Operation ID: `read_service_account_api_v1_access_service_accounts__account_id__get`

Tags: `service accounts`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `account_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

### `PATCH /api/v1/access/service-accounts/{account_id}`

Change a service account

Operation ID: `change_service_account_api_v1_access_service_accounts__account_id__patch`

Tags: `service accounts`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `account_id` | path | yes | `string (uuid)` |

Request body: `ServiceAccountPatch`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

### `DELETE /api/v1/access/service-accounts/{account_id}`

Delete a service account

Operation ID: `delete_service_account_api_v1_access_service_accounts__account_id__delete`

Tags: `service accounts`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `account_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `422` | Validation Error |

## `/api/v1/access/service-accounts/{account_id}/secrets`

### `POST /api/v1/access/service-accounts/{account_id}/secrets`

Issue a secret

Operation ID: `issue_service_account_secret_api_v1_access_service_accounts__account_id__secrets_post`

Tags: `service accounts`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `account_id` | path | yes | `string (uuid)` |

Request body: `SecretIssue`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `422` | Validation Error |

## `/api/v1/access/service-accounts/{account_id}/secrets/{secret_id}`

### `DELETE /api/v1/access/service-accounts/{account_id}/secrets/{secret_id}`

Revoke a secret

Operation ID: `revoke_service_account_secret_api_v1_access_service_accounts__account_id__secrets__secret_id__delete`

Tags: `service accounts`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `account_id` | path | yes | `string (uuid)` |
| `secret_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `422` | Validation Error |

## `/api/v1/access/user-permissions`

### `GET /api/v1/access/user-permissions`

List User Permissions

Operation ID: `list_user_permissions_api_v1_access_user_permissions_get`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `user_id` | query | no | `string (uuid) \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Caller is not a tenant admin. |
| `422` | Validation Error |

### `POST /api/v1/access/user-permissions`

Create User Permission

Operation ID: `create_user_permission_api_v1_access_user_permissions_post`

Tags: `access`

Request body: `UserPermissionCreate`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Unknown user, entity, or bad scope. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown entity. |
| `422` | Validation Error |

## `/api/v1/access/user-permissions/bulk`

### `POST /api/v1/access/user-permissions/bulk`

Bulk User Permissions

Operation ID: `bulk_user_permissions_api_v1_access_user_permissions_bulk_post`

Tags: `access`

Request body: `UserPermissionBulk`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Unknown user, entity, or bad scope. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown entity. |
| `422` | Validation Error |

## `/api/v1/access/user-permissions/{permission_id}`

### `DELETE /api/v1/access/user-permissions/{permission_id}`

Delete User Permission

Operation ID: `delete_user_permission_api_v1_access_user_permissions__permission_id__delete`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `permission_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown User Permission. |
| `422` | Validation Error |

## `/api/v1/access/users`

### `GET /api/v1/access/users`

List Users

Operation ID: `list_users_api_v1_access_users_get`

Tags: `access`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `q` | query | no | `string \| null` |
| `limit` | query | no | `integer` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Caller is not a tenant admin. |
| `422` | Validation Error |

## `/api/v1/companies/{company_id}/hints`

### `GET /api/v1/companies/{company_id}/hints`

What the documents of a company will lack

Operation ID: `read_company_hints_api_v1_companies__company_id__hints_get`

Tags: `companies`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `company_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | No read grant on companies. |
| `404` | Unknown company in this tenant. |
| `422` | Validation Error |

## `/api/v1/config/apply`

### `POST /api/v1/config/apply`

Apply a config document to the caller's tenant (transactional per kind)

Operation ID: `apply_config_api_v1_config_apply_post`

Tags: `config_as_code`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `force` | query | no | `boolean` |
| `prune` | query | no | `boolean` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Invalid document, conflict, or a failed layer. |
| `403` | Missing the Tenant Admin role. |
| `422` | Validation Error |

## `/api/v1/config/export`

### `GET /api/v1/config/export`

Export the caller's tenant configuration as one JSON document

Operation ID: `export_config_api_v1_config_export_get`

Tags: `config_as_code`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Missing the Tenant Admin role. |

## `/api/v1/config/plan`

### `POST /api/v1/config/plan`

Dry-run a config document against the caller's tenant (change plan)

Operation ID: `plan_config_api_v1_config_plan_post`

Tags: `config_as_code`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `force` | query | no | `boolean` |
| `prune` | query | no | `boolean` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Invalid document, or an unresolvable secret reference. |
| `403` | Missing the Tenant Admin role. |
| `422` | Validation Error |

## `/api/v1/countries`

### `GET /api/v1/countries`

List country packs and the tenant's selected country

Operation ID: `list_countries_api_v1_countries_get`

Tags: `countries`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `401` | Missing or invalid token. |

## `/api/v1/countries/{code}`

### `GET /api/v1/countries/{code}`

Read one country pack

Operation ID: `read_country_api_v1_countries__code__get`

Tags: `countries`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `code` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `401` | Missing or invalid token. |
| `404` | Unknown country pack in this build. |
| `422` | Validation Error |

## `/api/v1/entity-definitions`

### `GET /api/v1/entity-definitions`

List Entity Definitions

Operation ID: `list_entity_definitions_api_v1_entity_definitions_get`

Tags: `entity definitions`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | The caller may not make entities. |

### `POST /api/v1/entity-definitions`

Create Entity Definition

Operation ID: `create_entity_definition_api_v1_entity_definitions_post`

Tags: `entity definitions`

Request body: `EntityDefinitionCreate`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Something in the body cannot be used. |
| `403` | The caller may not make entities. |
| `404` | The company has no such entity. |
| `409` | Somebody else changed the draft, or the name is taken. |
| `422` | Validation Error |

## `/api/v1/entity-definitions/access`

### `GET /api/v1/entity-definitions/access`

Read Builder Roles

Operation ID: `read_builder_roles_api_v1_entity_definitions_access_get`

Tags: `entity definitions`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | The caller may not make entities. |

### `PUT /api/v1/entity-definitions/access`

Save Builder Roles

Operation ID: `save_builder_roles_api_v1_entity_definitions_access_put`

Tags: `entity definitions`

Request body: `BuilderRoles`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | The caller may not make entities. |
| `422` | Validation Error |

## `/api/v1/entity-definitions/schema`

### `GET /api/v1/entity-definitions/schema`

The rules of a definition as JSON Schema

Operation ID: `read_definition_schema_api_v1_entity_definitions_schema_get`

Tags: `entity definitions`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | The caller may not make entities. |

## `/api/v1/entity-definitions/{key}`

### `GET /api/v1/entity-definitions/{key}`

Read Entity Definition

Operation ID: `read_entity_definition_api_v1_entity_definitions__key__get`

Tags: `entity definitions`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `key` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | The caller may not make entities. |
| `404` | The company has no such entity. |
| `422` | Validation Error |

### `PUT /api/v1/entity-definitions/{key}`

Save Entity Definition

Operation ID: `save_entity_definition_api_v1_entity_definitions__key__put`

Tags: `entity definitions`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `key` | path | yes | `string` |

Request body: `EntityDefinitionSave`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Something in the body cannot be used. |
| `403` | The caller may not make entities. |
| `404` | The company has no such entity. |
| `409` | Somebody else changed the draft, or the name is taken. |
| `422` | Validation Error |

### `DELETE /api/v1/entity-definitions/{key}`

Discard Entity Draft

Operation ID: `discard_entity_draft_api_v1_entity_definitions__key__delete`

Tags: `entity definitions`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `key` | path | yes | `string` |
| `version` | query | yes | `integer` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `400` | Something in the body cannot be used. |
| `403` | The caller may not make entities. |
| `404` | The company has no such entity. |
| `409` | Somebody else changed the draft, or the name is taken. |
| `422` | Validation Error |

## `/api/v1/entity-definitions/{key}/apply`

### `POST /api/v1/entity-definitions/{key}/apply`

Apply Entity Definition

Operation ID: `apply_entity_definition_api_v1_entity_definitions__key__apply_post`

Tags: `entity definitions`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `key` | path | yes | `string` |

Request body: `DraftVersion`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Something in the body cannot be used. |
| `403` | The caller may not make entities. |
| `404` | The company has no such entity. |
| `409` | Somebody else changed the draft, or the name is taken. |
| `422` | Validation Error |

## `/api/v1/entity-definitions/{key}/check`

### `POST /api/v1/entity-definitions/{key}/check`

Check Entity Definition

Operation ID: `check_entity_definition_api_v1_entity_definitions__key__check_post`

Tags: `entity definitions`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `key` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | The caller may not make entities. |
| `404` | The company has no such entity. |
| `422` | Validation Error |

## `/api/v1/entity-definitions/{key}/restore`

### `POST /api/v1/entity-definitions/{key}/restore`

Restore Applied Version

Operation ID: `restore_applied_version_api_v1_entity_definitions__key__restore_post`

Tags: `entity definitions`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `key` | path | yes | `string` |

Request body: `DraftRestore`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Something in the body cannot be used. |
| `403` | The caller may not make entities. |
| `404` | The company has no such entity. |
| `409` | Somebody else changed the draft, or the name is taken. |
| `422` | Validation Error |

## `/api/v1/entity-definitions/{key}/versions`

### `GET /api/v1/entity-definitions/{key}/versions`

List Applied Versions

Operation ID: `list_applied_versions_api_v1_entity_definitions__key__versions_get`

Tags: `entity definitions`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `key` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | The caller may not make entities. |
| `404` | The company has no such entity. |
| `422` | Validation Error |

## `/api/v1/entity-definitions/{key}/versions/{applied_version}`

### `GET /api/v1/entity-definitions/{key}/versions/{applied_version}`

Read Applied Version

Operation ID: `read_applied_version_api_v1_entity_definitions__key__versions__applied_version__get`

Tags: `entity definitions`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `key` | path | yes | `string` |
| `applied_version` | path | yes | `integer` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | The caller may not make entities. |
| `404` | The company has no such entity. |
| `422` | Validation Error |

## `/api/v1/frontend-modules/{module}/{version}/{path}`

### `GET /api/v1/frontend-modules/{module}/{version}/{path}`

Read Frontend Module File

Operation ID: `read_frontend_module_file_api_v1_frontend_modules__module___version___path__get`

Tags: `frontend-modules`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `module` | path | yes | `string` |
| `version` | path | yes | `string` |
| `path` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/import_export/export/{entity}`

### `POST /api/v1/import_export/export/{entity}`

Start Export Job

Operation ID: `start_export_job_api_v1_import_export_export__entity__post`

Tags: `import_export`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Bad columns, filters, format or limit |
| `403` | The caller may not export these records |
| `404` | Unknown entity |
| `409` | Personal data is being anonymized; try again |
| `422` | Validation Error |

## `/api/v1/import_export/export/{entity}/{job_id}`

### `GET /api/v1/import_export/export/{entity}/{job_id}`

Export Job Status

Operation ID: `export_job_status_api_v1_import_export_export__entity___job_id__get`

Tags: `import_export`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `job_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown export |
| `422` | Validation Error |

## `/api/v1/import_export/export/{entity}/{job_id}/download`

### `GET /api/v1/import_export/export/{entity}/{job_id}/download`

Export Download

Operation ID: `export_download_api_v1_import_export_export__entity___job_id__download_get`

Tags: `import_export`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `job_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown export, not finished, expired, or rights lost since |
| `422` | Validation Error |

## `/api/v1/import_export/import/{entity}`

### `POST /api/v1/import_export/import/{entity}`

Preview Import File

Operation ID: `preview_import_file_api_v1_import_export_import__entity__post`

Tags: `import_export`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Unreadable file, too large, or unknown entity |
| `403` | The caller may not create these records |
| `404` | Unknown entity |
| `422` | Validation Error |

## `/api/v1/import_export/import/{entity}/{job_id}`

### `GET /api/v1/import_export/import/{entity}/{job_id}`

Import Job Status

Operation ID: `import_job_status_api_v1_import_export_import__entity___job_id__get`

Tags: `import_export`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `job_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown import |
| `422` | Validation Error |

## `/api/v1/import_export/import/{entity}/{job_id}/errors`

### `GET /api/v1/import_export/import/{entity}/{job_id}/errors`

Import Error Report

Operation ID: `import_error_report_api_v1_import_export_import__entity___job_id__errors_get`

Tags: `import_export`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `job_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown import, no error report, or rights lost since |
| `422` | Validation Error |

## `/api/v1/import_export/import/{entity}/{job_id}/preview`

### `POST /api/v1/import_export/import/{entity}/{job_id}/preview`

Preview Import Again

Operation ID: `preview_import_again_api_v1_import_export_import__entity___job_id__preview_post`

Tags: `import_export`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `job_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad mapping or way of writing, or the import already ran |
| `403` | The caller may not create these records |
| `404` | Unknown import |
| `422` | Validation Error |

## `/api/v1/import_export/import/{entity}/{job_id}/run`

### `POST /api/v1/import_export/import/{entity}/{job_id}/run`

Run Import Job

Operation ID: `run_import_job_api_v1_import_export_import__entity___job_id__run_post`

Tags: `import_export`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `job_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad mapping or options, the file contradicts itself, or the import already ran |
| `403` | The caller may no longer create or change these records |
| `404` | Unknown import |
| `409` | A row conflicts (atomic import), the import is running already, or data is being anonymized |
| `422` | Validation Error |

## `/api/v1/invitations`

### `GET /api/v1/invitations`

List the tenant's invitations

Operation ID: `list_invitations_api_v1_invitations_get`

Tags: `users`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `status` | query | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Tenant-scoped invitation list. |
| `403` | Caller is not a tenant admin. |
| `422` | Validation Error |

## `/api/v1/invitations/accept`

### `POST /api/v1/invitations/accept`

Accept an invitation

Operation ID: `accept_invitation_api_v1_invitations_accept_post`

Tags: `users`

Request body: `AcceptIn`

| Status | Description |
| --- | --- |
| `200` | The joined tenant. |
| `400` | Revoked, expired or already-accepted invitation. |
| `403` | Invitation issued to a different email address, or unconfirmed. |
| `404` | Unknown invitation. |
| `409` | Auth allows open sign-up with auto-confirm. |
| `422` | Validation Error |

## `/api/v1/invitations/pending`

### `GET /api/v1/invitations/pending`

List my pending invitations

Operation ID: `my_pending_invitations_api_v1_invitations_pending_get`

Tags: `users`

| Status | Description |
| --- | --- |
| `200` | The caller's own pending invitations. |
| `401` | Missing or invalid token. |
| `409` | Auth allows open sign-up with auto-confirm. |

## `/api/v1/invitations/{invitation_id}/resend`

### `POST /api/v1/invitations/{invitation_id}/resend`

Resend an invitation

Operation ID: `resend_invitation_api_v1_invitations__invitation_id__resend_post`

Tags: `users`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `invitation_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | The refreshed invitation. |
| `400` | Not a pending invitation. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown invitation in this tenant. |
| `409` | Auth allows open sign-up with auto-confirm. |
| `422` | Validation Error |

## `/api/v1/invitations/{invitation_id}/revoke`

### `POST /api/v1/invitations/{invitation_id}/revoke`

Revoke an invitation

Operation ID: `revoke_invitation_api_v1_invitations__invitation_id__revoke_post`

Tags: `users`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `invitation_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | The revoked invitation. |
| `400` | Not a pending invitation. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown invitation in this tenant. |
| `422` | Validation Error |
| `500` | The auth sidecar could not end the invitee's set-password link; the revocation is rolled back and can be retried. |

## `/api/v1/me`

### `GET /api/v1/me`

Me

Operation ID: `me_api_v1_me_get`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

## `/api/v1/meta/branding`

### `GET /api/v1/meta/branding`

Describe the tenant's logo and favicon

Operation ID: `read_branding_api_v1_meta_branding_get`

Tags: `branding`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

## `/api/v1/meta/branding/companies/{company_id}`

### `GET /api/v1/meta/branding/companies/{company_id}`

Describe a company's brand files over the tenant files

Operation ID: `read_company_branding_api_v1_meta_branding_companies__company_id__get`

Tags: `branding`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `company_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown company. |
| `422` | Validation Error |

## `/api/v1/meta/branding/companies/{company_id}/{kind}`

### `PUT /api/v1/meta/branding/companies/{company_id}/{kind}`

Upload a company's logo or favicon (Tenant Admin only)

Operation ID: `write_company_asset_api_v1_meta_branding_companies__company_id___kind__put`

Tags: `branding`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `company_id` | path | yes | `string` |
| `kind` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Not an accepted image, or too large. |
| `404` | Unknown company or asset kind. |
| `422` | Validation Error |

### `DELETE /api/v1/meta/branding/companies/{company_id}/{kind}`

Remove a company's logo or favicon (Tenant Admin only)

Operation ID: `delete_company_asset_api_v1_meta_branding_companies__company_id___kind__delete`

Tags: `branding`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `company_id` | path | yes | `string` |
| `kind` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `404` | Unknown company, kind, or nothing is stored. |
| `422` | Validation Error |

## `/api/v1/meta/branding/companies/{company_id}/{kind}/content`

### `GET /api/v1/meta/branding/companies/{company_id}/{kind}/content`

Serve a company's effective brand file (company, else tenant)

Operation ID: `read_company_asset_content_api_v1_meta_branding_companies__company_id___kind__content_get`

Tags: `branding`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `company_id` | path | yes | `string` |
| `kind` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown company, kind, or nothing is stored. |
| `422` | Validation Error |

## `/api/v1/meta/branding/{kind}`

### `PUT /api/v1/meta/branding/{kind}`

Upload the tenant logo or favicon (Tenant Admin only)

Operation ID: `write_asset_api_v1_meta_branding__kind__put`

Tags: `branding`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `kind` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Not an accepted image, or too large. |
| `404` | Unknown asset kind. |
| `422` | Validation Error |

### `DELETE /api/v1/meta/branding/{kind}`

Remove the tenant logo or favicon (Tenant Admin only)

Operation ID: `delete_asset_api_v1_meta_branding__kind__delete`

Tags: `branding`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `kind` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `404` | Unknown kind or nothing is stored. |
| `422` | Validation Error |

## `/api/v1/meta/branding/{kind}/content`

### `GET /api/v1/meta/branding/{kind}/content`

Serve the tenant logo or favicon bytes

Operation ID: `read_asset_content_api_v1_meta_branding__kind__content_get`

Tags: `branding`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `kind` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown kind or nothing is stored. |
| `422` | Validation Error |

## `/api/v1/meta/features`

### `GET /api/v1/meta/features`

Read Features

Operation ID: `read_features_api_v1_meta_features_get`

Tags: `meta`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `304` | Feature verdicts unchanged (ETag match) |

## `/api/v1/meta/frontend-modules`

### `GET /api/v1/meta/frontend-modules`

Read Frontend Modules

Operation ID: `read_frontend_modules_api_v1_meta_frontend_modules_get`

Tags: `meta`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `304` | Enabled bundles unchanged (ETag match) |

## `/api/v1/meta/languages`

### `GET /api/v1/meta/languages`

List the supported languages

Operation ID: `list_languages_api_v1_meta_languages_get`

Tags: `meta`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `401` | Missing or invalid token. |

## `/api/v1/meta/navigation`

### `GET /api/v1/meta/navigation`

Read Navigation

Operation ID: `read_navigation_api_v1_meta_navigation_get`

Tags: `meta`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `304` | Navigation unchanged (ETag match) |

## `/api/v1/meta/string-overrides`

### `GET /api/v1/meta/string-overrides`

List the tenant's per-language string overrides

Operation ID: `list_string_overrides_api_v1_meta_string_overrides_get`

Tags: `customization`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Missing the Tenant Admin role. |

### `POST /api/v1/meta/string-overrides`

Override one string for this tenant in one language

Operation ID: `create_string_override_api_v1_meta_string_overrides_post`

Tags: `customization`

Request body: `StringOverrideCreate`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Invalid target, language or value. |
| `403` | Missing the Tenant Admin role. |
| `422` | Validation Error |

## `/api/v1/meta/string-overrides/{override_id}`

### `DELETE /api/v1/meta/string-overrides/{override_id}`

Discard one per-language string override

Operation ID: `delete_string_override_api_v1_meta_string_overrides__override_id__delete`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `override_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown string override. |
| `422` | Validation Error |

## `/api/v1/meta/strings`

### `GET /api/v1/meta/strings`

Show the tenant's own texts for one language

Operation ID: `read_strings_api_v1_meta_strings_get`

Tags: `meta`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `language` | query | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `401` | Missing or invalid token. |
| `422` | Validation Error |

## `/api/v1/meta/theme`

### `GET /api/v1/meta/theme`

Read the tenant's theme (override plus compiled CSS)

Operation ID: `read_theme_api_v1_meta_theme_get`

Tags: `theme`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `304` | Theme unchanged (ETag match). |

### `PUT /api/v1/meta/theme`

Replace the tenant's theme (Tenant Admin only)

Operation ID: `write_theme_api_v1_meta_theme_put`

Tags: `theme`

Request body: `object`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Invalid tokens, a failing pair, or a broken company layer (listed). |
| `403` | Missing the Tenant Admin role. |
| `422` | Validation Error |

### `DELETE /api/v1/meta/theme`

Reset the tenant's theme to the built-in default

Operation ID: `delete_theme_api_v1_meta_theme_delete`

Tags: `theme`

| Status | Description |
| --- | --- |
| `204` | The built-in theme applies (idempotent). |
| `403` | Missing the Tenant Admin role. |

## `/api/v1/meta/theme/companies/{company_id}`

### `GET /api/v1/meta/theme/companies/{company_id}`

Read a company's effective theme (company layer over tenant)

Operation ID: `read_company_theme_api_v1_meta_theme_companies__company_id__get`

Tags: `theme`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `company_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `304` | Theme unchanged (ETag match). |
| `404` | Unknown company. |
| `422` | Validation Error |

### `PUT /api/v1/meta/theme/companies/{company_id}`

Replace a company's theme layer (Tenant Admin only)

Operation ID: `write_company_theme_api_v1_meta_theme_companies__company_id__put`

Tags: `theme`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `company_id` | path | yes | `string` |

Request body: `object`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Invalid tokens or a failing contrast pair (all listed). |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown company. |
| `422` | Validation Error |

### `DELETE /api/v1/meta/theme/companies/{company_id}`

Reset a company to the tenant theme (Tenant Admin only)

Operation ID: `delete_company_theme_api_v1_meta_theme_companies__company_id__delete`

Tags: `theme`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `company_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown company or no company theme is set. |
| `422` | Validation Error |

## `/api/v1/meta/theme/mode`

### `GET /api/v1/meta/theme/mode`

Read the caller's theme mode (light, dark, system)

Operation ID: `read_theme_mode_api_v1_meta_theme_mode_get`

Tags: `theme`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

### `PUT /api/v1/meta/theme/mode`

Set the caller's theme mode

Operation ID: `write_theme_mode_api_v1_meta_theme_mode_put`

Tags: `theme`

Request body: `object`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Mode must be light, dark, or system. |
| `422` | Validation Error |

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
| `400` | Invalid name, type, label, or options, or records have values of a deleted field of this name with another type. |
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

## `/api/v1/meta/{entity}/custom-fields/{field_name}/clear-values`

### `POST /api/v1/meta/{entity}/custom-fields/{field_name}/clear-values`

Clear the values of a deleted custom field

Operation ID: `clear_custom_field_values_api_v1_meta__entity__custom_fields__field_name__clear_values_post`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `field_name` | path | yes | `string` |

Request body: `ClearCustomFieldValues`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | The field exists; delete it first. |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity. |
| `409` | Another number of records has a value now. |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/custom-fields/{field_name}/values`

### `GET /api/v1/meta/{entity}/custom-fields/{field_name}/values`

Count the records with a value under a custom field name

Operation ID: `count_custom_field_values_api_v1_meta__entity__custom_fields__field_name__values_get`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `field_name` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity. |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/customizations`

### `GET /api/v1/meta/{entity}/customizations`

List the tenant's customizations for one entity

Operation ID: `list_customizations_api_v1_meta__entity__customizations_get`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `kind` | query | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `403` | Missing the entity read grant. |
| `404` | Unknown entity. |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/customizations/preview`

### `POST /api/v1/meta/{entity}/customizations/preview`

Preview a view patch or property override without saving it

Operation ID: `preview_customization_api_v1_meta__entity__customizations_preview_post`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

Request body: `CustomizationPreviewRequest`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Invalid patch or override. |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity, view, or field. |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/customizations/{customization_id}`

### `DELETE /api/v1/meta/{entity}/customizations/{customization_id}`

Discard one customization (orphaned or live)

Operation ID: `discard_customization_api_v1_meta__entity__customizations__customization_id__delete`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `customization_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity or customization. |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/customizations/{customization_id}/repoint`

### `POST /api/v1/meta/{entity}/customizations/{customization_id}/repoint`

Re-point an orphaned customization at a live target

Operation ID: `repoint_customization_api_v1_meta__entity__customizations__customization_id__repoint_post`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `customization_id` | path | yes | `string` |

Request body: `RepointRequest`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Invalid target, or the change would not apply. |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity or customization. |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/orphans`

### `GET /api/v1/meta/{entity}/orphans`

Report orphaned customizations (targets a module upgrade removed)

Operation ID: `list_orphans_api_v1_meta__entity__orphans_get`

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

## `/api/v1/meta/{entity}/property-overrides`

### `POST /api/v1/meta/{entity}/property-overrides`

Override one property of a module-defined field

Operation ID: `create_property_override_api_v1_meta__entity__property_overrides_post`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

Request body: `PropertyOverrideCreate`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Invalid field, property, value, or a loosening change. |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity or field. |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/property-overrides/{field}/{prop}`

### `PATCH /api/v1/meta/{entity}/property-overrides/{field}/{prop}`

Change an existing property override

Operation ID: `update_property_override_api_v1_meta__entity__property_overrides__field___prop__patch`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `field` | path | yes | `string` |
| `prop` | path | yes | `string` |

Request body: `PropertyOverrideUpdate`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Invalid value or a loosening change. |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity, field, or override. |
| `422` | Validation Error |

### `DELETE /api/v1/meta/{entity}/property-overrides/{field}/{prop}`

Remove a property override (the module default applies again)

Operation ID: `delete_property_override_api_v1_meta__entity__property_overrides__field___prop__delete`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `field` | path | yes | `string` |
| `prop` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity, field, or override. |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/view-patches`

### `POST /api/v1/meta/{entity}/view-patches`

Save the tenant's patch for one view (one row per view)

Operation ID: `create_view_patch_api_v1_meta__entity__view_patches_post`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

Request body: `ViewPatchCreate`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Invalid view, operations, or a patch already exists. |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity. |
| `422` | Validation Error |

## `/api/v1/meta/{entity}/view-patches/{view}`

### `PATCH /api/v1/meta/{entity}/view-patches/{view}`

Replace the tenant's patch for one view

Operation ID: `update_view_patch_api_v1_meta__entity__view_patches__view__patch`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `view` | path | yes | `string` |

Request body: `ViewPatchUpdate`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Invalid operations. |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity, view, or patch. |
| `422` | Validation Error |

### `DELETE /api/v1/meta/{entity}/view-patches/{view}`

Reset a view to default (delete the tenant's patches for it)

Operation ID: `delete_view_patch_api_v1_meta__entity__view_patches__view__delete`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `view` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity, view, or patch. |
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

## `/api/v1/meta/{entity}/workflow`

### `GET /api/v1/meta/{entity}/workflow`

Read the effective workflow for one entity

Operation ID: `get_workflow_api_v1_meta__entity__workflow_get`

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

### `PUT /api/v1/meta/{entity}/workflow`

Replace the tenant's workflow for one entity

Operation ID: `put_workflow_api_v1_meta__entity__workflow_put`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

Request body: `WorkflowPutRequest`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Invalid workflow or a ceiling violation. |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity. |
| `422` | Validation Error |

### `DELETE /api/v1/meta/{entity}/workflow`

Reset the workflow to the module default

Operation ID: `delete_workflow_api_v1_meta__entity__workflow_delete`

Tags: `customization`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `403` | Missing the Tenant Admin role. |
| `404` | Unknown entity or workflow. |
| `422` | Validation Error |

## `/api/v1/modules`

### `GET /api/v1/modules`

List Modules

Operation ID: `list_modules_api_v1_modules_get`

Tags: `modules`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

## `/api/v1/modules/{name}`

### `GET /api/v1/modules/{name}`

Module Detail

Operation ID: `module_detail_api_v1_modules__name__get`

Tags: `modules`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `name` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/modules/{name}/disable`

### `POST /api/v1/modules/{name}/disable`

Disable Module

Operation ID: `disable_module_api_v1_modules__name__disable_post`

Tags: `modules`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `name` | path | yes | `string` |

Request body: `DisableRequest`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/modules/{name}/enable`

### `POST /api/v1/modules/{name}/enable`

Enable Module

Operation ID: `enable_module_api_v1_modules__name__enable_post`

Tags: `modules`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `name` | path | yes | `string` |

Request body: `EnableRequest`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/my-files`

### `GET /api/v1/my-files`

My finished files

Operation ID: `list_my_files`

Tags: `my files`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `cursor` | query | no | `string \| null` |
| `limit` | query | no | `integer` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/my-files/{module}/{file_id}/download`

### `GET /api/v1/my-files/{module}/{file_id}/download`

Download one of my files

Operation ID: `download_my_file`

Tags: `my files`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `module` | path | yes | `string` |
| `file_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | A link to the file, or the file itself with a Content-Disposition |
| `404` | Not theirs, not there any more, or rights lost since |
| `422` | Validation Error |

## `/api/v1/my-files/{module}/{file_id}/repeat`

### `POST /api/v1/my-files/{module}/{file_id}/repeat`

Make one of my files again

Operation ID: `repeat_my_file`

Tags: `my files`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `module` | path | yes | `string` |
| `file_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `403` | The caller may not export this any more |
| `404` | Not theirs, or not there any more |
| `409` | Personal data is being anonymized; try again |
| `422` | Validation Error |

## `/api/v1/notifications`

### `GET /api/v1/notifications`

List the caller's notifications (newest first)

Operation ID: `list_notifications_api_v1_notifications_get`

Tags: `notifications`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `limit` | query | no | `integer` |
| `cursor` | query | no | `string \| null` |
| `unread_only` | query | no | `boolean` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad limit or cursor. |
| `422` | Validation Error |

## `/api/v1/notifications/email-preference`

### `GET /api/v1/notifications/email-preference`

Read the caller's email notification preference

Operation ID: `read_email_preference_api_v1_notifications_email_preference_get`

Tags: `notifications`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

### `PUT /api/v1/notifications/email-preference`

Turn the caller's notification emails on or off

Operation ID: `write_email_preference_api_v1_notifications_email_preference_put`

Tags: `notifications`

Request body: `EmailPreferencePut`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/notifications/read-all`

### `POST /api/v1/notifications/read-all`

Mark all of the caller's notifications read

Operation ID: `mark_all_read_api_v1_notifications_read_all_post`

Tags: `notifications`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

## `/api/v1/notifications/unread-count`

### `GET /api/v1/notifications/unread-count`

Count the caller's unread notifications

Operation ID: `unread_count_api_v1_notifications_unread_count_get`

Tags: `notifications`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

## `/api/v1/notifications/{notification_id}`

### `DELETE /api/v1/notifications/{notification_id}`

Delete one notification

Operation ID: `delete_notification_api_v1_notifications__notification_id__delete`

Tags: `notifications`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `notification_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `204` | Successful Response |
| `404` | Unknown id (or another user's notification). |
| `422` | Validation Error |

## `/api/v1/notifications/{notification_id}/read`

### `POST /api/v1/notifications/{notification_id}/read`

Mark one notification read

Operation ID: `mark_read_api_v1_notifications__notification_id__read_post`

Tags: `notifications`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `notification_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown id (or another user's notification). |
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

## `/api/v1/permissions/inspect`

### `GET /api/v1/permissions/inspect`

Inspect Permission

Operation ID: `inspect_permission_api_v1_permissions_inspect_get`

Tags: `permissions`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `user_id` | query | yes | `string (uuid)` |
| `entity_key` | query | yes | `string` |
| `right` | query | yes | `string` |
| `document_id` | query | no | `string (uuid) \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad entity key or right. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown entity or foreign user. |
| `422` | Validation Error |

## `/api/v1/platform/health`

### `GET /api/v1/platform/health`

Platform Health

Operation ID: `platform_health_api_v1_platform_health_get`

Tags: `platform`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

## `/api/v1/platform/jobs/{job_id}`

### `GET /api/v1/platform/jobs/{job_id}`

Platform Get Job

Operation ID: `platform_get_job_api_v1_platform_jobs__job_id__get`

Tags: `platform`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `job_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/platform/modules`

### `GET /api/v1/platform/modules`

Platform List Modules

Operation ID: `platform_list_modules_api_v1_platform_modules_get`

Tags: `platform`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

## `/api/v1/platform/modules/{name}/install`

### `POST /api/v1/platform/modules/{name}/install`

Platform Install Module

Operation ID: `platform_install_module_api_v1_platform_modules__name__install_post`

Tags: `platform`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `name` | path | yes | `string` |
| `preview` | query | no | `boolean` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/platform/modules/{name}/uninstall`

### `POST /api/v1/platform/modules/{name}/uninstall`

Platform Uninstall Module

Operation ID: `platform_uninstall_module_api_v1_platform_modules__name__uninstall_post`

Tags: `platform`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `name` | path | yes | `string` |
| `preview` | query | no | `boolean` |

Request body: `UninstallRequest | null`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/platform/modules/{name}/upgrade`

### `POST /api/v1/platform/modules/{name}/upgrade`

Platform Upgrade Module

Operation ID: `platform_upgrade_module_api_v1_platform_modules__name__upgrade_post`

Tags: `platform`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `name` | path | yes | `string` |
| `preview` | query | no | `boolean` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/platform/tenants`

### `GET /api/v1/platform/tenants`

Platform List Tenants

Operation ID: `platform_list_tenants_api_v1_platform_tenants_get`

Tags: `platform`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

### `POST /api/v1/platform/tenants`

Platform Create Tenant

Operation ID: `platform_create_tenant_api_v1_platform_tenants_post`

Tags: `platform`

Request body: `TenantCreateRequest`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `422` | Validation Error |

## `/api/v1/platform/tenants/{slug}`

### `GET /api/v1/platform/tenants/{slug}`

Platform Get Tenant

Operation ID: `platform_get_tenant_api_v1_platform_tenants__slug__get`

Tags: `platform`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `slug` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/platform/tenants/{slug}/modules/{module}/disable`

### `POST /api/v1/platform/tenants/{slug}/modules/{module}/disable`

Platform Disable Tenant Module

Operation ID: `platform_disable_tenant_module_api_v1_platform_tenants__slug__modules__module__disable_post`

Tags: `platform`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `slug` | path | yes | `string` |
| `module` | path | yes | `string` |

Request body: `TenantModuleDisableRequest`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/platform/tenants/{slug}/modules/{module}/enable`

### `POST /api/v1/platform/tenants/{slug}/modules/{module}/enable`

Platform Enable Tenant Module

Operation ID: `platform_enable_tenant_module_api_v1_platform_tenants__slug__modules__module__enable_post`

Tags: `platform`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `slug` | path | yes | `string` |
| `module` | path | yes | `string` |

Request body: `TenantModuleEnableRequest`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/profile`

### `GET /api/v1/profile`

Show my profile

Operation ID: `get_profile_api_v1_profile_get`

Tags: `users`

| Status | Description |
| --- | --- |
| `200` | The caller's profile. |
| `401` | Missing or invalid token. |

### `PATCH /api/v1/profile`

Edit my profile

Operation ID: `update_profile_api_v1_profile_patch`

Tags: `users`

Request body: `UpdateProfileIn`

| Status | Description |
| --- | --- |
| `200` | The updated profile. |
| `400` | Invalid language or time zone. |
| `401` | Missing or invalid token. |
| `404` | Unknown default company. |
| `422` | Validation Error |

## `/api/v1/profile/sign-out-everywhere`

### `POST /api/v1/profile/sign-out-everywhere`

Sign out everywhere

Operation ID: `sign_out_everywhere_api_v1_profile_sign_out_everywhere_post`

Tags: `users`

| Status | Description |
| --- | --- |
| `204` | Every session revoked. |
| `401` | Missing or invalid token. |

## `/api/v1/realtime/stream`

### `GET /api/v1/realtime/stream`

Stream Realtime

Operation ID: `stream_realtime_api_v1_realtime_stream_get`

Tags: `realtime`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | query | yes | `array[string]` |

| Status | Description |
| --- | --- |
| `200` | SSE hint stream |
| `401` | Missing or invalid bearer token |
| `403` | No read permission on a requested entity |
| `404` | Unknown entity |
| `422` | Validation Error |
| `429` | Rate limit or concurrent-stream cap exceeded |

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
| `Idempotency-Key` | header | no | `string \| null` |

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Validation failed |
| `404` | Unknown entity |
| `410` | A repeated request went through before, and its answer is no longer kept |
| `422` | Idempotency key reused with a different body |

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

## `/api/v1/resource/{entity}/attachments/uploads`

### `POST /api/v1/resource/{entity}/attachments/uploads`

Request Parentless Attachment Upload

Operation ID: `request_parentless_attachment_upload_api_v1_resource__entity__attachments_uploads_post`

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

## `/api/v1/resource/{entity}/attachments/{attachment_id}`

### `GET /api/v1/resource/{entity}/attachments/{attachment_id}`

Read Document Attachment

Operation ID: `read_document_attachment_api_v1_resource__entity__attachments__attachment_id__get`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `attachment_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown entity or attachment |
| `422` | Validation Error |

### `DELETE /api/v1/resource/{entity}/attachments/{attachment_id}`

Remove Document Attachment

Operation ID: `remove_document_attachment_api_v1_resource__entity__attachments__attachment_id__delete`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `attachment_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `404` | Unknown entity or attachment |
| `422` | Validation Error |

## `/api/v1/resource/{entity}/attachments/{attachment_id}/finalize`

### `POST /api/v1/resource/{entity}/attachments/{attachment_id}/finalize`

Finalize Document Attachment Upload

Operation ID: `finalize_document_attachment_upload_api_v1_resource__entity__attachments__attachment_id__finalize_post`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `attachment_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Validation failed or missing object |
| `404` | Unknown entity or attachment |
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
| `Idempotency-Key` | header | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad mode, too many items, or an item failed (atomic) |
| `404` | Unknown entity |
| `409` | An item is stale or conflicts (atomic) |
| `410` | A repeated request went through before, and its answer is no longer kept |
| `422` | Idempotency key reused with a different body |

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
| `filters` | query | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad q, filters, limit or unknown entity |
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
| `fields` | query | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad fields selection |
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
| `If-Match` | header | no | `string \| null` |
| `Idempotency-Key` | header | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Validation failed or version missing |
| `404` | Unknown entity or document |
| `409` | Stale version or non-editable document |
| `410` | A repeated request went through before, and its answer is no longer kept |
| `422` | A field that needs a value was sent as null |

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
| `Idempotency-Key` | header | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Wrong state, non-submittable entity or bad version |
| `404` | Unknown entity, document or action |
| `409` | Stale version or name clash on amend |
| `410` | A repeated request went through before, and its answer is no longer kept |
| `422` | Idempotency key reused with a different body |

## `/api/v1/resource/{entity}/{document_id}/ancestors`

### `GET /api/v1/resource/{entity}/{document_id}/ancestors`

List Resource Ancestors

Operation ID: `list_resource_ancestors_api_v1_resource__entity___document_id__ancestors_get`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Not a tree entity |
| `404` | Unknown entity or document |
| `422` | Validation Error |

## `/api/v1/resource/{entity}/{document_id}/attachments`

### `GET /api/v1/resource/{entity}/{document_id}/attachments`

List Document Attachments

Operation ID: `list_document_attachments_api_v1_resource__entity___document_id__attachments_get`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |
| `field_name` | query | no | `string \| null` |
| `limit` | query | no | `integer` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad limit |
| `404` | Unknown entity or document |
| `422` | Validation Error |

## `/api/v1/resource/{entity}/{document_id}/attachments/uploads`

### `POST /api/v1/resource/{entity}/{document_id}/attachments/uploads`

Request Document Attachment Upload

Operation ID: `request_document_attachment_upload_api_v1_resource__entity___document_id__attachments_uploads_post`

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

## `/api/v1/resource/{entity}/{document_id}/children`

### `GET /api/v1/resource/{entity}/{document_id}/children`

List Resource Children

Operation ID: `list_resource_children_api_v1_resource__entity___document_id__children_get`

Tags: `resource`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity` | path | yes | `string` |
| `document_id` | path | yes | `string` |
| `fields` | query | no | `string \| null` |
| `order_by` | query | no | `string \| null` |
| `limit` | query | no | `integer` |
| `cursor` | query | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Not a tree entity or bad paging |
| `404` | Unknown entity or document |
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
| `Idempotency-Key` | header | no | `string \| null` |

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Validation failed |
| `404` | Unknown entity or document |
| `410` | A repeated request went through before, and its answer is no longer kept |
| `422` | Idempotency key reused with a different body |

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

## `/api/v1/resource/{entity}/{document_id}/rights`

### `GET /api/v1/resource/{entity}/{document_id}/rights`

Get Resource Rights

Operation ID: `get_resource_rights_api_v1_resource__entity___document_id__rights_get`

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
| `401` | Missing or invalid token. |
| `403` | Not a member of the requested tenant, or it is suspended. |
| `422` | Request body is not a valid tenant id. |

## `/api/v1/session/tenants`

### `GET /api/v1/session/tenants`

List the caller's tenant memberships

Operation ID: `list_tenants_api_v1_session_tenants_get`

Tags: `session`

| Status | Description |
| --- | --- |
| `200` | Membership list. |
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
| `Idempotency-Key` | header | no | `string \| null` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Validation failed or version missing |
| `404` | Unknown entity |
| `409` | Stale version |
| `410` | A repeated request went through before, and its answer is no longer kept |
| `422` | A field that needs a value was sent as null |

## `/api/v1/shares`

### `GET /api/v1/shares`

List Shares

Operation ID: `list_shares_api_v1_shares_get`

Tags: `shares`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `entity_key` | query | yes | `string` |
| `document_id` | query | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Bad entity key. |
| `403` | Missing the share right. |
| `404` | Unknown entity or document. |
| `422` | Validation Error |

### `POST /api/v1/shares`

Create Share

Operation ID: `create_share_api_v1_shares_post`

Tags: `shares`

Request body: `ShareCreate`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `400` | Unknown entity, document, or user. |
| `403` | Missing the share right or granting an unheld right. |
| `404` | Unknown entity or document. |
| `422` | Validation Error |

## `/api/v1/shares/{share_id}`

### `DELETE /api/v1/shares/{share_id}`

Delete Share

Operation ID: `delete_share_api_v1_shares__share_id__delete`

Tags: `shares`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `share_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `204` | Share revoked. |
| `403` | Missing the share right. |
| `404` | Unknown share. |
| `422` | Validation Error |

## `/api/v1/tax/providers`

### `GET /api/v1/tax/providers`

List Tax Providers

Operation ID: `list_tax_providers_api_v1_tax_providers_get`

Tags: `tax`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

## `/api/v1/tenants/current`

### `GET /api/v1/tenants/current`

Show the tenant's language settings

Operation ID: `read_current_tenant_api_v1_tenants_current_get`

Tags: `tenants`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `401` | Missing or invalid token. |

### `PATCH /api/v1/tenants/current`

Update the tenant's language settings

Operation ID: `update_current_tenant_api_v1_tenants_current_patch`

Tags: `tenants`

Request body: `UpdateTenantLanguageIn`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `400` | Unsupported language or default outside the allowed set. |
| `401` | Missing or invalid token. |
| `403` | Missing an admin role. |
| `422` | Validation Error |

## `/api/v1/users`

### `GET /api/v1/users`

List the tenant's members

Operation ID: `list_users_api_v1_users_get`

Tags: `users`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `search` | query | no | `string` |
| `status` | query | no | `string` |
| `user_type` | query | no | `string \| null` |
| `limit` | query | no | `integer` |
| `offset` | query | no | `integer` |

| Status | Description |
| --- | --- |
| `200` | Member directory (email is tenant-scoped). |
| `403` | Caller is not a tenant admin. |
| `422` | Validation Error |

## `/api/v1/users/assignables`

### `GET /api/v1/users/assignables`

List assignable roles and profiles

Operation ID: `list_assignables_api_v1_users_assignables_get`

Tags: `users`

| Status | Description |
| --- | --- |
| `200` | Tenant-scoped pickers. |
| `403` | Caller is not a tenant admin. |

## `/api/v1/users/invite`

### `POST /api/v1/users/invite`

Invite a colleague by email

Operation ID: `invite_user_api_v1_users_invite_post`

Tags: `users`

Request body: `InviteIn`

| Status | Description |
| --- | --- |
| `201` | The stored invitation (never a token). |
| `400` | Invalid email, grants, or user type. |
| `403` | Caller is not a tenant admin. |
| `409` | Auth allows open sign-up with auto-confirm. |
| `422` | Validation Error |
| `429` | Invitation cap exceeded for this hour. |

## `/api/v1/users/{user_id}`

### `GET /api/v1/users/{user_id}`

Show one member

Operation ID: `get_user_api_v1_users__user_id__get`

Tags: `users`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `user_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | The member. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown user in this tenant. |
| `422` | Validation Error |

### `PATCH /api/v1/users/{user_id}`

Edit a member

Operation ID: `update_user_api_v1_users__user_id__patch`

Tags: `users`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `user_id` | path | yes | `string (uuid)` |

Request body: `UpdateUserIn`

| Status | Description |
| --- | --- |
| `200` | The updated member. |
| `400` | Last-administrator demotion or invalid value. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown user in this tenant. |
| `422` | Validation Error |

### `DELETE /api/v1/users/{user_id}`

Remove a membership

Operation ID: `remove_user_api_v1_users__user_id__delete`

Tags: `users`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `user_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `204` | Membership removed. |
| `400` | Last-administrator removal. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown user in this tenant. |
| `422` | Validation Error |

## `/api/v1/users/{user_id}/deactivate`

### `POST /api/v1/users/{user_id}/deactivate`

Deactivate a member

Operation ID: `deactivate_user_api_v1_users__user_id__deactivate_post`

Tags: `users`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `user_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | The deactivated member. |
| `400` | Last-administrator deactivation. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown user in this tenant. |
| `422` | Validation Error |

## `/api/v1/users/{user_id}/force-password-reset`

### `POST /api/v1/users/{user_id}/force-password-reset`

Force a password reset

Operation ID: `force_password_reset_api_v1_users__user_id__force_password_reset_post`

Tags: `users`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `user_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `204` | Recovery email triggered. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown user in this tenant. |
| `422` | Validation Error |

## `/api/v1/users/{user_id}/reactivate`

### `POST /api/v1/users/{user_id}/reactivate`

Reactivate a member

Operation ID: `reactivate_user_api_v1_users__user_id__reactivate_post`

Tags: `users`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `user_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | The reactivated member. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown user in this tenant. |
| `422` | Validation Error |

## `/api/v1/users/{user_id}/sessions`

### `GET /api/v1/users/{user_id}/sessions`

List a member's sessions

Operation ID: `list_sessions_api_v1_users__user_id__sessions_get`

Tags: `users`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `user_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Sessions and last sign-in. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown user in this tenant. |
| `422` | Validation Error |

## `/api/v1/users/{user_id}/sign-out`

### `POST /api/v1/users/{user_id}/sign-out`

Sign a member out everywhere

Operation ID: `sign_out_user_api_v1_users__user_id__sign_out_post`

Tags: `users`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `user_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Count of revoked sessions. |
| `403` | Caller is not a tenant admin. |
| `404` | Unknown user in this tenant. |
| `422` | Validation Error |

## `/api/v1/webhooks/deliveries/{delivery_id}/redeliver`

### `POST /api/v1/webhooks/deliveries/{delivery_id}/redeliver`

Redeliver Delivery

Operation ID: `redeliver_delivery_api_v1_webhooks_deliveries__delivery_id__redeliver_post`

Tags: `webhooks`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `delivery_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `202` | Successful Response |
| `422` | Validation Error |

## `/api/v1/webhooks/event-types`

### `GET /api/v1/webhooks/event-types`

List Event Types

Operation ID: `list_event_types_api_v1_webhooks_event_types_get`

Tags: `webhooks`

| Status | Description |
| --- | --- |
| `200` | Successful Response |

## `/api/v1/webhooks/subscriptions`

### `POST /api/v1/webhooks/subscriptions`

Create Subscription

Operation ID: `create_subscription_api_v1_webhooks_subscriptions_post`

Tags: `webhooks`

Request body: `SubscriptionCreate`

| Status | Description |
| --- | --- |
| `201` | Successful Response |
| `422` | Validation Error |

## `/api/v1/webhooks/subscriptions/{subscription_id}/deliveries`

### `GET /api/v1/webhooks/subscriptions/{subscription_id}/deliveries`

List Subscription Deliveries

Operation ID: `list_subscription_deliveries_api_v1_webhooks_subscriptions__subscription_id__deliveries_get`

Tags: `webhooks`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `subscription_id` | path | yes | `string (uuid)` |
| `limit` | query | no | `integer` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/webhooks/subscriptions/{subscription_id}/secret/rotate`

### `POST /api/v1/webhooks/subscriptions/{subscription_id}/secret/rotate`

Rotate Secret

Operation ID: `rotate_secret_api_v1_webhooks_subscriptions__subscription_id__secret_rotate_post`

Tags: `webhooks`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `subscription_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `200` | Successful Response |
| `422` | Validation Error |

## `/api/v1/webhooks/subscriptions/{subscription_id}/test`

### `POST /api/v1/webhooks/subscriptions/{subscription_id}/test`

Send Test Event

Operation ID: `send_test_event_api_v1_webhooks_subscriptions__subscription_id__test_post`

Tags: `webhooks`

| Parameter | In | Required | Type |
| --- | --- | --- | --- |
| `subscription_id` | path | yes | `string (uuid)` |

| Status | Description |
| --- | --- |
| `202` | Successful Response |
| `422` | Validation Error |

## `/health`

### `GET /health`

Health

Operation ID: `health_health_get`

| Status | Description |
| --- | --- |
| `200` | Successful Response |
