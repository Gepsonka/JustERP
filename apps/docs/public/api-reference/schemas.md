---
title: "Schemas"
sidebar_position: 3
---

<!--
GENERATED — do not edit by hand. Regenerate with:
`uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py`
-->

# Schemas

Component schemas of the distribution OpenAPI document. Tenant documents add per-entity `Create`/`Update` models that carry the tenant's custom fields — see the [API guide](../api/index.md).

## `AcceptIn`

Type: `object`

Required: `invitation_id`

| Property | Type |
| --- | --- |
| `invitation_id` | `string (uuid)` |

## `AcceptOut`

Type: `object`

Required: `tenant_id`

| Property | Type |
| --- | --- |
| `tenant_id` | `string (uuid)` |

## `AppliedOut`

Type: `object`

Required: `key`, `version`, `is_draft`, `applied_version`, `definition`, `permissions`, `modified_at`, `modified_by`, `changes`, `remarks`

| Property | Type |
| --- | --- |
| `applied_version` | `integer \| null` |
| `changes` | `array[ChangeOut]` |
| `definition` | `object` |
| `is_draft` | `boolean` |
| `key` | `string` |
| `modified_at` | `string (date-time)` |
| `modified_by` | `string (uuid) \| null` |
| `permissions` | `array[object]` |
| `remarks` | `array[ProblemOut]` |
| `version` | `integer` |

## `AppliedVersionContentsOut`

Type: `object`

Required: `version`, `applied_at`, `applied_by`, `definition`, `permissions`

| Property | Type |
| --- | --- |
| `applied_at` | `string (date-time)` |
| `applied_by` | `string (uuid) \| null` |
| `definition` | `object` |
| `permissions` | `array[object]` |
| `version` | `integer` |

## `AppliedVersionOut`

Type: `object`

Required: `version`, `applied_at`, `applied_by`

| Property | Type |
| --- | --- |
| `applied_at` | `string (date-time)` |
| `applied_by` | `string (uuid) \| null` |
| `version` | `integer` |

## `AppliedVersionsOut`

Type: `object`

Required: `items`

| Property | Type |
| --- | --- |
| `items` | `array[AppliedVersionOut]` |

## `AssetMeta`

Type: `object`

Required: `media_type`, `byte_size`, `updated_at`, `url`

| Property | Type |
| --- | --- |
| `byte_size` | `integer` |
| `media_type` | `string` |
| `updated_at` | `string (date-time)` |
| `url` | `string` |

## `AssignablesOut`

Type: `object`

Required: `roles`, `role_profiles`, `module_profiles`

| Property | Type |
| --- | --- |
| `module_profiles` | `array[object]` |
| `role_profiles` | `array[object]` |
| `roles` | `array[object]` |

## `Body_preview_import_file_api_v1_import_export_import__entity__post`

Type: `object`

Required: `file`

| Property | Type |
| --- | --- |
| `file` | `string` |

## `Body_write_asset_api_v1_meta_branding__kind__put`

Type: `object`

Required: `file`

| Property | Type |
| --- | --- |
| `file` | `string` |

## `Body_write_company_asset_api_v1_meta_branding_companies__company_id___kind__put`

Type: `object`

Required: `file`

| Property | Type |
| --- | --- |
| `file` | `string` |

## `BrandingResponse`

Type: `object`

| Property | Type |
| --- | --- |
| `favicon` | `AssetMeta \| null` |
| `logo` | `AssetMeta \| null` |

## `BuilderRoles`

Type: `object`

Required: `roles`

| Property | Type |
| --- | --- |
| `roles` | `array[string]` |

## `ChangeOut`

Type: `object`

Required: `kind`, `field`, `options`

| Property | Type |
| --- | --- |
| `field` | `string \| null` |
| `kind` | `string` |
| `options` | `array[string]` |

## `CheckOut`

Type: `object`

Required: `can_apply`, `problems`, `remarks`, `changes`, `records`

| Property | Type |
| --- | --- |
| `can_apply` | `boolean` |
| `changes` | `array[ChangeOut]` |
| `problems` | `array[ProblemOut]` |
| `records` | `integer` |
| `remarks` | `array[ProblemOut]` |

## `ClearCustomFieldValues`

Type: `object`

Required: `records`

| Property | Type |
| --- | --- |
| `records` | `integer` |

## `CompanyBrandingResponse`

Type: `object`

Required: `company_id`, `company`, `tenant`

| Property | Type |
| --- | --- |
| `company` | `BrandingResponse` |
| `company_id` | `string` |
| `tenant` | `BrandingResponse` |

## `CompanyHintOut`

Type: `object`

Required: `code`

| Property | Type |
| --- | --- |
| `code` | `string` |
| `params` | `object` |

## `CompanyHintsOut`

Type: `object`

Required: `hints`

| Property | Type |
| --- | --- |
| `hints` | `array[CompanyHintOut]` |

## `CompiledEntity`

Type: `object`

Required: `key`, `module`, `table`, `label`, `metadata_version`

