<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Event Log（事件账本） (`event-log`)

[← API reference index](../api-reference.md)

统一事件账本的分页读取与统计；只读投影。

- Operations: 2

## Operations

### `GET /api/v1/event-log` — Event Log

- Operation ID: `event_log_api_v1_event_log_get`
- Tags: `event-log`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_id` | query | no | `string \| null` | - |
| `workflow_id` | query | no | `string \| null` | - |
| `event_type` | query | no | `string \| null` | - |
| `after_id` | query | no | `integer` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `EventLedgerRowOut[]`

**Response example**

```json
[
  {
    "id": 1,
    "ts": "string",
    "event_type": "string",
    "event_schema_version": 1,
    "task_id": "task-1",
    "workflow_id": "workflow-1"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{tid}/events` — Task Events

- Operation ID: `task_events_api_v1_tasks__tid__events_get`
- Tags: `event-log`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `after_id` | query | no | `integer` | - |
| `limit` | query | no | `integer` | - |
| `kinds` | query | no | `string \| null` | - |
| `workflow_id` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `EventLedgerRowOut[]`

**Response example**

```json
[
  {
    "id": 1,
    "ts": "string",
    "event_type": "string",
    "event_schema_version": 1,
    "task_id": "task-1",
    "workflow_id": "workflow-1"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
