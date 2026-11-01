---
title: "config_as_code module"
sidebar_position: 4
---

<!--
GENERATED — do not edit by hand. Regenerate with:
`uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py`
-->

# `config_as_code` module

Operations of this optional module (`ARCHITECTURE.md` §9.11). They exist only in distributions that include the module; excluding it removes these paths and changes nothing else.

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
