---
title: "webhooks module"
sidebar_position: 4
---

<!--
GENERATED — do not edit by hand. Regenerate with:
`uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py`
-->

# `webhooks` module

Operations of this optional module (`ARCHITECTURE.md` §9.11). They exist only in distributions that include the module; excluding it removes these paths and changes nothing else.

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
