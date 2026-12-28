---
title: "import_export module"
sidebar_position: 4
---

<!--
GENERATED — do not edit by hand. Regenerate with:
`uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py`
-->

# `import_export` module

Operations of this optional module (`ARCHITECTURE.md` §9.11). They exist only in distributions that include the module; excluding it removes these paths and changes nothing else.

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
