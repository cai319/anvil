<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Findings（问题板） (`findings`)

[← API reference index](../api-reference.md)

问题发现项的创建、确认、驳回、撤回与批量确认。

- Operations: 24

## State transitions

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

## Operations

### `GET /api/v1/tasks/{tid}/findings` — List Findings

- Operation ID: `list_findings_api_v1_tasks__tid__findings_get`
- Tags: `findings`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `status` | query | no | `string \| null` | - |
| `severity` | query | no | `string \| null` | - |
| `risk_type` | query | no | `string \| null` | - |
| `q` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FindingSummaryOut`

**Response example**

```json
{
  "task_id": "task-1",
  "task_status": "string",
  "board": {
    "task_id": "task-1",
    "status": "in_progress",
    "summary": "string",
    "created_at": "string",
    "completed_by": "string",
    "completed_at": "string",
    "updated_at": "string"
  },
  "reviewers": [
    "string"
  ],
  "board_reviewer_roles": [
    "string"
  ],
  "counts": {
    "key": 1
  }
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings` — Create Finding

- Operation ID: `create_finding_api_v1_tasks__tid__findings_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `FindingIn`

**Request example**

```json
{
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string"
}
```

#### Response

Success status: `201`, content type `application/json`, schema `FindingOut`

**Response example**

```json
{
  "id": "item-1",
  "finding_id": "finding-1",
  "task_id": "task-1",
  "author_role": "string",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string",
  "line_numbers": "string",
  "preconditions": "string",
  "reasoning_chain": "string",
  "risk_description": "string",
  "attack_path": "string",
  "trigger_point": "string",
  "poc_status": "string",
  "poc": "string",
  "fix_priority": "string",
  "fix_suggestion": "string",
  "status": "draft",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/batch/confirm` — Confirm Finding Batch

- Operation ID: `confirm_finding_batch_api_v1_tasks__tid__findings_batch_confirm_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

H6 confirm: one audited batch of non-gating findings; gating stays manual.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `FindingBatchIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `FindingBatchOut`

**Response example**

```json
{
  "task_id": "task-1",
  "mode": "string",
  "scope": "string",
  "batch_id": "batch-1",
  "preview_id": "preview-1",
  "count": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/batch/preview` — Preview Finding Batch

- Operation ID: `preview_finding_batch_api_v1_tasks__tid__findings_batch_preview_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

H6 preview: counts, gating-skipped and a sample before any confirmation.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `FindingBatchIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `FindingBatchOut`

**Response example**

```json
{
  "task_id": "task-1",
  "mode": "string",
  "scope": "string",
  "batch_id": "batch-1",
  "preview_id": "preview-1",
  "count": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/complete` — Complete Finding Board

- Operation ID: `complete_finding_board_api_v1_tasks__tid__findings_complete_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `FindingCompleteIn`

**Request example**

```json
{
  "summary": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FindingBoardOut`

**Response example**

```json
{
  "task_id": "task-1",
  "status": "in_progress",
  "summary": "string",
  "created_at": "string",
  "completed_by": "string",
  "completed_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/external-submit` — External Submit Findings

- Operation ID: `external_submit_findings_api_v1_tasks__tid__findings_external_submit_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

人工把问题板中可提交的 findings 批量提交到外部问题跟踪服务器。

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

Success status: `200`, content type `application/json`, schema `FindingExternalResultOut`

**Response example**

```json
{
  "submitted": [
    {}
  ],
  "failed": [
    {}
  ],
  "skipped": [
    {}
  ],
  "count": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/reopen` — Reopen Finding Board

- Operation ID: `reopen_finding_board_api_v1_tasks__tid__findings_reopen_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `FindingDecisionIn`

**Request example**

```json
{
  "note": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FindingBoardOut`

**Response example**

```json
{
  "task_id": "task-1",
  "status": "in_progress",
  "summary": "string",
  "created_at": "string",
  "completed_by": "string",
  "completed_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{tid}/findings/schema` — Finding Schema

- Operation ID: `finding_schema_api_v1_tasks__tid__findings_schema_get`
- Tags: `findings`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FindingSchemaOut`

**Response example**

```json
{
  "fields": [
    {
      "key": "string",
      "label": "string",
      "required": true,
      "max": 1,
      "enum": {
        "key": "string"
      },
      "enum_labels": {
        "key": "string"
      }
    }
  ],
  "risk_types": {
    "key": "string"
  },
  "severities": {
    "key": "string"
  },
  "fix_priorities": {
    "key": "string"
  },
  "poc_statuses": {
    "key": "string"
  },
  "statuses": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{tid}/findings/summary` — Finding Summary

- Operation ID: `finding_summary_api_v1_tasks__tid__findings_summary_get`
- Tags: `findings`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FindingSummaryOut`

**Response example**

```json
{
  "task_id": "task-1",
  "task_status": "string",
  "board": {
    "task_id": "task-1",
    "status": "in_progress",
    "summary": "string",
    "created_at": "string",
    "completed_by": "string",
    "completed_at": "string",
    "updated_at": "string"
  },
  "reviewers": [
    "string"
  ],
  "board_reviewer_roles": [
    "string"
  ],
  "counts": {
    "key": 1
  }
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{tid}/findings/{fid}` — Get Finding

- Operation ID: `get_finding_api_v1_tasks__tid__findings__fid__get`
- Tags: `findings`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FindingOut`

**Response example**

```json
{
  "id": "item-1",
  "finding_id": "finding-1",
  "task_id": "task-1",
  "author_role": "string",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string",
  "line_numbers": "string",
  "preconditions": "string",
  "reasoning_chain": "string",
  "risk_description": "string",
  "attack_path": "string",
  "trigger_point": "string",
  "poc_status": "string",
  "poc": "string",
  "fix_priority": "string",
  "fix_suggestion": "string",
  "status": "draft",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PATCH /api/v1/tasks/{tid}/findings/{fid}` — Update Finding

- Operation ID: `update_finding_api_v1_tasks__tid__findings__fid__patch`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `FindingPatch`

**Request example**

```json
{
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FindingOut`

**Response example**

```json
{
  "id": "item-1",
  "finding_id": "finding-1",
  "task_id": "task-1",
  "author_role": "string",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string",
  "line_numbers": "string",
  "preconditions": "string",
  "reasoning_chain": "string",
  "risk_description": "string",
  "attack_path": "string",
  "trigger_point": "string",
  "poc_status": "string",
  "poc": "string",
  "fix_priority": "string",
  "fix_suggestion": "string",
  "status": "draft",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/tasks/{tid}/findings/{fid}` — Delete Finding

- Operation ID: `delete_finding_api_v1_tasks__tid__findings__fid__delete`
- Tags: `findings`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{tid}/findings/{fid}/artifacts` — Get Finding Artifacts

- Operation ID: `get_finding_artifacts_api_v1_tasks__tid__findings__fid__artifacts_get`
- Tags: `findings`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

该 finding 的关联产物：显式交付件 + 名下 POC 作业 artifacts。

只按 ``finding_id`` 精确归集，不按 step/file_path 反查，确保单一 finding
隔离；finding 不属于该任务时返回 404。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FindingArtifactsOut`

**Response example**

```json
{
  "task_id": "task-1",
  "finding_id": "finding-1",
  "count": 1,
  "deliverable_count": 1,
  "poc_artifact_count": 1,
  "deliverables": [
    {
      "id": "item-1",
      "deliverable_id": "deliverable-1",
      "kind": "string",
      "ref": "string",
      "title": "Example",
      "description": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/{fid}/confirm` — Confirm Finding

- Operation ID: `confirm_finding_api_v1_tasks__tid__findings__fid__confirm_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `FindingDecisionIn`

**Request example**

```json
{
  "note": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FindingOut`

**Response example**

```json
{
  "id": "item-1",
  "finding_id": "finding-1",
  "task_id": "task-1",
  "author_role": "string",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string",
  "line_numbers": "string",
  "preconditions": "string",
  "reasoning_chain": "string",
  "risk_description": "string",
  "attack_path": "string",
  "trigger_point": "string",
  "poc_status": "string",
  "poc": "string",
  "fix_priority": "string",
  "fix_suggestion": "string",
  "status": "draft",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/{fid}/contest` — Contest Finding

- Operation ID: `contest_finding_api_v1_tasks__tid__findings__fid__contest_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

reviewer 对他人的 submitted finding 提出异议（H2，角色间纠错）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `FindingDecisionIn`

**Request example**

```json
{
  "note": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FindingOut`

**Response example**

```json
{
  "id": "item-1",
  "finding_id": "finding-1",
  "task_id": "task-1",
  "author_role": "string",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string",
  "line_numbers": "string",
  "preconditions": "string",
  "reasoning_chain": "string",
  "risk_description": "string",
  "attack_path": "string",
  "trigger_point": "string",
  "poc_status": "string",
  "poc": "string",
  "fix_priority": "string",
  "fix_suggestion": "string",
  "status": "draft",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/{fid}/external-submit` — External Submit Finding

- Operation ID: `external_submit_finding_api_v1_tasks__tid__findings__fid__external_submit_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

人工把单条 finding 提交到外部问题跟踪服务器。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FindingOut`

**Response example**

```json
{
  "id": "item-1",
  "finding_id": "finding-1",
  "task_id": "task-1",
  "author_role": "string",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string",
  "line_numbers": "string",
  "preconditions": "string",
  "reasoning_chain": "string",
  "risk_description": "string",
  "attack_path": "string",
  "trigger_point": "string",
  "poc_status": "string",
  "poc": "string",
  "fix_priority": "string",
  "fix_suggestion": "string",
  "status": "draft",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/{fid}/false-positive` — False Positive Finding

- Operation ID: `false_positive_finding_api_v1_tasks__tid__findings__fid__false_positive_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `FindingDecisionIn`

**Request example**

```json
{
  "note": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FindingOut`

**Response example**

```json
{
  "id": "item-1",
  "finding_id": "finding-1",
  "task_id": "task-1",
  "author_role": "string",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string",
  "line_numbers": "string",
  "preconditions": "string",
  "reasoning_chain": "string",
  "risk_description": "string",
  "attack_path": "string",
  "trigger_point": "string",
  "poc_status": "string",
  "poc": "string",
  "fix_priority": "string",
  "fix_suggestion": "string",
  "status": "draft",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/{fid}/reopen` — Reopen Finding

- Operation ID: `reopen_finding_api_v1_tasks__tid__findings__fid__reopen_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `FindingDecisionIn`

**Request example**

```json
{
  "note": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FindingOut`

**Response example**

```json
{
  "id": "item-1",
  "finding_id": "finding-1",
  "task_id": "task-1",
  "author_role": "string",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string",
  "line_numbers": "string",
  "preconditions": "string",
  "reasoning_chain": "string",
  "risk_description": "string",
  "attack_path": "string",
  "trigger_point": "string",
  "poc_status": "string",
  "poc": "string",
  "fix_priority": "string",
  "fix_suggestion": "string",
  "status": "draft",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/{fid}/request-changes` — Request Finding Changes

- Operation ID: `request_finding_changes_api_v1_tasks__tid__findings__fid__request_changes_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `FindingDecisionIn`

**Request example**

```json
{
  "note": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FindingOut`

**Response example**

```json
{
  "id": "item-1",
  "finding_id": "finding-1",
  "task_id": "task-1",
  "author_role": "string",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string",
  "line_numbers": "string",
  "preconditions": "string",
  "reasoning_chain": "string",
  "risk_description": "string",
  "attack_path": "string",
  "trigger_point": "string",
  "poc_status": "string",
  "poc": "string",
  "fix_priority": "string",
  "fix_suggestion": "string",
  "status": "draft",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/{fid}/resubmit` — Resubmit Finding

- Operation ID: `resubmit_finding_api_v1_tasks__tid__findings__fid__resubmit_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

作者在 changes_requested 后重新提交（H2）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FindingOut`

**Response example**

```json
{
  "id": "item-1",
  "finding_id": "finding-1",
  "task_id": "task-1",
  "author_role": "string",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string",
  "line_numbers": "string",
  "preconditions": "string",
  "reasoning_chain": "string",
  "risk_description": "string",
  "attack_path": "string",
  "trigger_point": "string",
  "poc_status": "string",
  "poc": "string",
  "fix_priority": "string",
  "fix_suggestion": "string",
  "status": "draft",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/{fid}/submit` — Submit Finding

- Operation ID: `submit_finding_api_v1_tasks__tid__findings__fid__submit_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FindingOut`

**Response example**

```json
{
  "id": "item-1",
  "finding_id": "finding-1",
  "task_id": "task-1",
  "author_role": "string",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string",
  "line_numbers": "string",
  "preconditions": "string",
  "reasoning_chain": "string",
  "risk_description": "string",
  "attack_path": "string",
  "trigger_point": "string",
  "poc_status": "string",
  "poc": "string",
  "fix_priority": "string",
  "fix_suggestion": "string",
  "status": "draft",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/findings/{fid}/withdraw` — Withdraw Finding

- Operation ID: `withdraw_finding_api_v1_tasks__tid__findings__fid__withdraw_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

作者撤回自己 submitted 且未被人处置的 finding（H2，终态）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `fid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `FindingDecisionIn`

**Request example**

```json
{
  "note": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FindingOut`

**Response example**

```json
{
  "id": "item-1",
  "finding_id": "finding-1",
  "task_id": "task-1",
  "author_role": "string",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "title": "Example",
  "risk_type": "string",
  "severity": "string",
  "module": "string",
  "function_name": "string",
  "file_path": "string",
  "line_numbers": "string",
  "preconditions": "string",
  "reasoning_chain": "string",
  "risk_description": "string",
  "attack_path": "string",
  "trigger_point": "string",
  "poc_status": "string",
  "poc": "string",
  "fix_priority": "string",
  "fix_suggestion": "string",
  "status": "draft",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/reviewers` — Set Reviewers

- Operation ID: `set_reviewers_api_v1_tasks__tid__reviewers_post`
- Tags: `findings`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `ReviewersIn`

**Request example**

```json
{
  "roles": [
    "string"
  ]
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FindingSummaryOut`

**Response example**

```json
{
  "task_id": "task-1",
  "task_status": "string",
  "board": {
    "task_id": "task-1",
    "status": "in_progress",
    "summary": "string",
    "created_at": "string",
    "completed_by": "string",
    "completed_at": "string",
    "updated_at": "string"
  },
  "reviewers": [
    "string"
  ],
  "board_reviewer_roles": [
    "string"
  ],
  "counts": {
    "key": 1
  }
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/tasks/{tid}/reviewers/{role}` — Remove Reviewer

- Operation ID: `remove_reviewer_api_v1_tasks__tid__reviewers__role__delete`
- Tags: `findings`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `role` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FindingSummaryOut`

**Response example**

```json
{
  "task_id": "task-1",
  "task_status": "string",
  "board": {
    "task_id": "task-1",
    "status": "in_progress",
    "summary": "string",
    "created_at": "string",
    "completed_by": "string",
    "completed_at": "string",
    "updated_at": "string"
  },
  "reviewers": [
    "string"
  ],
  "board_reviewer_roles": [
    "string"
  ],
  "counts": {
    "key": 1
  }
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