| Property | Type |
| --- | --- |
| `caller_read_only_fields` | `array[string] \| null` |
| `caller_rights` | `object \| null` |
| `fields` | `array[CompiledField]` |
| `has_attachments` | `boolean` |
| `is_child` | `boolean` |
| `is_submittable` | `boolean` |
| `key` | `string` |
| `label` | `string` |
| `ledger` | `LedgerConfig \| null` |
| `metadata_version` | `integer` |
| `module` | `string` |
| `naming` | `object \| null` |
| `search_fields` | `array[string]` |
| `singleton` | `boolean` |
| `table` | `string` |
| `title_field` | `string \| null` |
| `tree` | `TreeConfig \| null` |
| `views` | `object` |
| `workflow` | `object \| null` |
| `workflow_offers` | `array[object]` |
| `workflow_problem` | `string \| null` |

## `CompiledField`

Type: `object`

Required: `name`, `type`, `label`, `storage`, `module`

| Property | Type |
| --- | --- |
| `allow_on_submit` | `boolean` |
| `default` | `JsonValue` |
| `depends_on` | `string \| null` |
| `holds_id` | `boolean` |
| `ignore_user_permissions` | `boolean` |
| `in_filter` | `boolean` |
| `in_list_view` | `boolean` |
| `label` | `string` |
| `line_of` | `LineOf \| null` |
| `module` | `string` |
| `name` | `string` |
| `needs_value` | `boolean` |
| `options` | `object \| null` |
| `permlevel` | `integer` |
| `personal_data` | `boolean` |
| `read_only` | `boolean` |
| `required` | `boolean` |
| `server_default` | `boolean` |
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

## `CountryDefaultsOut`

Type: `object`

Required: `code`, `name`, `language`, `locale`, `currency`, `tax_id_label`

| Property | Type |
| --- | --- |
| `code` | `string` |
| `currency` | `string` |
| `default_tax_provider` | `string \| null` |
| `language` | `string` |
| `locale` | `string` |
| `name` | `string` |
| `tax_id_hint` | `string \| null` |
| `tax_id_label` | `string` |
| `tax_id_pattern` | `string \| null` |

## `CountryListOut`

Type: `object`

| Property | Type |
| --- | --- |
| `countries` | `array[CountryPackOut]` |
| `selected` | `string \| null` |
| `selected_pack` | `CountryPackOut \| null` |

## `CountryPackOut`

Type: `object`

Required: `defaults`

| Property | Type |
| --- | --- |
| `available` | `boolean` |
| `defaults` | `CountryDefaultsOut` |
| `reason` | `string \| null` |

## `CountryPackResponse`

Type: `object`

Required: `country`

| Property | Type |
| --- | --- |
| `country` | `CountryPackOut` |
| `selected` | `boolean` |

## `CustomFieldCreate`

Type: `object`

Required: `name`, `type`, `label`

| Property | Type |
| --- | --- |
| `default` | `string \| integer \| number \| boolean \| null` |
| `help_text` | `string \| null` |
| `in_filter` | `boolean \| null` |
| `in_list_view` | `boolean` |
| `label` | `string` |
| `name` | `string` |
| `options` | `array[string] \| null` |
| `personal_data` | `boolean \| null` |
| `required` | `boolean` |
| `target` | `string \| null` |
| `type` | `string` |

## `CustomFieldPatch`

Type: `object`

| Property | Type |
| --- | --- |
| `default` | `string \| integer \| number \| boolean \| null` |
| `help_text` | `string \| null` |
| `in_filter` | `boolean \| null` |
| `in_list_view` | `boolean \| null` |
| `label` | `string \| null` |
| `options` | `array[string] \| null` |
| `personal_data` | `boolean \| null` |
| `required` | `boolean \| null` |

## `CustomFieldResponse`

Type: `object`

Required: `name`, `type`, `label`

| Property | Type |
| --- | --- |
| `default` | `string \| integer \| number \| boolean \| null` |
| `help_text` | `string \| null` |
| `in_filter` | `boolean` |
| `in_list_view` | `boolean` |
| `label` | `string` |
| `name` | `string` |
| `options` | `array[string] \| null` |
| `orphaned` | `boolean` |
| `personal_data` | `boolean` |
| `required` | `boolean` |
| `target` | `string \| null` |
| `type` | `string` |

## `CustomFieldValuesResponse`

Type: `object`

Required: `records`

| Property | Type |
| --- | --- |
| `clearing` | `boolean` |
| `deleted_type` | `string \| null` |
| `personal_data` | `boolean` |
| `records` | `integer` |

## `CustomizationItem`

Type: `object`

Required: `id`, `kind`, `target`, `payload`

| Property | Type |
| --- | --- |
| `id` | `string` |
| `kind` | `string` |
| `orphan_reason` | `string \| null` |
| `orphaned` | `boolean` |
| `payload` | `object` |
| `target` | `string` |

## `CustomizationPreviewRequest`

Type: `object`

Required: `kind`

| Property | Type |
| --- | --- |
| `field` | `string \| null` |
| `kind` | `string` |
| `operations` | `array[object] \| null` |
| `property` | `string \| null` |
| `value` | `object` |
| `view` | `string \| null` |
| `workflow` | `object \| null` |

## `DisableRequest`

Type: `object`

| Property | Type |
| --- | --- |
| `force` | `boolean` |
| `preview` | `boolean` |

## `DisableResultOut`

