<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Reminders（提醒） (`reminders`)

[← API reference index](../api-reference.md)

定时/事件提醒的增删改查与触发记录。

- Operations: 5

## Operations

### `GET /api/v1/reminders` — List Reminders

- Operation ID: `list_reminders_api_v1_reminders_get`
- Tags: `reminders`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `role_slug` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ReminderOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "role_slug": "string",
    "kind": "string",
    "cron_expr": "string",
    "fire_at": "string",
    "when_condition": "string",
    "status": "string",
    "created_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/reminders` — Add Reminder

- Operation ID: `add_reminder_api_v1_reminders_post`
- Tags: `reminders`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `ReminderOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "kind": "string",
  "cron_expr": "string",
  "fire_at": "string",
  "when_condition": "string",
  "status": "string",
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/reminders/{rid}` — Update Reminder

- Operation ID: `update_reminder_api_v1_reminders__rid__put`
- Tags: `reminders`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `ReminderOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "kind": "string",
  "cron_expr": "string",
  "fire_at": "string",
  "when_condition": "string",
  "status": "string",
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/reminders/{rid}` — Delete Reminder

- Operation ID: `delete_reminder_api_v1_reminders__rid__delete`
- Tags: `reminders`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/reminders/{rid}/fire-now` — Fire Now

- Operation ID: `fire_now_api_v1_reminders__rid__fire_now_post`
- Tags: `reminders`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

手动触发（调试用）：创建对应 run 并标记 reminder 已触发。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RunOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "task_id": "task-1",
  "status": "created",
  "profile_snapshot": "string",
  "worktree_path": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
