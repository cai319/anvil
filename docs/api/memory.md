<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Memory（记忆与知识） (`memory`)

[← API reference index](../api-reference.md)

角色/任务/共享笔记、经验、提案与会话重置。

- Operations: 39

## Operations

### `POST /api/v1/knowledge/reindex` — Reindex All

- Operation ID: `reindex_all_api_v1_knowledge_reindex_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Human-only reindex for one role or all roles.

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `ReindexAllOut`

**Response example**

```json
{
  "roles": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/lessons` — List Lessons

- Operation ID: `list_lessons_api_v1_lessons_get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `status` | query | no | `string \| null` | - |
| `repo` | query | no | `string \| null` | - |
| `q` | query | no | `string \| null` | - |
| `lifecycle` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `LessonOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "title": "Example",
    "tldr": "string",
    "content": "string",
    "fields": {},
    "tags": [
      "string"
    ],
    "created_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/lessons/consolidation/apply` — Lesson Consolidation Apply

- Operation ID: `lesson_consolidation_apply_api_v1_lessons_consolidation_apply_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Explicit human-only backlog pass: run consolidation in enforce mode.

One bounded, repo-rotating slice per call (``LESSON_CONSOLIDATION_POOL_LIMIT``
or ``limit``). Dry-run first; this is the one-off backlog migration a human
runs before the hourly job takes over.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `repo` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `LessonConsolidationApplyOut`

**Response example**

```json
{
  "mode": "string",
  "scanned": 1,
  "applied": 1,
  "audited": 1,
  "errors": 1,
  "actions": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/lessons/consolidation/dry-run` — Lesson Consolidation Dry Run

- Operation ID: `lesson_consolidation_dry_run_api_v1_lessons_consolidation_dry_run_get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Read-only pool consolidation plan grouped per repo (zero writes).

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `repo` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `LessonConsolidationDryRunOut`

**Response example**

```json
{
  "dry_run": true,
  "mode": "string",
  "planned_mode": "string",
  "limit": 1,
  "scanned": 1,
  "writes": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/lessons/consolidation/review` — Lesson Consolidation Review

- Operation ID: `lesson_consolidation_review_api_v1_lessons_consolidation_review_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Human verdict for one consolidation exception: merge or keep separate.

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `LessonConsolidationReviewIn`

**Request example**

```json
{
  "cluster_id": "cluster-1",
  "verdict": "string",
  "note": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `LessonConsolidationReviewOut`

**Response example**

```json
{
  "cluster_id": "cluster-1",
  "resolved": true,
  "verdict": "string",
  "state": "string",
  "submission_id": "submission-1",
  "canonical_id": "canonical-1"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/lessons/health` — Lesson Health

- Operation ID: `lesson_health_api_v1_lessons_health_get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Per-repo lesson lifecycle health; the soft cap is a notice, never a blocker.

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `LessonHealthOut`

**Response example**

```json
{
  "soft_cap": 1,
  "repos": [
    {
      "repo": "string",
      "active": 1,
      "archived": 1,
      "superseded": 1,
      "ready": 1,
      "over_threshold": true
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/lessons/pending` — List Pending Lessons

- Operation ID: `list_pending_lessons_api_v1_lessons_pending_get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `LessonOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "title": "Example",
    "tldr": "string",
    "content": "string",
    "fields": {},
    "tags": [
      "string"
    ],
    "created_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/lessons/pending` — Propose Lesson

- Operation ID: `propose_lesson_api_v1_lessons_pending_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `LessonIn`

**Request example**

```json
{
  "content": "string",
  "tags": [
    "string"
  ],
  "repo": "string",
  "source_task": "string",
  "title": "Example",
  "tldr": "string"
}
```

#### Response

Success status: `201`, content type `application/json`, schema `LessonOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "tldr": "string",
  "content": "string",
  "fields": {},
  "tags": [
    "string"
  ],
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/lessons/{lid}` — Get Lesson

- Operation ID: `get_lesson_api_v1_lessons__lid__get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `lid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `LessonOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "tldr": "string",
  "content": "string",
  "fields": {},
  "tags": [
    "string"
  ],
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/lessons/{lid}` — Update Lesson

- Operation ID: `update_lesson_api_v1_lessons__lid__put`
- Tags: `memory`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `lid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `LessonOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "tldr": "string",
  "content": "string",
  "fields": {},
  "tags": [
    "string"
  ],
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/lessons/{lid}` — Delete Lesson

- Operation ID: `delete_lesson_api_v1_lessons__lid__delete`
- Tags: `memory`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `lid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/lessons/{lid}/approve` — Approve Lesson

- Operation ID: `approve_lesson_api_v1_lessons__lid__approve_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `lid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `LessonApproveIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `LessonOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "tldr": "string",
  "content": "string",
  "fields": {},
  "tags": [
    "string"
  ],
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/lessons/{lid}/archive` — Archive Lesson

- Operation ID: `archive_lesson_api_v1_lessons__lid__archive_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Human 归档 approved 经验：移出检索，历史仍可读。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `lid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `LessonOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "tldr": "string",
  "content": "string",
  "fields": {},
  "tags": [
    "string"
  ],
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/lessons/{lid}/fill` — Fill Lesson

- Operation ID: `fill_lesson_api_v1_lessons__lid__fill_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

收割角色补全字段；必须一次满足知识提交前的必须条款。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `lid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `LessonOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "tldr": "string",
  "content": "string",
  "fields": {},
  "tags": [
    "string"
  ],
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/lessons/{lid}/reject` — Reject Lesson

- Operation ID: `reject_lesson_api_v1_lessons__lid__reject_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `lid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `LessonOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "tldr": "string",
  "content": "string",
  "fields": {},
  "tags": [
    "string"
  ],
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/lessons/{lid}/request-completion` — Request Lesson Completion

- Operation ID: `request_lesson_completion_api_v1_lessons__lid__request_completion_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

让收割角色（source_role）用来源任务上下文补全知识字段。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `lid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `CompletionRequestOut`

**Response example**

```json
{
  "status": "string",
  "role": "string",
  "task_id": "task-1",
  "run_id": "run-1",
  "wake_request_id": "wake_request-1",
  "queued": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/lessons/{lid}/restore` — Restore Lesson

- Operation ID: `restore_lesson_api_v1_lessons__lid__restore_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

只允许 ready 的归档卡恢复；非 ready 由服务层给出明确原因。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `lid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `LessonOut`

**Response example**

```json
{
  "id": "item-1",
  "title": "Example",
  "tldr": "string",
  "content": "string",
  "fields": {},
  "tags": [
    "string"
  ],
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/lessons/{lid}/similar` — Similar Lessons

- Operation ID: `similar_lessons_api_v1_lessons__lid__similar_get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Approved active cards similar to this one for the approval UI.

Uses the symmetric lesson-to-lesson scorer (the same one consolidation
uses); own repo plus ``shared`` only. Suggestions never merge or mutate:
the human still chooses new / replace / keep.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `lid` | path | yes | `string` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `LessonOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "title": "Example",
    "tldr": "string",
    "content": "string",
    "fields": {},
    "tags": [
      "string"
    ],
    "created_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/lessons/{lid}/undo-supersede` — Undo Supersede

- Operation ID: `undo_supersede_api_v1_lessons__lid__undo_supersede_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

撤销一次经验整合 supersede：旧卡恢复 active，canonical 标记回滚。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `lid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `LessonUndoSupersedeOut`

**Response example**

```json
{
  "canonical_id": "canonical-1",
  "restored_ids": [
    "string"
  ],
  "canonical_rolled_back": true,
  "repos": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/me` — Get Me

- Operation ID: `get_me_api_v1_me_get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

anvil self show — 返回自身身份 + 并发额度 + Token 用量（SE §3.3）。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `MeOut`

**Response example**

```json
{
  "role_slug": "string",
  "profile": {},
  "concurrency_quota": {},
  "token_usage": {
    "input_tokens": 1,
    "output_tokens": 1,
    "total_tokens": 1,
    "today_total_tokens": 1,
    "cache_read_tokens": 1,
    "cache_creation_tokens": 1
  },
  "session": {
    "context_tokens": 1,
    "queue_len": 1,
    "current_run_id": "current_run-1",
    "current_task_id": "current_task-1",
    "model_id": "model-1",
    "served_model_id": "served_model-1"
  }
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/me/instruction` — Write Instruction

- Operation ID: `write_instruction_api_v1_me_instruction_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

`anvil self edit-instruction`：锁定策略时仅允许人工直写。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `InstructionIn`

**Request example**

```json
{
  "content": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `InstructionOut`

**Response example**

```json
{
  "role": "string",
  "content": "string",
  "written": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/me/knowledge/index` — Knowledge Index

- Operation ID: `knowledge_index_api_v1_me_knowledge_index_get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_id` | query | no | `string \| null` | - |
| `role` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `KnowledgeIndexOut`

**Response example**

```json
{
  "role_slug": "string",
  "task_id": "task-1",
  "count": 1,
  "by_kind": {},
  "items": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/me/knowledge/reindex` — Reindex Knowledge

- Operation ID: `reindex_knowledge_api_v1_me_knowledge_reindex_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `role` | query | no | `string \| null` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `KnowledgeReindexOut`

**Response example**

```json
{
  "role_slug": "string",
  "scanned": 1,
  "indexed": 1,
  "pruned": 1,
  "errors": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/me/knowledge/search` — Search Knowledge

- Operation ID: `search_knowledge_api_v1_me_knowledge_search_get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `q` | query | no | `string` | - |
| `task_id` | query | no | `string \| null` | - |
| `scope` | query | no | `string` | - |
| `kind` | query | no | `string \| null` | - |
| `tags` | query | no | `string \| null` | - |
| `repo` | query | no | `string \| null` | - |
| `repos` | query | no | `string \| null` | - |
| `module` | query | no | `string \| null` | - |
| `include_snapshots` | query | no | `boolean` | - |
| `include_unclassified` | query | no | `boolean` | - |
| `limit` | query | no | `integer` | - |
| `role` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `KnowledgeSearchOut`

**Response example**

```json
{
  "role_slug": "string",
  "task_id": "task-1",
  "query": "string",
  "count": 1,
  "results": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/me/knowledge/{note_id}` — Get Knowledge

- Operation ID: `get_knowledge_api_v1_me_knowledge__note_id__get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `note_id` | path | yes | `string` | - |
| `task_id` | query | no | `string \| null` | - |
| `role` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `NoteOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "task_id": "task-1",
  "cycle_key": "string",
  "kind": "string",
  "title": "Example"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/me/knowledge/{note_id}` — Delete Knowledge

- Operation ID: `delete_knowledge_api_v1_me_knowledge__note_id__delete`
- Tags: `memory`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `note_id` | path | yes | `string` | - |
| `role` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/me/knowledge/{note_id}/fill` — Fill Role Knowledge

- Operation ID: `fill_role_knowledge_api_v1_me_knowledge__note_id__fill_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

角色补全/精炼自己的角色知识；human 也可代为调用。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `note_id` | path | yes | `string` | - |
| `role` | query | no | `string \| null` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `NoteOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "task_id": "task-1",
  "cycle_key": "string",
  "kind": "string",
  "title": "Example"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/me/knowledge/{note_id}/request-completion` — Request Role Knowledge Completion

- Operation ID: `request_role_knowledge_completion_api_v1_me_knowledge__note_id__request_completion_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

让角色用自身上下文补全/精炼已有角色知识。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `note_id` | path | yes | `string` | - |
| `role` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `CompletionRequestOut`

**Response example**

```json
{
  "status": "string",
  "role": "string",
  "task_id": "task-1",
  "run_id": "run-1",
  "wake_request_id": "wake_request-1",
  "queued": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/me/memory` — Append Memory

- Operation ID: `append_memory_api_v1_me_memory_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `MemoryAppendIn`

**Request example**

```json
{
  "content": "string",
  "practice_task_id": "practice_task-1",
  "practice_run_id": "practice_run-1",
  "outcome": "string",
  "source_knowledge": [
    "string"
  ],
  "force": true
}
```

#### Response

Success status: `200`, content type `application/json`, schema `MemoryAppendOut`

**Response example**

```json
{
  "role_slug": "string",
  "status": "string",
  "accepted": true,
  "candidate_id": "candidate-1",
  "note_id": "note-1",
  "message": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/me/memory/compact` — Compact Memory

- Operation ID: `compact_memory_api_v1_me_memory_compact_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

把 legacy MEMORY.md 拆成 PRINCIPLES.md + 经验卡；默认 dry-run 预览。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `MemoryCompactOut`

**Response example**

```json
{
  "role": "string",
  "dry_run": true,
  "principles": "string",
  "cards": [
    "string"
  ],
  "written": [
    "string"
  ],
  "kept": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/me/memory/principles` — Get Principles

- Operation ID: `get_principles_api_v1_me_memory_principles_get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `PrinciplesOut`

**Response example**

```json
{
  "role": "string",
  "content": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/me/memory/principles` — Put Principles

- Operation ID: `put_principles_api_v1_me_memory_principles_put`
- Tags: `memory`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `object`

**Response example**

```json
{}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/me/memory/search` — Search Memory

- Operation ID: `search_memory_api_v1_me_memory_search_get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `q` | query | yes | `string` | - |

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
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/me/notes` — Write Note

- Operation ID: `write_note_api_v1_me_notes_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `NoteWriteIn`

**Request example**

```json
{
  "path": "example.txt",
  "content": "string",
  "kind": "string",
  "scope": "string",
  "task_id": "task-1",
  "cycle_id": "cycle-1"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `NoteOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "task_id": "task-1",
  "cycle_key": "string",
  "kind": "string",
  "title": "Example"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/me/session/reset` — Reset My Session

- Operation ID: `reset_my_session_api_v1_me_session_reset_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

角色自主决定：丢弃当前会话上下文，用新会话重投当前 run。

这是 agent-controlled 的上下文管理入口：角色在唤醒时看到上下文占用/任务切换提示后，
自行判断是否调用。硬护栏由 daemon 提供（当前 run 匹配、无排队消息、进程存活）。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `SessionResetOut`

**Response example**

```json
{
  "role": "string",
  "task_id": "task-1",
  "run_id": "run-1",
  "reset": true,
  "cic": true,
  "rewoken": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/proposals` — List Proposals

- Operation ID: `list_proposals_api_v1_proposals_get`
- Tags: `memory`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `status` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ProposalOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "role_slug": "string",
    "field": "string",
    "current": "string",
    "proposed": "string",
    "rationale": "string",
    "status": "string",
    "created_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/proposals` — Create Proposal

- Operation ID: `create_proposal_api_v1_proposals_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `anvil__schemas__ProposalIn`

**Request example**

```json
{
  "field": "string",
  "proposed": "string",
  "rationale": "string",
  "risk": "string"
}
```

#### Response

Success status: `201`, content type `application/json`, schema `ProposalOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "field": "string",
  "current": "string",
  "proposed": "string",
  "rationale": "string",
  "status": "string",
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/proposals/{pid}/approve` — Approve Proposal

- Operation ID: `approve_proposal_api_v1_proposals__pid__approve_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

审批通过：把提案字段落到角色配置（§9.2 审批档）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `pid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ProposalOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "field": "string",
  "current": "string",
  "proposed": "string",
  "rationale": "string",
  "status": "string",
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/proposals/{pid}/reject` — Reject Proposal

- Operation ID: `reject_proposal_api_v1_proposals__pid__reject_post`
- Tags: `memory`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `pid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ProposalOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "field": "string",
  "current": "string",
  "proposed": "string",
  "rationale": "string",
  "status": "string",
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
