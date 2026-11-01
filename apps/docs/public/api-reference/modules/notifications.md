---
title: "notifications module"
sidebar_position: 4
---

<!--
GENERATED — do not edit by hand. Regenerate with:
`uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py`
-->

# `notifications` module

Operations of this optional module (`ARCHITECTURE.md` §9.11). They exist only in distributions that include the module; excluding it removes these paths and changes nothing else.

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