Type: `object`

Required: `target`

| Property | Type |
| --- | --- |
| `applied` | `boolean` |
| `target` | `string` |
| `to_disable` | `array[string]` |
| `unaffected` | `array[string]` |

## `DocumentRights`

Type: `object`

Required: `write`, `read_only_fields`

| Property | Type |
| --- | --- |
| `read_only_fields` | `array[string]` |
| `write` | `boolean` |

## `DraftRestore`

Type: `object`

Required: `version`, `applied_version`

| Property | Type |
| --- | --- |
| `applied_version` | `integer` |
| `version` | `integer` |

## `DraftVersion`

Type: `object`

Required: `version`

| Property | Type |
| --- | --- |
| `version` | `integer` |

## `EmailPreference`

Type: `object`

Required: `email_enabled`

| Property | Type |
| --- | --- |
| `email_enabled` | `boolean` |

## `EmailPreferencePut`

Type: `object`

Required: `email_enabled`

| Property | Type |
| --- | --- |
| `email_enabled` | `boolean` |

## `EnableRequest`

Type: `object`

| Property | Type |
| --- | --- |
| `preview` | `boolean` |

## `EnableResultOut`

Type: `object`

Required: `requested`

| Property | Type |
| --- | --- |
| `already_enabled` | `array[string]` |
| `applied` | `boolean` |
| `requested` | `string` |
| `to_enable` | `array[string]` |

## `EntityDefinitionCreate`

Type: `object`

Required: `definition`

| Property | Type |
| --- | --- |
| `definition` | `_Definition` |
| `permissions` | `_Permissions` |

## `EntityDefinitionListOut`

Type: `object`

Required: `items`

| Property | Type |
| --- | --- |
| `items` | `array[EntityDefinitionSummaryOut]` |

## `EntityDefinitionOut`

Type: `object`

Required: `key`, `version`, `is_draft`, `applied_version`, `definition`, `permissions`, `modified_at`, `modified_by`

| Property | Type |
| --- | --- |
| `applied_version` | `integer \| null` |
| `definition` | `object` |
| `is_draft` | `boolean` |
| `key` | `string` |
| `modified_at` | `string (date-time)` |
| `modified_by` | `string (uuid) \| null` |
| `permissions` | `array[object]` |
| `version` | `integer` |

## `EntityDefinitionSave`

Type: `object`

Required: `definition`, `permissions`, `version`

| Property | Type |
| --- | --- |
| `definition` | `_Definition` |
| `permissions` | `_Permissions` |
| `version` | `integer` |

## `EntityDefinitionSummaryOut`

Type: `object`

Required: `key`, `label`, `is_child`, `version`, `is_draft`, `applied_version`, `modified_at`, `modified_by`

| Property | Type |
| --- | --- |
| `applied_version` | `integer \| null` |
| `is_child` | `boolean` |
| `is_draft` | `boolean` |
| `key` | `string` |
| `label` | `string` |
| `modified_at` | `string (date-time)` |
| `modified_by` | `string (uuid) \| null` |
| `version` | `integer` |

## `FeatureStateOut`

Type: `object`

Required: `id`

| Property | Type |
| --- | --- |
| `available` | `boolean` |
| `id` | `string` |
| `provider` | `string \| null` |
| `reason` | `string \| null` |

## `FeatureUseOut`

Type: `object`

Required: `feature`, `fallback`

| Property | Type |
| --- | --- |
| `fallback` | `string` |
| `feature` | `string` |
| `reason` | `string \| null` |

## `FeaturesResponse`

Type: `object`

| Property | Type |
| --- | --- |
| `features` | `array[FeatureStateOut]` |

## `FileState`

Type: `'waiting' | 'ready' | 'failed' | 'expired'`

## `FileUrl`

Type: `object`

Required: `url`

| Property | Type |
| --- | --- |
| `url` | `string` |

## `FrontendBundleSignatureOut`

Type: `object`

Required: `key_id`, `value`

| Property | Type |
| --- | --- |
| `key_id` | `string` |
| `value` | `string` |

## `FrontendModuleEntryOut`

Type: `object`

Required: `module`, `version`, `entry`, `integrity`

| Property | Type |
| --- | --- |
| `depends` | `array[string]` |
| `entry` | `string` |
| `files` | `array[object]` |
| `integrity` | `string` |
| `module` | `string` |
| `pages` | `array[string]` |
| `shared` | `object` |
| `signature` | `FrontendBundleSignatureOut \| null` |
| `version` | `string` |

## `FrontendModulesResponse`

Type: `object`

| Property | Type |
| --- | --- |
| `modules` | `array[FrontendModuleEntryOut]` |
| `signing` | `FrontendSigningOut` |

## `FrontendSigningOut`

Type: `object`

| Property | Type |
| --- | --- |
| `key_id` | `string \| null` |
| `public_key` | `object \| null` |
| `required` | `boolean` |

## `HTTPValidationError`

Type: `object`

| Property | Type |
| --- | --- |
| `detail` | `array[ValidationError]` |

## `HealthOut`

Type: `object`

| Property | Type |
| --- | --- |
| `database` | `string` |
| `installed_modules` | `integer` |
| `status` | `string` |
| `tenants` | `integer` |

