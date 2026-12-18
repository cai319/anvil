<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Jobs（后台作业） (`jobs`)

[← API reference index](../api-reference.md)

统一后台长作业的提交、查询与重试；支持 idempotency_key 幂等提交。

- Operations: 4

## State transitions

### background_job

统一后台作业状态；终态不可逆。

- Vocabulary: `BACKGROUND_JOB_STATUSES`
- States: `queued`, `running`, `succeeded`, `failed`, `timed_out`, `canceled`

| From | To | Trigger |
|---|---|---|
| `queued` | `running` | worker claims |
| `running` | `succeeded` | handler returns |
| `running` | `failed` | handler raises |
| `running` | `timed_out` | timeout exceeded |
| `queued` | `canceled` | cancel requested |
| `running` | `canceled` | cancel requested |

## Operations

### `GET /api/v1/jobs` — List Jobs

- Operation ID: `list_jobs_api_v1_jobs_get`
- Tags: `jobs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `kind` | query | no | `string \| null` | - |
| `status` | query | no | `string \| null` | - |
| `task_id` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `BackgroundJobOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "job_id": "job-1",
    "kind": "string",
    "status": "string",
    "idempotency_key": "string",
    "payload": {}
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/jobs` — Submit Job Route

- Operation ID: `submit_job_route_api_v1_jobs_post`
- Tags: `jobs`
- **Idempotency**: **Idempotent (idempotency key)** — 支持 `idempotency_key`（body 字段或 `Idempotency-Key` / `X-Idempotency-Key` 头）；相同 key 重复提交返回同一后台作业。

Submit one of the public long-operation kinds and return a job handle.

``task.delete_cleanup`` is internal-only (captured from a task delete) and
cannot be submitted directly with arbitrary paths.

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`

**Request example**

```json
{
  "kind": "role.generate",
  "payload": {
    "slug": "cindy",
    "brief": "生成任务助理画像"
  },
  "idempotency_key": "role-generate-cindy"
}
```

#### Response

Success status: `202`, content type `application/json`, schema `BackgroundJobOut`

**Response example**

```json
{
  "id": "item-1",
  "job_id": "job-1",
  "kind": "string",
  "status": "string",
  "idempotency_key": "string",
  "payload": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/jobs/{job_id}` — Get Job

- Operation ID: `get_job_api_v1_jobs__job_id__get`
- Tags: `jobs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `job_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `BackgroundJobOut`

**Response example**

```json
{
  "id": "item-1",
  "job_id": "job-1",
  "kind": "string",
  "status": "string",
  "idempotency_key": "string",
  "payload": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/jobs/{job_id}/retry` — Retry Job

- Operation ID: `retry_job_api_v1_jobs__job_id__retry_post`
- Tags: `jobs`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `job_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `BackgroundJobOut`

**Response example**

```json
{
  "id": "item-1",
  "job_id": "job-1",
  "kind": "string",
  "status": "string",
  "idempotency_key": "string",
  "payload": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
