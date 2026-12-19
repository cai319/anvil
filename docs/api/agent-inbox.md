<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Agent Inbox（角色收件箱） (`agent-inbox`)

[← API reference index](../api-reference.md)

角色自身的收件箱读取与游标提交；游标推进是幂等的。

- Operations: 2

## Operations

### `GET /api/v1/me/inbox` — Check Inbox

- Operation ID: `check_inbox_api_v1_me_inbox_get`
- Tags: `agent-inbox`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_id` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |
| `cycle_id` | query | no | `string \| null` | - |
| `slice_id` | query | no | `string \| null` | - |
| `task_wide` | query | no | `boolean` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `AgentInboxOut`

**Response example**

```json
{
  "task_id": "task-1",
  "cycle_key": "string",
  "cursor": 1,
  "unread": 1,
  "items": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/me/inbox/commit` — Commit Inbox

- Operation ID: `commit_inbox_api_v1_me_inbox_commit_post`
- Tags: `agent-inbox`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `AgentInboxCommitIn`

**Request example**

```json
{
  "task_id": "task-1",
  "task_wide": true,
  "cycle_id": "cycle-1",
  "slice_id": "slice-1",
  "up_to": 1
}
```

#### Response

Success status: `200`, content type `application/json`, schema `AgentInboxCommitOut`

**Response example**

```json
{
  "task_id": "task-1",
  "cycle_key": "string",
  "cursor": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