## `InspectorLayer`

Type: `object`

Required: `layer`, `effect`, `detail`

| Property | Type |
| --- | --- |
| `detail` | `object` |
| `effect` | `string` |
| `layer` | `string` |

## `InspectorResult`

Type: `object`

Required: `user_id`, `entity_key`, `right`, `document_id`, `allowed`, `layers`

| Property | Type |
| --- | --- |
| `allowed` | `boolean` |
| `document_id` | `string \| null` |
| `entity_key` | `string` |
| `layers` | `array[InspectorLayer]` |
| `right` | `string` |
| `user_id` | `string` |

## `InvitationListOut`

Type: `object`

Required: `invitations`, `total`

| Property | Type |
| --- | --- |
| `invitations` | `array[InvitationOut]` |
| `total` | `integer` |

## `InvitationOut`

Type: `object`

Required: `id`, `email`, `status`

| Property | Type |
| --- | --- |
| `accepted_at` | `string \| null` |
| `created_at` | `string \| null` |
| `email` | `string` |
| `email_sent` | `boolean` |
| `expires_at` | `string \| null` |
| `id` | `string (uuid)` |
| `module_profile_id` | `string (uuid) \| null` |
| `module_profile_name` | `string \| null` |
| `role_ids` | `array[string (uuid)]` |
| `role_names` | `array[string]` |
| `role_profile_id` | `string (uuid) \| null` |
| `role_profile_name` | `string \| null` |
| `status` | `string` |
| `user_type` | `string` |

## `InviteIn`

Type: `object`

Required: `email`

| Property | Type |
| --- | --- |
| `email` | `string` |
| `module_profile_id` | `string (uuid) \| null` |
| `role_ids` | `array[string (uuid)]` |
| `role_profile_id` | `string (uuid) \| null` |
| `user_type` | `string` |

## `IssuedSecretOut`

Type: `object`

Required: `id`, `client_id`, `client_secret`, `expires_at`

| Property | Type |
| --- | --- |
| `client_id` | `string (uuid)` |
| `client_secret` | `string` |
| `expires_at` | `string (date-time) \| null` |
| `id` | `string (uuid)` |

## `JobOut`

Type: `object`

Required: `id`, `operation`, `module`, `state`

| Property | Type |
| --- | --- |
| `created_at` | `string` |
| `error` | `string \| null` |
| `finished_at` | `string \| null` |
| `id` | `string` |
| `log` | `string` |
| `module` | `string` |
| `operation` | `string` |
| `progress` | `object` |
| `requested_by` | `string \| null` |
| `state` | `string` |
| `updated_at` | `string` |

## `JsonValue`

Type: `string | integer | number | boolean | array[JsonValue] | object | null`

## `LanguageListOut`

Type: `object`

Required: `languages`, `default_language`, `allowed_languages`, `current`

| Property | Type |
| --- | --- |
| `allowed_languages` | `array[string]` |
| `current` | `string` |
| `default_language` | `string \| null` |
| `languages` | `array[LanguageOut]` |

## `LanguageOut`

Type: `object`

Required: `code`, `name`, `english_name`, `direction`

| Property | Type |
| --- | --- |
| `beta` | `boolean` |
| `code` | `string` |
| `direction` | `string` |
| `english_name` | `string` |
| `name` | `string` |
| `pseudo` | `boolean` |

## `LedgerConfig`

Type: `object`

Required: `dimensions`, `amounts`

| Property | Type |
| --- | --- |
| `allow_negative` | `boolean` |
| `amounts` | `array[string]` |
| `dimensions` | `array[string]` |

## `LimitModel`

Type: `object`

Required: `entity`, `values`

| Property | Type |
| --- | --- |
| `entity` | `string` |
| `values` | `array[string (uuid)]` |

## `LineOf`

Type: `object`

Required: `document`, `entity`

| Property | Type |
| --- | --- |
| `document` | `string` |
| `entity` | `string` |

## `MatrixCellSave`

Type: `object`

Required: `entity`, `role`, `rights`

| Property | Type |
| --- | --- |
| `entity` | `string` |
| `if_owner` | `boolean` |
| `permlevel` | `integer` |
| `rights` | `object` |
| `role` | `string` |

## `MemberBody`

Type: `object`

Required: `user_id`

| Property | Type |
| --- | --- |
| `user_id` | `string (uuid)` |

## `ModuleDetailOut`

Type: `object`

Required: `name`, `title`, `version`

| Property | Type |
| --- | --- |
| `application` | `boolean` |
| `author` | `string \| null` |
| `auto_install` | `boolean \| array[string]` |
| `category` | `string \| null` |
| `demo` | `array[string]` |
| `dependents` | `array[string]` |
| `depends` | `array[string]` |
| `description` | `string \| null` |
| `enabled` | `boolean` |
| `icon` | `string \| null` |
| `installed` | `boolean` |
| `name` | `string` |
| `provides_entities` | `array[ProvidedEntityOut]` |
| `provides_features` | `array[string]` |
| `provides_roles` | `array[string]` |
| `summary` | `string \| null` |
| `title` | `string` |
| `unmet_uses` | `array[UnmetUseOut]` |
| `uses` | `array[FeatureUseOut]` |
| `version` | `string` |
| `website` | `string \| null` |

