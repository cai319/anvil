<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Inbox（人类收件箱） (`inbox`)

[← API reference index](../api-reference.md)

人类 L1/L2 决策收件箱的聚合读取与已阅确认；L4 通知不进入收件箱。

- Operations: 2

## State transitions

### task

任务生命周期（审批与执行门禁由服务层校验）。

- Vocabulary: `TASK_STATUSES`
- States: `todo`, `in_progress`, `in_review`, `done`, `closed`

| From | To | Trigger |
|---|---|---|
| `todo` | `in_progress` | claim / workflow step starts / planning starts |
| `in_progress` | `in_review` | submit (workflow steps complete) |
| `in_review` | `done` | final review approve / acceptance |
| `in_review` | `in_progress` | final review reject (rework) |
| `todo` | `closed` | cancel / manual close |
| `in_progress` | `closed` | cancel / manual close |
| `in_review` | `closed` | cancel / manual close |
| `closed` | `todo` | reopen |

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

### `GET /api/v1/inbox` — Get Inbox

- Operation ID: `get_inbox_api_v1_inbox_get`
- Tags: `inbox`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

聚合人类决策点（L1/L2）；L4 仅通知不进入收件箱。

``count`` 只统计需要人类动作的条目；``notice_count`` 保留兼容值 0。
L4 记录仍在 ``/human-todos``、时间线与审计中；旧通知的已阅仍可通过
``POST /inbox/ack`` 完成。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `InboxOut`

**Response example**

```json
{
  "count": 1,
  "notice_count": 1,
  "items": [
    {
      "id": "item-1",
      "kind": "string",
      "title": "Example",
      "detail": "string",
      "task_id": "task-1",
      "task_title": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/inbox/ack` — Ack Inbox Item

- Operation ID: `ack_inbox_item_api_v1_inbox_ack_post`
- Tags: `inbox`
- **Idempotency**: **Idempotent** — 确认已读是状态幂等的；重复 ack 同一 item 结果一致。

人工确认一条仅通知条目已阅（不唤醒任何角色）。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`

**Request example**

```json
{
  "item_id": "todo-1"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `InboxAckOut`

**Response example**

```json
{
  "ok": true,
  "item_id": "item-1"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |
