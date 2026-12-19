<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Mentions（提及与回复） (`mentions`)

[← API reference index](../api-reference.md)

任务内提及的回复、编辑与撤回。

- Operations: 2

## State transitions

### mention

任务内 @human 提及生命周期状态。

- Vocabulary: `MENTION_STATES`
- States: `live`, `answered`, `superseded`, `suppressed`

| From | To | Trigger |
|---|---|---|
| `live` | `answered` | human/role replies |
| `live` | `superseded` | newer mention or object terminal |
| `live` | `suppressed` | terminal task/board state |

## Operations

### `POST /api/v1/mentions/{mention_id}/reply` — Reply To Mention

- Operation ID: `reply_to_mention_api_v1_mentions__mention_id__reply_post`
- Tags: `mentions`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Reply to a recorded mention activity through the canonical endpoint.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `mention_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `MentionReplyIn`

**Request example**

```json
{
  "target": "string",
  "message": "string",
  "reply_scope": "string",
  "reply_to": "string",
  "source_address": {},
  "target_address": {}
}
```

#### Response

Success status: `200`, content type `application/json`, schema `MentionReplyOut`

**Response example**

```json
{
  "run_id": "run-1",
  "run_kind": "string",
  "status": "string",
  "queued": true,
  "temporary": true,
  "task_id": "task-1",
  "target_role_slug": "string",
  "reply_scope": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/replies` — Create Task Reply

- Operation ID: `create_task_reply_api_v1_tasks__tid__replies_post`
- Tags: `mentions`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Create an explicit reply run addressed by ``reply_scope``.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `MentionReplyIn`

**Request example**

```json
{
  "target": "string",
  "message": "string",
  "reply_scope": "string",
  "reply_to": "string",
  "source_address": {},
  "target_address": {}
}
```

#### Response

Success status: `200`, content type `application/json`, schema `MentionReplyOut`

**Response example**

```json
{
  "run_id": "run-1",
  "run_kind": "string",
  "status": "string",
  "queued": true,
  "temporary": true,
  "task_id": "task-1",
  "target_role_slug": "string",
  "reply_scope": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