## `ModulePlanOut`

Type: `object`

Required: `module`

| Property | Type |
| --- | --- |
| `already_installed` | `array[string]` |
| `applied` | `boolean` |
| `module` | `string` |
| `pending_migrations` | `object` |
| `to_install` | `array[string]` |

## `ModuleProfileCreate`

Type: `object`

Required: `name`

| Property | Type |
| --- | --- |
| `blocked_modules` | `array[string]` |
| `description` | `string \| null` |
| `name` | `string` |

## `ModuleProfilePatch`

Type: `object`

| Property | Type |
| --- | --- |
| `blocked_modules` | `array[string] \| null` |
| `description` | `string \| null` |
| `name` | `string \| null` |

## `ModuleSummaryOut`

Type: `object`

Required: `name`, `title`

| Property | Type |
| --- | --- |
| `application` | `boolean` |
| `category` | `string \| null` |
| `dependents` | `array[string]` |
| `enabled` | `boolean` |
| `icon` | `string \| null` |
| `installed` | `boolean` |
| `name` | `string` |
| `summary` | `string \| null` |
| `title` | `string` |
| `unmet_uses` | `array[UnmetUseOut]` |

## `MyFile`

Type: `object`

Required: `module`, `id`, `made_at`, `kind`, `state`

| Property | Type |
| --- | --- |
| `available_until` | `string (date-time) \| null` |
| `document_id` | `string (uuid) \| null` |
| `entity_key` | `string \| null` |
| `format` | `string \| null` |
| `id` | `string (uuid)` |
| `kind` | `string` |
| `made_at` | `string (date-time)` |
| `module` | `string` |
| `name` | `string \| null` |
| `note` | `string \| null` |
| `problem` | `string \| null` |
| `record_type` | `string \| null` |
| `repeatable` | `boolean` |
| `state` | `FileState` |

## `MyFiles`

Type: `object`

Required: `items`

| Property | Type |
| --- | --- |
| `incomplete` | `boolean` |
| `items` | `array[MyFile]` |
| `next_cursor` | `string \| null` |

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

## `NotificationItem`

Type: `object`

Required: `id`, `template`, `subject`, `body_text`, `created_at`

| Property | Type |
| --- | --- |
| `body_html` | `string \| null` |
| `body_text` | `string` |
| `created_at` | `string` |
| `emptied_at` | `string \| null` |
| `id` | `string` |
| `link_entity` | `string \| null` |
| `link_id` | `string \| null` |
| `link_page` | `string \| null` |
| `read_at` | `string \| null` |
| `subject` | `string` |
| `template` | `string` |

## `NotificationList`

Type: `object`

Required: `items`

| Property | Type |
| --- | --- |
| `items` | `array[NotificationItem]` |
| `next_cursor` | `string \| null` |

## `PendingInvitationOut`

Type: `object`

Required: `invitation_id`, `tenant_id`, `tenant_name`, `tenant_slug`

| Property | Type |
| --- | --- |
| `created_at` | `string \| null` |
| `expires_at` | `string \| null` |
| `invitation_id` | `string (uuid)` |
| `role_profile_name` | `string \| null` |
| `roles` | `array[string]` |
| `tenant_id` | `string (uuid)` |
| `tenant_name` | `string` |
| `tenant_slug` | `string` |
| `user_type` | `string` |

## `PlatformModuleOut`

Type: `object`

Required: `name`, `title`

| Property | Type |
| --- | --- |
| `application` | `boolean` |
| `available_version` | `string \| null` |
| `installed_version` | `string \| null` |
| `name` | `string` |
| `state` | `string` |
| `tenants_using` | `integer` |
| `title` | `string` |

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

## `ProblemOut`

Type: `object`

Required: `path`, `message`

| Property | Type |
| --- | --- |
| `message` | `string` |
| `path` | `array[string \| integer]` |

## `ProfileOut`

Type: `object`

Required: `id`

| Property | Type |
| --- | --- |
| `default_company_id` | `string (uuid) \| null` |
| `display_name` | `string \| null` |
| `email` | `string \| null` |
| `id` | `string (uuid)` |
| `language` | `string \| null` |
| `last_sign_in_at` | `string \| null` |
| `roles` | `array[string]` |
| `time_zone` | `string \| null` |
| `user_type` | `string` |

## `PropertyOverrideCreate`

Type: `object`

Required: `field`, `property`, `value`

| Property | Type |
| --- | --- |
| `field` | `string` |
| `property` | `string` |
| `value` | `object` |

## `PropertyOverrideResponse`

Type: `object`

Required: `id`, `field`, `property`, `value`

| Property | Type |
| --- | --- |
| `field` | `string` |
| `id` | `string` |
| `orphaned` | `boolean` |
| `property` | `string` |
| `value` | `object` |

## `PropertyOverrideUpdate`

Type: `object`

Required: `value`

| Property | Type |
| --- | --- |
| `value` | `object` |

## `ProvidedEntityOut`

Type: `object`

Required: `key`, `label`

| Property | Type |
| --- | --- |
| `key` | `string` |
| `label` | `string` |

## `ReadAllResult`

Type: `object`

Required: `marked`

