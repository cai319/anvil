<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Human Todos（人工待办） (`human-todos`)

[← API reference index](../api-reference.md)

统一人类待办的读取、确认与解决；收件箱是人类待办的展示投影。

- Operations: 6

## Operations

### `GET /api/v1/human-todos` — List Human Todos

- Operation ID: `list_human_todos_api_v1_human_todos_get`
- Tags: `human-todos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

List human todos, defaulting to open, with kind/state/task/SLA filters.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `kind` | query | no | `string \| null` | - |
| `state` | query | no | `string \| null` | - |
| `task_id` | query | no | `string \| null` | - |
| `overdue` | query | no | `boolean` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `HumanTodosOut`

**Response example**

```json
{
  "count": 1,
  "items": [
    {
      "id": "item-1",
      "object_type": "string",
      "object_id": "object-1",
      "action": "string",
      "kind": "string",
      "state": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/human-todos/{todo_id}` — Get Human Todo

- Operation ID: `get_human_todo_api_v1_human_todos__todo_id__get`
- Tags: `human-todos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `todo_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `HumanTodoOut`

**Response example**

```json
{
  "id": "item-1",
  "object_type": "string",
  "object_id": "object-1",
  "action": "string",
  "kind": "string",
  "state": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/human-todos/{todo_id}/ack` — Ack Human Todo

- Operation ID: `ack_human_todo_api_v1_human_todos__todo_id__ack_post`
- Tags: `human-todos`
- **Idempotency**: **Idempotent** — HumanTodo 确认是状态幂等的；重复调用保持已确认。

Acknowledge an L4 notice (resolves it); other kinds are a 409.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `todo_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `HumanTodoAckOut`

**Response example**

```json
{
  "ok": true,
  "id": "item-1",
  "state": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/human-todos/{todo_id}/dismiss` — Dismiss Human Todo

- Operation ID: `dismiss_human_todo_api_v1_human_todos__todo_id__dismiss_post`
- Tags: `human-todos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Dismiss an open blocker-escalation todo (L2/L3 ``blocker:escalate``).

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `todo_id` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `HumanTodoDismissIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `HumanTodoOut`

**Response example**

```json
{
  "id": "item-1",
  "object_type": "string",
  "object_id": "object-1",
  "action": "string",
  "kind": "string",
  "state": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/human-todos/{todo_id}/recover` — Recover Human Todo

- Operation ID: `recover_human_todo_api_v1_human_todos__todo_id__recover_post`
- Tags: `human-todos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

对仍然有效的步骤失败待办执行一次人工恢复，返回最新待办。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `todo_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `HumanTodoRecoverIn`

**Request example**

```json
{
  "option": "retry_slice",
  "step_id": "step-1",
  "updated_at": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `HumanTodoOut`

**Response example**

```json
{
  "id": "item-1",
  "object_type": "string",
  "object_id": "object-1",
  "action": "string",
  "kind": "string",
  "state": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/human-todos/{todo_id}/resolve` — Resolve Human Todo

- Operation ID: `resolve_human_todo_api_v1_human_todos__todo_id__resolve_post`
- Tags: `human-todos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Resolve an L3 platform-ops todo; L1/L2/L4 use their own action.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `todo_id` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `HumanTodoResolveIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `HumanTodoOut`

**Response example**

```json
{
  "id": "item-1",
  "object_type": "string",
  "object_id": "object-1",
  "action": "string",
  "kind": "string",
  "state": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
