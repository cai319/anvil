<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Board（规划草案板） (`board`)

[← API reference index](../api-reference.md)

Cindy 规划草案的列表、校验、审批、驳回与落板；审批生成 Workflow。

- Operations: 10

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

### workflow

Workflow 行状态；草案审批状态保存在 board_drafts。

- Vocabulary: `WORKFLOW_STATUSES`
- States: `running`, `done`, `terminated`

| From | To | Trigger |
|---|---|---|
| `running` | `done` | all slices approved/skipped and no pending waits |
| `running` | `terminated` | human terminate / cancel |

## Operations

### `POST /api/v1/board/decompose` — Decompose

- Operation ID: `decompose_api_v1_board_decompose_post`
- Tags: `board`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `BoardDecomposeIn`

**Request example**

```json
{
  "goal": "string",
  "workspace_id": "workspace-1",
  "created_by": "string",
  "template": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `BoardDraftOut`

**Response example**

```json
{
  "draft_revision": "string",
  "id": "item-1",
  "workspace_id": "workspace-1",
  "goal": "string",
  "tree": {},
  "tree_json": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/board/drafts` — List Drafts

- Operation ID: `list_drafts_api_v1_board_drafts_get`
- Tags: `board`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `workspace_id` | query | no | `string \| null` | - |
| `source_task` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `BoardDraftOut[]`

**Response example**

```json
[
  {
    "draft_revision": "string",
    "id": "item-1",
    "workspace_id": "workspace-1",
    "goal": "string",
    "tree": {},
    "tree_json": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/board/drafts` — Create Draft

- Operation ID: `create_draft_api_v1_board_drafts_post`
- Tags: `board`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `BoardDraftCreateIn`

**Request example**

```json
{
  "goal": "string",
  "tree": {},
  "source_task": "string",
  "workspace_id": "workspace-1",
  "kind": "string"
}
```

#### Response

Success status: `201`, content type `application/json`, schema `BoardDraftOut`

**Response example**

```json
{
  "draft_revision": "string",
  "id": "item-1",
  "workspace_id": "workspace-1",
  "goal": "string",
  "tree": {},
  "tree_json": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/board/drafts/approve` — Approve Drafts

- Operation ID: `approve_drafts_api_v1_board_drafts_approve_post`
- Tags: `board`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `BoardApproveIn`

**Request example**

```json
{
  "expected_draft_revision": "string",
  "quality_review_plan": [
    {}
  ],
  "draft_ids": [
    "string"
  ],
  "restart_running": true,
  "restart_reason": "string",
  "restart_note": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `BoardApproveOut`

**Response example**

```json
{
  "landed": [
    "string"
  ],
  "replans": [
    "string"
  ],
  "warnings": [
    "string"
  ],
  "participants_added": [
    "string"
  ],
  "role_suggestions": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/board/drafts/reject` — Reject Draft

- Operation ID: `reject_draft_api_v1_board_drafts_reject_post`
- Tags: `board`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `BoardRejectIn`

**Request example**

```json
{
  "draft_id": "draft-1",
  "feedback": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `BoardRejectOut`

**Response example**

```json
{
  "draft": "string",
  "replan": {},
  "blocked": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/board/drafts/validate` — Validate Draft

- Operation ID: `validate_draft_api_v1_board_drafts_validate_post`
- Tags: `board`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `BoardDraftValidateIn`

**Request example**

```json
{
  "tree": {},
  "source_task": "string",
  "workspace_id": "workspace-1",
  "kind": "string",
  "goal": "string"
}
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

### `GET /api/v1/board/drafts/{did}` — Get Draft

- Operation ID: `get_draft_api_v1_board_drafts__did__get`
- Tags: `board`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `did` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `BoardDraftOut`

**Response example**

```json
{
  "draft_revision": "string",
  "id": "item-1",
  "workspace_id": "workspace-1",
  "goal": "string",
  "tree": {},
  "tree_json": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PATCH /api/v1/board/drafts/{did}` — Update Draft

- Operation ID: `update_draft_api_v1_board_drafts__did__patch`
- Tags: `board`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `did` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `BoardDraftUpdateIn`

**Request example**

```json
{
  "tree": {},
  "goal": "string",
  "workspace_id": "workspace-1"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `BoardDraftOut`

**Response example**

```json
{
  "draft_revision": "string",
  "id": "item-1",
  "workspace_id": "workspace-1",
  "goal": "string",
  "tree": {},
  "tree_json": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/board/drafts/{did}/participants` — Draft Participants

- Operation ID: `draft_participants_api_v1_board_drafts__did__participants_get`
- Tags: `board`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `did` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `BoardParticipantsOut`

**Response example**

```json
{
  "roles": [
    "string"
  ],
  "participants": [
    "string"
  ],
  "add": [
    "string"
  ],
  "missing": [
    "string"
  ],
  "invalid": [
    "string"
  ],
  "uncovered": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/board/templates` — List Templates

- Operation ID: `list_templates_api_v1_board_templates_get`
- Tags: `board`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `BoardTemplateOut[]`

**Response example**

```json
[
  {
    "name": "Example",
    "steps": [
      "string"
    ]
  }
]
```

#### Errors

No documented error responses.