| Property | Type |
| --- | --- |
| `marked` | `integer` |

## `RecordTypeOut`

Type: `object`

Required: `entity`, `module`, `label`, `actions`, `field_levels`, `links`

| Property | Type |
| --- | --- |
| `actions` | `array[string]` |
| `entity` | `string` |
| `field_levels` | `array[integer]` |
| `label` | `string` |
| `links` | `array[string]` |
| `module` | `string` |
| `module_label` | `string` |

## `RepointRequest`

Type: `object`

| Property | Type |
| --- | --- |
| `field` | `string \| null` |
| `target` | `string \| null` |

## `RoleCreate`

Type: `object`

Required: `name`

| Property | Type |
| --- | --- |
| `description` | `string \| null` |
| `desk_access` | `boolean` |
| `name` | `string` |

## `RolePatch`

Type: `object`

| Property | Type |
| --- | --- |
| `description` | `string \| null` |
| `desk_access` | `boolean \| null` |
| `name` | `string \| null` |

## `RoleProfileCreate`

Type: `object`

Required: `name`

| Property | Type |
| --- | --- |
| `description` | `string \| null` |
| `name` | `string` |
| `roles` | `array[string]` |

## `RoleProfilePatch`

Type: `object`

| Property | Type |
| --- | --- |
| `description` | `string \| null` |
| `name` | `string \| null` |
| `roles` | `array[string] \| null` |

## `SavedFilter`

Type: `object`

Required: `name`, `filter`

| Property | Type |
| --- | --- |
| `filter` | `object` |
| `name` | `string` |

## `ScopeModel`

Type: `object`

Required: `entity`, `actions`

| Property | Type |
| --- | --- |
| `actions` | `array[string]` |
| `entity` | `string` |
| `field_levels` | `array[integer]` |

## `ScopeOptionsOut`

Type: `object`

Required: `items`

| Property | Type |
| --- | --- |
| `items` | `array[RecordTypeOut]` |

## `SecretIssue`

Type: `object`

| Property | Type |
| --- | --- |
| `expires_in_days` | `integer \| null` |
| `overlap_hours` | `integer` |

## `SecretOut`

Type: `object`

Required: `id`, `hint`, `created_at`, `created_by`, `created_by_name`, `created_by_left`, `not_in_effect`, `expires_at`, `last_used_at`

| Property | Type |
| --- | --- |
| `created_at` | `string (date-time)` |
| `created_by` | `string (uuid) \| null` |
| `created_by_left` | `boolean` |
| `created_by_name` | `string \| null` |
| `expires_at` | `string (date-time) \| null` |
| `hint` | `string` |
| `id` | `string (uuid)` |
| `last_used_at` | `string (date-time) \| null` |
| `not_in_effect` | `object` |

## `ServiceAccountCreate`

Type: `object`

Required: `name`

| Property | Type |
| --- | --- |
| `description` | `string \| null` |
| `limits` | `array[LimitModel]` |
| `name` | `string` |
| `scopes` | `array[ScopeModel]` |

## `ServiceAccountListOut`

Type: `object`

Required: `items`

| Property | Type |
| --- | --- |
| `items` | `array[ServiceAccountOut]` |

## `ServiceAccountOut`

Type: `object`

Required: `id`, `user_id`, `name`, `description`, `enabled`, `scopes`, `limits`, `granted_by`, `granted_by_name`, `granted_by_left`, `not_in_effect`, `secrets`, `created_at`, `version`

| Property | Type |
| --- | --- |
| `created_at` | `string (date-time)` |
| `description` | `string \| null` |
| `enabled` | `boolean` |
| `granted_by` | `string (uuid) \| null` |
| `granted_by_left` | `boolean` |
| `granted_by_name` | `string \| null` |
| `id` | `string (uuid)` |
| `limits` | `array[LimitModel]` |
| `name` | `string` |
| `not_in_effect` | `object` |
| `scopes` | `array[ScopeModel]` |
| `secrets` | `array[SecretOut]` |
| `user_id` | `string (uuid)` |
| `version` | `integer` |

## `ServiceAccountPatch`

Type: `object`

Required: `version`

| Property | Type |
| --- | --- |
| `description` | `string \| null` |
| `enabled` | `boolean \| null` |
| `limits` | `array[LimitModel] \| null` |
| `name` | `string \| null` |
| `scopes` | `array[ScopeModel] \| null` |
| `version` | `integer` |

## `SessionOut`

Type: `object`

Required: `session_id`

| Property | Type |
| --- | --- |
| `created_at` | `string \| null` |
| `ip` | `string \| null` |
| `not_after` | `string \| null` |
| `refreshed_at` | `string \| null` |
| `session_id` | `string (uuid)` |
| `user_agent` | `string \| null` |

## `SessionsOut`

Type: `object`

Required: `user_id`

| Property | Type |
| --- | --- |
| `last_sign_in_at` | `string \| null` |
| `sessions` | `array[SessionOut]` |
| `user_id` | `string (uuid)` |

## `ShareCreate`

Type: `object`

Required: `entity_key`, `document_id`

