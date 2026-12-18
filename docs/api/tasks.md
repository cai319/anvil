<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Tasks（任务） (`tasks`)

[← API reference index](../api-reference.md)

任务创建、生命周期、澄清简报、工作流、委派/派遣、问题板与时间线。

- Operations: 80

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

### claim

任务角色认领状态。

- Vocabulary: `CLAIM_STATUSES`
- States: `pending`, `working`, `submitted`, `released`, `approved`

| From | To | Trigger |
|---|---|---|
| `pending` | `working` | role starts work |
| `working` | `submitted` | role submits claim |
| `submitted` | `approved` | human approves |
| `submitted` | `released` | claim released / rejected |

### finding

问题发现项状态；withdrawn 为作者撤回终态，不计入门禁。

- Vocabulary: `FINDING_STATUSES`
- States: `draft`, `submitted`, `confirmed`, `false_positive`, `changes_requested`, `withdrawn`

| From | To | Trigger |
|---|---|---|
| `draft` | `submitted` | submit finding |
| `submitted` | `confirmed` | reviewer confirms |
| `submitted` | `false_positive` | reviewer marks false positive |
| `submitted` | `changes_requested` | reviewer requests changes |
| `changes_requested` | `submitted` | resubmit finding |
| `draft` | `withdrawn` | author withdraws |
| `submitted` | `withdrawn` | author withdraws |

### mention

任务内 @human 提及生命周期状态。

- Vocabulary: `MENTION_STATES`
- States: `live`, `answered`, `superseded`, `suppressed`

| From | To | Trigger |
|---|---|---|
| `live` | `answered` | human/role replies |
| `live` | `superseded` | newer mention or object terminal |
| `live` | `suppressed` | terminal task/board state |

### dispatch

任务派遣派生状态（task_dispatches 的读模型）。

- Vocabulary: `DISPATCH_STATUSES`
- States: `none`, `open`, `return_ready`, `returning`, `returned`, `no_return`, `cancelled`

| From | To | Trigger |
|---|---|---|
| `none` | `open` | child task created |
| `open` | `return_ready` | child task done |
| `return_ready` | `returning` | return delivery started |
| `returning` | `returned` | parent acknowledged return |
| `returning` | `no_return` | no parent delivery needed |
| `open` | `cancelled` | dispatch cancelled |

## Operations

### `POST /api/v1/delegation-requests/{rid}/consume` — Consume Delegation Request

- Operation ID: `consume_delegation_request_api_v1_delegation_requests__rid__consume_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

父 step 角色消费请求并创建 delegation（谁委派谁创建）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks` — List Tasks

- Operation ID: `list_tasks_api_v1_tasks_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `status` | query | no | `string \| null` | - |
| `assignee` | query | no | `string \| null` | - |
| `workspace_id` | query | no | `string \| null` | - |
| `type` | query | no | `string \| null` | - |
| `tag` | query | no | `string \| null` | - |
| `parent_id` | query | no | `string \| null` | - |
| `include_archived` | query | no | `boolean` | - |
| `archived_only` | query | no | `boolean` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "title": "Example",
    "type": "string",
    "status": "todo",
    "awaiting_human": true,
    "awaiting_human_reason": "string",
    "created_at": "string",
    "updated_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks` — Create Task

- Operation ID: `create_task_api_v1_tasks_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `TaskIn`

**Request example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "priority": "string",
  "tags": [
    "string"
  ],
  "repo": "string"
}
```

#### Response

