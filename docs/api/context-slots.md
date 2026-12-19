<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Context Slots（上下文槽） (`context-slots`)

[← API reference index](../api-reference.md)

任务/角色的持久会话上下文槽绑定、决策、列表与回收。

- Operations: 4

## Operations

### `GET /api/v1/context-slots` — List Context Slots

- Operation ID: `list_context_slots_api_v1_context_slots_get`
- Tags: `context-slots`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `role_slug` | query | no | `string \| null` | - |
| `scope` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ContextSlotListOut`

**Response example**

```json
{
  "slots": [
    {
      "slot_id": "slot-1",
      "role_slug": "string",
      "scope": "string",
      "task_id": "task-1",
      "workflow_id": "workflow-1",
      "slice_id": "slice-1",
      "created_at": "string",
      "updated_at": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/context-slots/bind` — Bind Context Slot

- Operation ID: `bind_context_slot_api_v1_context_slots_bind_post`
- Tags: `context-slots`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `ContextSlotBindIn`

**Request example**

```json
{
  "role_slug": "string",
  "task_id": "task-1",
  "workflow_id": "workflow-1",
  "slice_id": "slice-1",
  "stage": "string",
  "reply_run_id": "reply_run-1"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `ContextSlotBindOut`

**Response example**

```json
{
  "slot_id": "slot-1",
  "scope": "string",
  "status": "string",
  "last_used_at": "string",
  "expires_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/context-slots/decision` — Decide Context Slot

- Operation ID: `decide_context_slot_api_v1_context_slots_decision_post`
- Tags: `context-slots`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `ContextSlotDecisionIn`

**Request example**

```json
{
  "role_slug": "string",
  "task_id": "task-1",
  "workflow_id": "workflow-1",
  "slice_id": "slice-1",
  "stage": "string",
  "reply_run_id": "reply_run-1"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `ContextSlotDecisionOut`

**Response example**

```json
{
  "scope": "string",
  "slot_id": "slot-1",
  "requested_mode": "string",
  "actual_mode": "string",
  "mode": "string",
  "reason": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/context-slots/reap` — Reap Context Slots

- Operation ID: `reap_context_slots_api_v1_context_slots_reap_post`
- Tags: `context-slots`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **optional**, content type `application/json`, schema `ContextSlotReapIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `ContextSlotReapOut`

**Response example**

```json
{
  "count": 1,
  "reaped": [
    {
      "slot_id": "slot-1",
      "role_slug": "string",
      "scope": "string",
      "reason": "string",
      "event_id": 1
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