| Property | Type |
| --- | --- |
| `can_share` | `boolean` |
| `can_submit` | `boolean` |
| `can_write` | `boolean` |
| `document_id` | `string (uuid)` |
| `entity_key` | `string` |
| `shared_with_user_id` | `string (uuid) \| null` |

## `ShareOut`

Type: `object`

Required: `id`, `entity_key`, `document_id`, `shared_with_user_id`, `can_write`, `can_submit`, `can_share`, `created_by`, `created_at`

| Property | Type |
| --- | --- |
| `can_share` | `boolean` |
| `can_submit` | `boolean` |
| `can_write` | `boolean` |
| `created_at` | `string` |
| `created_by` | `string (uuid) \| null` |
| `document_id` | `string (uuid)` |
| `entity_key` | `string` |
| `id` | `string (uuid)` |
| `shared_with_user_id` | `string (uuid) \| null` |

## `SignOutOut`

Type: `object`

Required: `revoked`

| Property | Type |
| --- | --- |
| `revoked` | `integer` |

## `SortSpec`

Type: `object`

Required: `field`

| Property | Type |
| --- | --- |
| `direction` | `string` |
| `field` | `string` |

## `StringOverrideCreate`

Type: `object`

Required: `target`, `language`, `value`

| Property | Type |
| --- | --- |
| `language` | `string` |
| `target` | `string` |
| `value` | `string` |

## `StringOverrideResponse`

Type: `object`

Required: `id`, `target`, `language`, `value`

| Property | Type |
| --- | --- |
| `id` | `string (uuid)` |
| `language` | `string` |
| `target` | `string` |
| `value` | `string` |

## `StringsOut`

Type: `object`

Required: `language`, `strings`

| Property | Type |
| --- | --- |
| `language` | `string` |
| `strings` | `object` |

## `SubscriptionCreate`

Type: `object`

Required: `title`, `target_url`, `event_types`

| Property | Type |
| --- | --- |
| `active` | `boolean` |
| `event_types` | `array[string]` |
| `target_url` | `string` |
| `title` | `string` |

## `SwitchTenantRequest`

Type: `object`

Required: `tenant_id`

| Property | Type |
| --- | --- |
| `tenant_id` | `string (uuid)` |

## `TaxProviderOut`

Type: `object`

Required: `code`, `label`

| Property | Type |
| --- | --- |
| `available` | `boolean` |
| `code` | `string` |
| `label` | `string` |
| `reason` | `string \| null` |

## `TaxProvidersResponse`

Type: `object`

| Property | Type |
| --- | --- |
| `providers` | `array[TaxProviderOut]` |

## `TenantCreateOut`

Type: `object`

Required: `slug`, `name`, `admin_email`, `admin_password_once`

| Property | Type |
| --- | --- |
| `admin_email` | `string` |
| `admin_password_once` | `string` |
| `enabled_modules` | `array[string]` |
| `name` | `string` |
| `slug` | `string` |
| `status` | `string` |

## `TenantCreateRequest`

Type: `object`

Required: `slug`, `admin_email`

| Property | Type |
| --- | --- |
| `admin_email` | `string` |
| `modules` | `array[string]` |
| `name` | `string \| null` |
| `slug` | `string` |

## `TenantDetailOut`

Type: `object`

Required: `slug`, `name`, `status`

| Property | Type |
| --- | --- |
| `enabled_modules` | `array[string]` |
| `name` | `string` |
| `slug` | `string` |
| `status` | `string` |
| `users` | `integer` |

## `TenantLanguageOut`

Type: `object`

Required: `id`, `name`, `slug`, `default_language`, `allowed_languages`

| Property | Type |
| --- | --- |
| `allowed_languages` | `array[string] \| null` |
| `default_language` | `string \| null` |
| `id` | `string (uuid)` |
| `name` | `string` |
| `slug` | `string` |

## `TenantMembership`

Type: `object`

Required: `id`, `name`, `slug`, `current`

| Property | Type |
| --- | --- |
| `current` | `boolean` |
| `default_company_id` | `string (uuid) \| null` |
| `id` | `string (uuid)` |
| `name` | `string` |
| `slug` | `string` |
| `status` | `'active' \| 'suspended'` |
| `time_zone` | `string \| null` |

## `TenantModuleDisableOut`

Type: `object`

Required: `target`

| Property | Type |
| --- | --- |
| `applied` | `boolean` |
| `target` | `string` |
| `to_disable` | `array[string]` |
| `unaffected` | `array[string]` |

## `TenantModuleDisableRequest`

Type: `object`

| Property | Type |
| --- | --- |
| `force` | `boolean` |
| `preview` | `boolean` |

## `TenantModuleEnableOut`

Type: `object`

Required: `requested`

| Property | Type |
| --- | --- |
| `already_enabled` | `array[string]` |
| `applied` | `boolean` |
| `requested` | `string` |
| `to_enable` | `array[string]` |

## `TenantModuleEnableRequest`

Type: `object`

| Property | Type |
| --- | --- |
| `preview` | `boolean` |

## `TenantSummaryOut`

Type: `object`

Required: `slug`, `name`, `status`

| Property | Type |
| --- | --- |
| `enabled_modules` | `array[string]` |
| `name` | `string` |
| `slug` | `string` |
| `status` | `string` |
| `users` | `integer` |

## `ThemeModeResponse`