Success status: `201`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/archive-completed` — Archive Completed Tasks

- Operation ID: `archive_completed_tasks_api_v1_tasks_archive_completed_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `workspace_id` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ArchiveCompletedOut`

**Response example**

```json
{
  "archived": 1,
  "ids": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/page` — List Tasks Page

- Operation ID: `list_tasks_page_api_v1_tasks_page_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

任务列表紧凑投影 + 游标分页 (#449)。

默认只返回活跃窗口（未归档的 todo/in_progress/in_review），历史
done/closed 用 ``scope=history`` 或 ``status=`` 查看，归档用
``scope=archived``。旧的 ``GET /tasks`` 保留给 CLI/旧调用方兼容。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `scope` | query | no | `string \| null` | active (default) \| history \| all \| archived |
| `status` | query | no | `string \| null` | status filter; comma-separated allowed |
| `assignee` | query | no | `string \| null` | - |
| `workspace_id` | query | no | `string \| null` | - |
| `type` | query | no | `string \| null` | - |
| `tag` | query | no | `string \| null` | - |
| `parent_id` | query | no | `string \| null` | - |
| `include_archived` | query | no | `boolean` | - |
| `archived_only` | query | no | `boolean` | - |
| `limit` | query | no | `integer` | - |
| `cursor` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskListPageOut`

**Response example**

```json
{
  "items": [
    {
      "id": "item-1",
      "title": "Example",
      "type": "string",
      "status": "todo",
      "awaiting_human": true,
      "awaiting_human_reason": "string",
      "created_at": "string",
      "updated_at": "string"
    }
  ],
  "next_cursor": "string",
  "has_more": true,
  "total": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/role-states` — Task Role States Batch

- Operation ID: `task_role_states_batch_api_v1_tasks_role_states_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

批量角色状态（Lobby/列表页）；按任务读取权限过滤。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_ids` | query | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskRoleStatesBatchOut`

**Response example**

```json
{
  "tasks": {
    "key": [
      {
        "role_slug": "string",
        "state": "working",
        "queued": 1,
        "working_here": true,
        "busy_elsewhere": true
      }
    ]
  }
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/status-summary` — Task Status Summary

- Operation ID: `task_status_summary_api_v1_tasks_status_summary_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

大厅/任务卡用的批量角色状态源：当前 workflow + 每角色最近一次 run。

只返回展示所需字段；前端 taskRoleState 需要 workflow（失败/返工/等待人工）和
最近 run（包括 completed/failed 等终态），不能只依赖 active runs。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_ids` | query | no | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskStatusSummaryOut[]`

**Response example**

```json
[
  {
    "task_id": "task-1",
    "workflow": {},
    "run_statuses": {
      "key": {}
    }
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}` — Get Task

- Operation ID: `get_task_api_v1_tasks__tid__get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `PATCH /api/v1/tasks/{tid}` — Patch Task

- Operation ID: `patch_task_api_v1_tasks__tid__patch`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `force` | query | no | `boolean` | - |

#### Request

Request body: **required**, content type `application/json`, schema `TaskPatch`

**Request example**

```json
{
  "title": "Example",
  "type": "string",
  "priority": "string",
  "tags": [
    "string"
  ],
  "status": "string",
  "repo": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `DELETE /api/v1/tasks/{tid}` — Delete Task

- Operation ID: `delete_task_api_v1_tasks__tid__delete`
- Tags: `tasks`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

物理删除任务（含 runs/评论/依赖）。有活跃 run 或子任务时需 force=true。

数据库状态迁移同步完成并立即返回；大 workspace/worktree/日志清理在后台
job 中异步执行（可在响应头 ``X-Anvil-Job-Id`` 或 ``GET /jobs`` 查询/重试）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `force` | query | no | `boolean` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/activities` — Task Activities

- Operation ID: `task_activities_api_v1_tasks__tid__activities_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

任务活动事件（评论 / @提及 / run 迁移）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ActivityOut[]`

**Response example**

```json
[
  {
    "id": 1,
    "task_id": "task-1",
    "run_id": "run-1",
    "role_slug": "string",
    "kind": "string",
    "content": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/archive` — Archive Task

- Operation ID: `archive_task_api_v1_tasks__tid__archive_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/assign` — Assign Roles

- Operation ID: `assign_roles_api_v1_tasks__tid__assign_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

绑定任务参与角色（团队协作，多角色）。body: {roles: [slug, ...]}

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/assign-existing` — Assign Existing Roles

- Operation ID: `assign_existing_roles_api_v1_tasks__tid__assign_existing_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

规划者追加**现有角色**；已有 Roster 时先提交角色追加提案给 human。

- 空 Roster：planner/onboarding 可直接绑定，不需要 HITL。
- 已有 Roster：只追加新角色（不替换、不移除）；新增项必须来自 human 已批准的
  `role_suggestion`（apply_mode=authorize）提案。没有批准时自动创建/更新提案并
  @human，返回 202；human 反馈/批准后 planner 重试本接口即可。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `PlannerRunOut`

**Response example**

```json
{
  "mode": "string",
  "planner": "string",
  "clarification": "string",
  "run": "string",
  "draft_id": "draft-1",
  "draft_kind": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/bids` — Task Bids

- Operation ID: `task_bids_api_v1_tasks__tid__bids_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

认领出价记录（score 策略为 v2；先到先得模式下为空）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `object[]`

**Response example**

```json
[
  {}
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/cancel` — Cancel Task

- Operation ID: `cancel_task_api_v1_tasks__tid__cancel_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/children` — List Children

- Operation ID: `list_children_api_v1_tasks__tid__children_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

委派/派遣子任务的统一投影（relation_type 区分行为，字段归一）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskChildrenOut`

**Response example**

```json
{
  "items": [
    {
      "relation_type": "delegation",
      "relation_id": "relation-1",
      "task_id": "task-1",
      "title": "Example",
      "status": "string",
      "type": "string"
    }
  ],
  "counts": {
    "total": 1,
    "delegation": 1,
    "dispatch": 1
  }
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/claim` — Claim Task

- Operation ID: `claim_task_api_v1_tasks__tid__claim_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `ClaimIn`

**Request example**

```json
{
  "paths": [
    "string"
  ],
  "work_class": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/clarification` — Get Clarification

- Operation ID: `get_clarification_api_v1_tasks__tid__clarification_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

读取任务简报与澄清状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ClarificationStateOut`

**Response example**

```json
{
  "task_id": "task-1",
  "status": "string",
  "version": 1,
  "round": 1,
  "max_rounds": 1,
  "ledger": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `PUT /api/v1/tasks/{tid}/clarification/brief` — Edit Clarification Brief

- Operation ID: `edit_clarification_brief_api_v1_tasks__tid__clarification_brief_put`
- Tags: `tasks`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

human 编辑已确认简报；有活跃 planner run / pending 草案时拒绝。

编辑成功后做源头处理：失败且待恢复的 planner run 会被取代（自动恢复不再
按旧简报规划）；任务仍没有 workflow 时直接新起规划，避免「报错了但没有
出路」。已有 workflow 时只更新简报，重排由 human 显式触发。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `ClarificationStateOut`

**Response example**

```json
{
  "task_id": "task-1",
  "status": "string",
  "version": 1,
  "round": 1,
  "max_rounds": 1,
  "ledger": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/clarification/confirm` — Confirm Clarification

- Operation ID: `confirm_clarification_api_v1_tasks__tid__clarification_confirm_post`
- Tags: `tasks`
- **Idempotency**: **Idempotent** — 同一简报版本重复确认幂等；版本已变化时返回 409。

human 确认简报：写版本/强度，自动启动 planner run。

规范接受意图为 ``accept_open`` / ``accept_open_question_ids``；旧客户端
的 ``acknowledge_open_questions=true`` 作为兼容别名映射为 ``accept_open``。
可选 ``expected_version`` 与当前版本不一致时返回 409。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `PlannerRunOut`

**Response example**

```json
{
  "mode": "string",
  "planner": "string",
  "clarification": "string",
  "run": "string",
  "draft_id": "draft-1",
  "draft_kind": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `PUT /api/v1/tasks/{tid}/clarification/draft` — Save Clarification Draft

- Operation ID: `save_clarification_draft_api_v1_tasks__tid__clarification_draft_put`
- Tags: `tasks`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

Cindy 通过 CLI 更新简报草稿；human 也可代写。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `ClarificationStateOut`

**Response example**

```json
{
  "task_id": "task-1",
  "status": "string",
  "version": 1,
  "round": 1,
  "max_rounds": 1,
  "ledger": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/clarification/draft/validate` — Validate Clarification Draft

- Operation ID: `validate_clarification_draft_api_v1_tasks__tid__clarification_draft_validate_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

只读校验简报草稿：返回与保存/确认一致的后端权威门控结果。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `ClarificationStateOut`

**Response example**

```json
{
  "task_id": "task-1",
  "status": "string",
  "version": 1,
  "round": 1,
  "max_rounds": 1,
  "ledger": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/clarification/import` — Import Workspace Brief

- Operation ID: `import_workspace_brief_api_v1_tasks__tid__clarification_import_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

human 查看后导入为草稿；必须显式 reviewed=true，导入后仍需结构化确认。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `ClarificationStateOut`

**Response example**

```json
{
  "task_id": "task-1",
  "status": "string",
  "version": 1,
  "round": 1,
  "max_rounds": 1,
  "ledger": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/clarification/ledger` — Get Clarification Ledger

- Operation ID: `get_clarification_ledger_api_v1_tasks__tid__clarification_ledger_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

读取任务的澄清记录（轮次 + 题目）；权限与任务时间线一致。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ClarificationLedgerOut`

**Response example**

```json
{
  "task_id": "task-1",
  "summary": {
    "rounds": 1,
    "recorded_rounds": 1,
    "questions": 1,
    "has_records": true,
    "max_rounds": 1,
    "answered": 1
  },
  "metrics": "string",
  "rounds": [
    {
      "round": 1,
      "run_id": "run-1",
      "source_activity_id": 1,
      "format_valid": true,
      "diagnostic": "string",
      "created_at": "string"
    }
  ],
  "unattached_brief_changes": [
    {
      "field": "string",
      "change_type": "string",
      "old_value": "string",
      "new_value": "string",
      "from_version": 1,
      "to_version": 1
    }
  ],
  "truncated": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/clarification/questions/accept` — Accept Clarification Questions

- Operation ID: `accept_clarification_questions_api_v1_tasks__tid__clarification_questions_accept_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

human 显式接受非阻塞开放问题；返回最新 BriefState 投影。

``question_ids`` omitted/null accepts every open question; explicit empty
``[]`` accepts none. Optional ``expected_version`` rejects concurrent
changes with 409.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `ClarificationStateOut`

**Response example**

```json
{
  "task_id": "task-1",
  "status": "string",
  "version": 1,
  "round": 1,
  "max_rounds": 1,
  "ledger": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/clarification/questions/resolve` — Resolve Clarification Question

- Operation ID: `resolve_clarification_question_api_v1_tasks__tid__clarification_questions_resolve_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Cindy（任务 planner）按 id 收束已答复问题；human 也可显式收束。

必须提供指向简报内容字段的 ``folded_into``；blocking 问题在无 human
回答或 human 编辑依据时拒绝 Cindy 单方面收束。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `ClarificationStateOut`

**Response example**

```json
{
  "task_id": "task-1",
  "status": "string",
  "version": 1,
  "round": 1,
  "max_rounds": 1,
  "ledger": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/clarification/skip` — Skip Clarification

- Operation ID: `skip_clarification_api_v1_tasks__tid__clarification_skip_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

human 跳过澄清：按今天的行为启动 planner（无简报）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `PlannerRunOut`

**Response example**

```json
{
  "mode": "string",
  "planner": "string",
  "clarification": "string",
  "run": "string",
  "draft_id": "draft-1",
  "draft_kind": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/clarification/start` — Start Clarification

- Operation ID: `start_clarification_api_v1_tasks__tid__clarification_start_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

human 主动开始/重新开始首次规划前的澄清。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `PlannerRunOut`

**Response example**

```json
{
  "mode": "string",
  "planner": "string",
  "clarification": "string",
  "run": "string",
  "draft_id": "draft-1",
  "draft_kind": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/clarification/versions` — Clarification Versions

- Operation ID: `clarification_versions_api_v1_tasks__tid__clarification_versions_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `object[]`

**Response example**

```json
[
  {}
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/clarification/workspace-brief` — Preview Workspace Brief

- Operation ID: `preview_workspace_brief_api_v1_tasks__tid__clarification_workspace_brief_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

human 只读查看工作区 brief.json；不写 DB、不自动导入。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ClarificationBriefOut`

**Response example**

```json
{
  "goal": "string",
  "true_intent": "string",
  "non_goals": [
    "string"
  ],
  "constraints": [
    "string"
  ],
  "acceptance": [
    "string"
  ],
  "assumptions": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/comment` — Comment Task

- Operation ID: `comment_task_api_v1_tasks__tid__comment_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `CommentIn`

**Request example**

```json
{
  "body": "string",
  "criteria": {},
  "expect_activity_id": 1,
  "force": true
}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/config-snapshot` — Task Config Snapshot

- Operation ID: `task_config_snapshot_api_v1_tasks__tid__config_snapshot_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskConfigSnapshotOut`

**Response example**

```json
{
  "task_id": "task-1",
  "snapshot": {},
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/decisions` — List Decisions

- Operation ID: `list_decisions_api_v1_tasks__tid__decisions_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Slice 级决策请求：pending / answered / superseded / cancelled。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `state` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DecisionRequestOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "task_id": "task-1",
    "workflow_id": "workflow-1",
    "execution_no": 1,
    "slice_id": "slice-1",
    "role_slug": "string",
    "created_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/delegation-requests` — List Delegation Requests

- Operation ID: `list_delegation_requests_api_v1_tasks__tid__delegation_requests_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

结构化委派请求列表：PM 发起的 pending 请求对任务参与者可见。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `status` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DelegationRequestOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "task_id": "task-1",
    "workflow_id": "workflow-1",
    "parent_step_id": "parent_step-1",
    "assignee": "string",
    "artifact_step_id": "artifact_step-1",
    "created_at": "string",
    "updated_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/delegation-requests` — Create Delegation Request

- Operation ID: `create_delegation_request_api_v1_tasks__tid__delegation_requests_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

PM/协调者登记结构化委派请求：不创建 tasks 行，只唤醒父 step 角色。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `DelegationRequestIn`

**Request example**

```json
{
  "parent_step_id": "parent_step-1",
  "assignee": "string",
  "artifact_step_id": "artifact_step-1",
  "blocking_step_id": "blocking_step-1",
  "scope_paths": [
    "string"
  ],
  "acceptance": [
    "string"
  ]
}
```

#### Response

Success status: `201`, content type `application/json`, schema `DelegationRequestOut`

**Response example**

```json
{
  "id": "item-1",
  "task_id": "task-1",
  "workflow_id": "workflow-1",
  "parent_step_id": "parent_step-1",
  "assignee": "string",
  "artifact_step_id": "artifact_step-1",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/delegation/accept` — Accept Delegation

- Operation ID: `accept_delegation_api_v1_tasks__tid__delegation_accept_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/delegation/accept-covered` — Accept Covered Delegation

- Operation ID: `accept_covered_delegation_api_v1_tasks__tid__delegation_accept_covered_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

发布者把尚未提交的委派按「已被覆盖」验收；子任务 done，父步骤继续。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `DelegationCloseoutIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/delegation/reject` — Reject Delegation

- Operation ID: `reject_delegation_api_v1_tasks__tid__delegation_reject_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/delegation/withdraw` — Withdraw Delegation

- Operation ID: `withdraw_delegation_api_v1_tasks__tid__delegation_withdraw_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

发布者在负责人提交前撤回未开始的委派；子任务 closed，父步骤门释放。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `DelegationCloseoutIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/delegations` — List Delegations

- Operation ID: `list_delegations_api_v1_tasks__tid__delegations_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

父任务下的委派工单（含旧子任务），供「委派」页签/step 详情使用。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DelegationOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "title": "Example",
    "type": "string",
    "status": "todo",
    "parent_id": "parent-1",
    "parent_step_id": "parent_step-1",
    "created_at": "string",
    "updated_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/deliverables` — Get Task Deliverables

- Operation ID: `get_task_deliverables_api_v1_tasks__tid__deliverables_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

任务交付件读模型：聚合当前执行步骤证据里的 file/artifact/url。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskDeliverablesOut`

**Response example**

```json
{
  "task_id": "task-1",
  "count": 1,
  "core_count": 1,
  "process_count": 1,
  "items": [
    {
      "id": "item-1",
      "deliverable_id": "deliverable-1",
      "kind": "string",
      "ref": "string",
      "title": "Example",
      "description": "string"
    }
  ],
  "by_kind": {
    "key": 1
  }
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/deliverables` — Create Task Deliverable

- Operation ID: `create_task_deliverable_api_v1_tasks__tid__deliverables_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

显式登记交付件；human 或任务参与角色可写。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `DeliverableIn`

**Request example**

```json
{
  "kind": "file",
  "title": "Example",
  "description": "string",
  "ref": "string",
  "step_id": "step-1",
  "finding_id": "finding-1"
}
```

#### Response

Success status: `201`, content type `application/json`, schema `DeliverableOut`

**Response example**

```json
{
  "id": "item-1",
  "deliverable_id": "deliverable-1",
  "kind": "string",
  "ref": "string",
  "title": "Example",
  "description": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/deliverables/completeness` — Get Deliverable Completeness

- Operation ID: `get_deliverable_completeness_api_v1_tasks__tid__deliverables_completeness_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Release gate read model: required categories, covered refs, missing/stale.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DeliverableCompletenessOut`

**Response example**

```json
{
  "task_id": "task-1",
  "required": [
    "string"
  ],
  "covered": {
    "key": [
      "string"
    ]
  },
  "missing": [
    "string"
  ],
  "stale": [
    {}
  ],
  "declared": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `PATCH /api/v1/tasks/{tid}/deliverables/{did}` — Update Task Deliverable

- Operation ID: `update_task_deliverable_api_v1_tasks__tid__deliverables__did__patch`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

修改显式登记交付件；自动聚合条目只读，返回 404。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `did` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `DeliverablePatch`

**Request example**

```json
{
  "kind": "string",
  "title": "Example",
  "description": "string",
  "ref": "string",
  "step_id": "step-1",
  "finding_id": "finding-1"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `DeliverableOut`

**Response example**

```json
{
  "id": "item-1",
  "deliverable_id": "deliverable-1",
  "kind": "string",
  "ref": "string",
  "title": "Example",
  "description": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `DELETE /api/v1/tasks/{tid}/deliverables/{did}` — Delete Task Deliverable

- Operation ID: `delete_task_deliverable_api_v1_tasks__tid__deliverables__did__delete`
- Tags: `tasks`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

删除显式登记交付件；自动聚合条目只读，返回 404。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `did` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/deliverables/{did}/archive` — Download Deliverable Archive

- Operation ID: `download_deliverable_archive_api_v1_tasks__tid__deliverables__did__archive_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Download an artifact directory as a zip; root-validated and temp-deleted.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `did` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/zip`, schema `string`

**Response example**

```json
"<binary>"
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/deliverables/{did}/entries` — List Deliverable Entries

- Operation ID: `list_deliverable_entries_api_v1_tasks__tid__deliverables__did__entries_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Directory index for an artifact deliverable (read-only, bounded).

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `did` | path | yes | `string` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DeliverableEntriesOut`

**Response example**

```json
{
  "task_id": "task-1",
  "deliverable_id": "deliverable-1",
  "root": "string",
  "count": 1,
  "total_bytes": 1,
  "truncated": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/deliverables/{did}/file` — Get Task Deliverable File

- Operation ID: `get_task_deliverable_file_api_v1_tasks__tid__deliverables__did__file_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

鉴权打开 file 类交付件；路径必须落在任务工作区/repo/agent 允许根内。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `did` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/octet-stream`, schema `string`

**Response example**

```json
"<binary>"
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/deps` — Add Deps

- Operation ID: `add_deps_api_v1_tasks__tid__deps_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `DepIn`

**Request example**

```json
{
  "depends_on": [
    "string"
  ]
}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/diff` — Task Diff

- Operation ID: `task_diff_api_v1_tasks__tid__diff_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

任务当前改动 + 越界文件（前端 diff 折叠区）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskDiffOut`

**Response example**

```json
{
  "files": [
    "string"
  ],
  "out_of_scope": [
    "string"
  ],
  "diff": "string",
  "stat": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/dispatch` — Dispatch Task

- Operation ID: `dispatch_task_api_v1_tasks__tid__dispatch_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

派发任务（owner 2026-10-19 计划先行默认化）。

- 多角色任务 → 先唤醒 onboarding 助理（Cindy）分析任务并设计工作流；
  草案进入人工审批（收件箱），批准后子任务按依赖自动派发。
- 单角色 / 关闭 onboarding → 直接唤醒参与角色。
- 已有待审草案 → 返回 pending_review（不重复规划）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `201`, content type `application/json`, schema `PlannerRunOut`

**Response example**

```json
{
  "mode": "string",
  "planner": "string",
  "clarification": "string",
  "run": "string",
  "draft_id": "draft-1",
  "draft_kind": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/dispatches` — List Dispatches

- Operation ID: `list_dispatches_api_v1_tasks__tid__dispatches_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskDispatchOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "source_task_id": "source_task-1",
    "source_workflow_id": "source_workflow-1",
    "source_step_id": "source_step-1",
    "source_cycle_key": "string",
    "requester_run_id": "requester_run-1",
    "target_task_id": "target_task-1",
    "reason_code": "string",
    "status": "open",
    "created_at": "string",
    "updated_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/dispatches` — Create Dispatch

- Operation ID: `create_dispatch_api_v1_tasks__tid__dispatches_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

创建一张来源 task 下的**派遣子任务**（不是 delegation，也不是顶层任务）。

与现有 `POST /{tid}/dispatch`（启动/规划）区分：这里的目标角色在全新上下文
工作，来源 task 只保留软关联，不阻塞、不共享对话。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `TaskDispatchOut`

**Response example**

```json
{
  "id": "item-1",
  "source_task_id": "source_task-1",
  "source_workflow_id": "source_workflow-1",
  "source_step_id": "source_step-1",
  "source_cycle_key": "string",
  "requester_run_id": "requester_run-1",
  "target_task_id": "target_task-1",
  "reason_code": "string",
  "status": "open",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/evaluations` — Get Task Evaluations

- Operation ID: `get_task_evaluations_api_v1_tasks__tid__evaluations_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

System execution evaluations per role; human or task role self.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskEvaluationsOut`

**Response example**

```json
{
  "task_id": "task-1",
  "enabled": true,
  "eligible": true,
  "count": 1,
  "evaluations": [
    {
      "evaluation_id": "evaluation-1",
      "role_slug": "string",
      "completion_key": "string",
      "completion_status": "string",
      "policy_kind": "string",
      "policy_version": "string",
      "status": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/heartbeat` — Heartbeat Task

- Operation ID: `heartbeat_task_api_v1_tasks__tid__heartbeat_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/knowledge` — List Task Knowledge

- Operation ID: `list_task_knowledge_api_v1_tasks__tid__knowledge_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `include_subtasks` | query | no | `boolean` | - |
| `deep` | query | no | `boolean` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskKnowledgeOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "task_id": "task-1",
    "task_title": "string",
    "task_status": "string",
    "workspace_id": "workspace-1",
    "workspace_name": "string",
    "origin": "task",
    "kind": "convention",
    "title": "Example",
    "tldr": "string",
    "body_md": "string",
    "status": "active",
    "created_at": "string",
    "updated_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/knowledge` — Create Task Knowledge

- Operation ID: `create_task_knowledge_api_v1_tasks__tid__knowledge_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `TaskKnowledgeOut`

**Response example**

```json
{
  "id": "item-1",
  "task_id": "task-1",
  "task_title": "string",
  "task_status": "string",
  "workspace_id": "workspace-1",
  "workspace_name": "string",
  "origin": "task",
  "kind": "convention",
  "title": "Example",
  "tldr": "string",
  "body_md": "string",
  "status": "active",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/knowledge-repos` — Get Task Knowledge Repos

- Operation ID: `get_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskKnowledgeReposOut`

**Response example**

```json
{
  "task_id": "task-1",
  "locked": true,
  "state": "string",
  "repos": [
    {}
  ],
  "scope": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/knowledge-repos/auto` — Reauto Task Knowledge Repos

- Operation ID: `reauto_task_knowledge_repos_api_v1_tasks__tid__knowledge_repos_auto_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

人工重新识别：解除锁定并重跑 deterministic 匹配；保留 human/cindy 行。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskKnowledgeReposOut`

**Response example**

```json
{
  "task_id": "task-1",
  "locked": true,
  "state": "string",
  "repos": [
    {}
  ],
  "scope": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/knowledge-repos/{repo}/accept` — Accept Suggested Repo

- Operation ID: `accept_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__accept_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `repo` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskKnowledgeReposOut`

**Response example**

```json
{
  "task_id": "task-1",
  "locked": true,
  "state": "string",
  "repos": [
    {}
  ],
  "scope": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/knowledge-repos/{repo}/dismiss` — Dismiss Suggested Repo

- Operation ID: `dismiss_suggested_repo_api_v1_tasks__tid__knowledge_repos__repo__dismiss_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `repo` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskKnowledgeReposOut`

**Response example**

```json
{
  "task_id": "task-1",
  "locked": true,
  "state": "string",
  "repos": [
    {}
  ],
  "scope": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/knowledge/explain` — Explain Task Knowledge

- Operation ID: `explain_task_knowledge_api_v1_tasks__tid__knowledge_explain_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

解释该任务起始上下文会带哪些知识（检索 scope/绑定/主题卡片）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `role` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `object`

**Response example**

```json
{}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `PATCH /api/v1/tasks/{tid}/knowledge/{kid}` — Update Task Knowledge

- Operation ID: `update_task_knowledge_api_v1_tasks__tid__knowledge__kid__patch`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

人工补全 proposed 任务知识，用于批准或晋升前修订。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `kid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskKnowledgeOut`

**Response example**

```json
{
  "id": "item-1",
  "task_id": "task-1",
  "task_title": "string",
  "task_status": "string",
  "workspace_id": "workspace-1",
  "workspace_name": "string",
  "origin": "task",
  "kind": "convention",
  "title": "Example",
  "tldr": "string",
  "body_md": "string",
  "status": "active",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `DELETE /api/v1/tasks/{tid}/knowledge/{kid}` — Delete Task Knowledge

- Operation ID: `delete_task_knowledge_api_v1_tasks__tid__knowledge__kid__delete`
- Tags: `tasks`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `kid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/knowledge/{kid}/approve` — Approve Task Knowledge

- Operation ID: `approve_task_knowledge_api_v1_tasks__tid__knowledge__kid__approve_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

人工批准任务级知识草稿（proposed → active）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `kid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskKnowledgeOut`

**Response example**

```json
{
  "id": "item-1",
  "task_id": "task-1",
  "task_title": "string",
  "task_status": "string",
  "workspace_id": "workspace-1",
  "workspace_name": "string",
  "origin": "task",
  "kind": "convention",
  "title": "Example",
  "tldr": "string",
  "body_md": "string",
  "status": "active",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/knowledge/{kid}/promote` — Promote Task Knowledge

- Operation ID: `promote_task_knowledge_api_v1_tasks__tid__knowledge__kid__promote_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

任务级知识卡 → 主题知识库草稿（人工/角色都可 propose，人工批准生效）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `kid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `KnowledgeCardOut`

**Response example**

```json
{
  "id": "item-1",
  "repo": "string",
  "repo_id": "repo-1",
  "kind": "string",
  "title": "Example",
  "tldr": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/mention` — Mention Task

- Operation ID: `mention_task_api_v1_tasks__tid__mention_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

@提及某角色，注入注意事项/上下文；@的是角色时唤醒该角色（raft inbox：@ 即拉入）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `PATCH /api/v1/tasks/{tid}/mentions/{mention_id}` — Edit Task Mention

- Operation ID: `edit_task_mention_api_v1_tasks__tid__mentions__mention_id__patch`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

作者编辑自己仍 live 的整条提及消息（保留 activity id，多收件人一起更新）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `mention_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/mentions/{mention_id}/withdraw` — Withdraw Task Mention

- Operation ID: `withdraw_task_mention_api_v1_tasks__tid__mentions__mention_id__withdraw_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

作者撤回自己仍 live 的整条提及消息；抑制所有未响应投递并解除待办。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `mention_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/note` — Context Note Task

- Operation ID: `context_note_task_api_v1_tasks__tid__note_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

写 task-wide 系统备注，供未来 slice/step 带入上下文；不唤醒任何角色。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/plan` — Plan Task

- Operation ID: `plan_task_api_v1_tasks__tid__plan_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

P1-0 计划先行：唤醒 planner 角色生成工作流草案（只拉起 planner，其余角色等批准后按依赖自动派发）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `201`, content type `application/json`, schema `PlannerRunOut`

**Response example**

```json
{
  "mode": "string",
  "planner": "string",
  "clarification": "string",
  "run": "string",
  "draft_id": "draft-1",
  "draft_kind": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/reopen` — Reopen Task

- Operation ID: `reopen_task_api_v1_tasks__tid__reopen_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/review` — Review Task

- Operation ID: `review_task_api_v1_tasks__tid__review_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `ReviewIn`

**Request example**

```json
{
  "approve": true,
  "feedback": "string",
  "rework_targets": [
    "string"
  ],
  "acceptance_criteria": [
    "string"
  ],
  "target_slice_id": "target_slice-1",
  "target_step_id": "target_step-1"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/role-states` — Task Role States

- Operation ID: `task_role_states_api_v1_tasks__tid__role_states_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

任务内角色状态（服务端单一推导）；前端只做标签/颜色映射。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskRoleStatesOut`

**Response example**

```json
{
  "task_id": "task-1",
  "roles": [
    {
      "role_slug": "string",
      "state": "working",
      "queued": 1,
      "working_here": true,
      "busy_elsewhere": true
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/subagents` — List Task Subagents

- Operation ID: `list_task_subagents_api_v1_tasks__tid__subagents_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

该任务相关 run 的运行时子代理观测记录（只读，不参与调度）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `status` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SubagentRecordOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "run_id": "run-1",
    "role_slug": "string",
    "task_id": "task-1",
    "tool_use_id": "tool_use-1",
    "tool_name": "string",
    "status": "string",
    "started_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/submit` — Submit Task

- Operation ID: `submit_task_api_v1_tasks__tid__submit_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `SubmitIn`

**Request example**

```json
{
  "summary": "string",
  "branch": "string",
  "changed_paths": [
    "string"
  ],
  "force_terminate_workflow": true
}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `GET /api/v1/tasks/{tid}/timeline` — Task Timeline

- Operation ID: `task_timeline_api_v1_tasks__tid__timeline_get`
- Tags: `tasks`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

任务会话时间线（游标分页/增量）：默认最近一页，可向更早加载或按 after_id 取增量。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `limit` | query | no | `integer` | - |
| `cursor` | query | no | `string \| null` | - |
| `after_id` | query | no | `string \| null` | incremental anchor: row key or continuation cursor (#450) |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TimelinePageOut`

**Response example**

```json
{
  "items": [
    {
      "key": "string",
      "ts": "string",
      "kind": "string",
      "role": "string",
      "task_id": "task-1",
      "run_id": "run-1",
      "seq": 1,
      "workflow_id": "workflow-1",
      "step_id": "step-1",
      "cycle_key": "string",
      "execution_no": 1,
      "payload": {}
    }
  ],
  "next_cursor": "string",
  "has_more": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/unarchive` — Unarchive Task

- Operation ID: `unarchive_task_api_v1_tasks__tid__unarchive_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/tasks/{tid}/unclaim` — Unclaim Task

- Operation ID: `unclaim_task_api_v1_tasks__tid__unclaim_post`
- Tags: `tasks`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "type": "string",
  "status": "todo",
  "awaiting_human": true,
  "awaiting_human_reason": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |
