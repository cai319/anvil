<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Check Jobs（检查作业） (`check-jobs`)

[← API reference index](../api-reference.md)

证据/检查类沙箱作业的创建、审批、取消与产物读取。

- Operations: 11

## State transitions

### sandbox_job

沙箱作业状态（PoC 与 check job 共用）。

- Vocabulary: `SANDBOX_JOB_STATUSES`
- States: `queued`, `waiting_approval`, `running`, `succeeded`, `failed`, `canceled`, `rejected`

| From | To | Trigger |
|---|---|---|
| `queued` | `waiting_approval` | requires human approval |
| `waiting_approval` | `running` | human approves |
| `waiting_approval` | `rejected` | human rejects |
| `queued` | `running` | worker claims |
| `running` | `succeeded` | job exits 0 |
| `running` | `failed` | job fails |
| `queued` | `canceled` | cancel requested |
| `running` | `canceled` | cancel requested |

## Operations

### `GET /api/v1/check-jobs` — List Check Jobs

- Operation ID: `list_check_jobs_api_v1_check_jobs_get`
- Tags: `check-jobs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_id` | query | no | `string \| null` | - |
| `status` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SandboxJobOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "kind": "string",
    "task_id": "task-1",
    "finding_id": "finding-1",
    "role_slug": "string",
    "created_by": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/check-jobs` — Create Check Job

- Operation ID: `create_check_job_api_v1_check_jobs_post`
- Tags: `check-jobs`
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

Success status: `201`, content type `application/json`, schema `SandboxJobOut`

**Response example**

```json
{
  "id": "item-1",
  "kind": "string",
  "task_id": "task-1",
  "finding_id": "finding-1",
  "role_slug": "string",
  "created_by": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/check-jobs/{job_id}` — Get Check Job

- Operation ID: `get_check_job_api_v1_check_jobs__job_id__get`
- Tags: `check-jobs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `job_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SandboxJobOut`

**Response example**

```json
{
  "id": "item-1",
  "kind": "string",
  "task_id": "task-1",
  "finding_id": "finding-1",
  "role_slug": "string",
  "created_by": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/check-jobs/{job_id}/approve` — Approve Check Job

- Operation ID: `approve_check_job_api_v1_check_jobs__job_id__approve_post`
- Tags: `check-jobs`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `job_id` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `SandboxJobOut`

**Response example**

```json
{
  "id": "item-1",
  "kind": "string",
  "task_id": "task-1",
  "finding_id": "finding-1",
  "role_slug": "string",
  "created_by": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/check-jobs/{job_id}/artifacts` — List Check Job Artifacts

- Operation ID: `list_check_job_artifacts_api_v1_check_jobs__job_id__artifacts_get`
- Tags: `check-jobs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `job_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SandboxArtifactOut[]`

**Response example**

```json
[
  {
    "job_id": "job-1",
    "rel_path": "example.txt",
    "size_bytes": 1,
    "sha256": "string",
    "removed_at": "string",
    "created_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/check-jobs/{job_id}/artifacts/{rel_path}` — Download Check Job Artifact

- Operation ID: `download_check_job_artifact_api_v1_check_jobs__job_id__artifacts__rel_path__get`
- Tags: `check-jobs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `job_id` | path | yes | `string` | - |
| `rel_path` | path | yes | `string` | - |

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
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/check-jobs/{job_id}/cancel` — Cancel Check Job

- Operation ID: `cancel_check_job_api_v1_check_jobs__job_id__cancel_post`
- Tags: `check-jobs`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `job_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SandboxJobOut`

**Response example**

```json
{
  "id": "item-1",
  "kind": "string",
  "task_id": "task-1",
  "finding_id": "finding-1",
  "role_slug": "string",
  "created_by": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/check-jobs/{job_id}/evidence` — Get Check Job Evidence

- Operation ID: `get_check_job_evidence_api_v1_check_jobs__job_id__evidence_get`
- Tags: `check-jobs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `job_id` | path | yes | `string` | - |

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
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/check-jobs/{job_id}/log` — Get Check Job Log

- Operation ID: `get_check_job_log_api_v1_check_jobs__job_id__log_get`
- Tags: `check-jobs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `job_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `JobLogOut`

**Response example**

```json
{
  "job_id": "job-1",
  "exists": true,
  "truncated": true,
  "content": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/check-jobs/{job_id}/reject` — Reject Check Job

- Operation ID: `reject_check_job_api_v1_check_jobs__job_id__reject_post`
- Tags: `check-jobs`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `job_id` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `SandboxJobOut`

**Response example**

```json
{
  "id": "item-1",
  "kind": "string",
  "task_id": "task-1",
  "finding_id": "finding-1",
  "role_slug": "string",
  "created_by": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/check-jobs/{job_id}/result` — Get Check Job Result

- Operation ID: `get_check_job_result_api_v1_check_jobs__job_id__result_get`
- Tags: `check-jobs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `job_id` | path | yes | `string` | - |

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
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