Type: `object`

| Property | Type |
| --- | --- |
| `mode` | `string` |

## `ThemeResponse`

Type: `object`

Required: `id`, `name`, `css`, `etag`

| Property | Type |
| --- | --- |
| `company_id` | `string \| null` |
| `company_layer` | `object \| null` |
| `css` | `string` |
| `etag` | `string` |
| `id` | `string` |
| `name` | `string` |
| `override` | `object \| null` |

## `TreeConfig`

Type: `object`

Required: `parent`

| Property | Type |
| --- | --- |
| `max_depth` | `integer` |
| `parent` | `string` |

## `UninstallPreviewOut`

Type: `object`

Required: `module`

| Property | Type |
| --- | --- |
| `applied` | `boolean` |
| `dependents` | `array[string]` |
| `enabled_tenants` | `array[string]` |
| `enabled_tenants_count` | `integer` |
| `module` | `string` |
| `requires_confirm` | `string` |

## `UninstallRequest`

Type: `object`

| Property | Type |
| --- | --- |
| `confirm` | `string \| null` |
| `purge` | `boolean` |

## `UnmetUseOut`

Type: `object`

Required: `feature`, `fallback`

| Property | Type |
| --- | --- |
| `fallback` | `string` |
| `feature` | `string` |
| `providers` | `array[string]` |

## `UnreadCount`

Type: `object`

Required: `count`

| Property | Type |
| --- | --- |
| `count` | `integer` |
| `newest_id` | `string \| null` |

## `UpdateProfileIn`

Type: `object`

| Property | Type |
| --- | --- |
| `default_company_id` | `string (uuid) \| null` |
| `display_name` | `string \| null` |
| `language` | `string \| null` |
| `time_zone` | `string \| null` |

## `UpdateTenantLanguageIn`

Type: `object`

| Property | Type |
| --- | --- |
| `allowed_languages` | `array[string] \| null` |
| `default_language` | `string \| null` |

## `UpdateUserIn`

Type: `object`

| Property | Type |
| --- | --- |
| `display_name` | `string \| null` |
| `module_profile_ids` | `array[string (uuid)] \| null` |
| `role_ids` | `array[string (uuid)] \| null` |
| `role_profile_ids` | `array[string (uuid)] \| null` |
| `user_type` | `string \| null` |

## `UserListOut`

Type: `object`

Required: `users`, `total`

| Property | Type |
| --- | --- |
| `total` | `integer` |
| `users` | `array[UserOut]` |

## `UserOut`

Type: `object`

Required: `id`

| Property | Type |
| --- | --- |
| `deactivated_at` | `string \| null` |
| `display_name` | `string \| null` |
| `email` | `string \| null` |
| `id` | `string (uuid)` |
| `is_active` | `boolean` |
| `last_sign_in_at` | `string \| null` |
| `member_since` | `string \| null` |
| `module_profile_ids` | `array[string (uuid)]` |
| `module_profiles` | `array[string]` |
| `role_ids` | `array[string (uuid)]` |
| `role_profile_ids` | `array[string (uuid)]` |
| `role_profiles` | `array[string]` |
| `roles` | `array[string]` |
| `user_type` | `string` |

## `UserPermissionBulk`

Type: `object`

Required: `user_ids`, `entity_key`, `value`

| Property | Type |
| --- | --- |
| `apply_to_all` | `boolean` |
| `entities` | `array[string]` |
| `entity_key` | `string` |
| `is_default` | `boolean` |
| `user_ids` | `array[string (uuid)]` |
| `value` | `string (uuid)` |

## `UserPermissionCreate`

Type: `object`

Required: `user_id`, `entity_key`, `value`

| Property | Type |
| --- | --- |
| `apply_to_all` | `boolean` |
| `entities` | `array[string]` |
| `entity_key` | `string` |
| `is_default` | `boolean` |
| `user_id` | `string (uuid)` |
| `value` | `string (uuid)` |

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

## `ViewPatchCreate`

Type: `object`

Required: `view`, `operations`

| Property | Type |
| --- | --- |
| `operations` | `array[object]` |
| `view` | `string` |

## `ViewPatchResponse`

Type: `object`

Required: `id`, `view`, `target`, `operations`

| Property | Type |
| --- | --- |
| `id` | `string` |
| `operations` | `array[object]` |
| `orphaned` | `boolean` |
| `target` | `string` |
| `view` | `string` |

## `ViewPatchUpdate`

Type: `object`

Required: `operations`

| Property | Type |
| --- | --- |
| `operations` | `array[object]` |

## `WorkflowPutRequest`

Type: `object`

Required: `states`, `transitions`

| Property | Type |
| --- | --- |
| `states` | `array[object]` |
| `transitions` | `array[object]` |
| `workflow` | `string \| null` |

## `WorkflowResponse`

Type: `object`

Required: `entity`, `workflow`, `base`

| Property | Type |
| --- | --- |
| `base` | `object \| null` |
| `customized` | `boolean` |
| `entity` | `string` |
| `orphan_reason` | `string \| null` |
| `orphaned` | `boolean` |
| `workflow` | `object \| null` |

## `_Definition`

Type: `object`

## `_Permissions`

Type: `array[object]`
