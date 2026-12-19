<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Planning Feedback（规划反馈） (`planning-feedback`)

[← API reference index](../api-reference.md)

规划异常的读取、状态更新与上下文适配反馈。

- Operations: 4

## Operations

### `GET /api/v1/context-fit/metrics` — Context Fit Metrics Summary

- Operation ID: `context_fit_metrics_summary_api_v1_context_fit_metrics_get`
- Tags: `planning-feedback`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_id` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ContextFitMetricsOut`

**Response example**

```json
{
  "remediations": {},
  "success": {},
  "escalations": {},
  "cost": {},
  "recurrence": {},
  "planning_feedback": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/context-fit/replay/{run_id}` — Context Fit Replay

- Operation ID: `context_fit_replay_api_v1_context_fit_replay__run_id__get`
- Tags: `planning-feedback`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `run_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ContextFitReplayOut`

**Response example**

```json
{
  "run_id": "run-1",
  "cause": "string",
  "confidence": 1.0,
  "level": "string",
  "reason": "string",
  "mode": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/planning-feedback/{anomaly_id}/status` — Update Planning Feedback Status

- Operation ID: `update_planning_feedback_status_api_v1_planning_feedback__anomaly_id__status_post`
- Tags: `planning-feedback`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `anomaly_id` | path | yes | `integer` | - |

#### Request

Request body: **required**, content type `application/json`, schema `PlanningFeedbackStatusIn`

**Request example**

```json
{
  "status": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `PlanningFeedbackOut`

**Response example**

```json
{
  "id": 1,
  "task_id": "task-1",
  "workflow_id": "workflow-1",
  "step_id": "step-1",
  "slice_id": "slice-1",
  "role_slug": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{task_id}/planning-feedback` — List Task Planning Feedback

- Operation ID: `list_task_planning_feedback_api_v1_tasks__task_id__planning_feedback_get`
- Tags: `planning-feedback`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_id` | path | yes | `string` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `PlanningFeedbackListOut`

**Response example**

```json
{
  "count": 1,
  "items": [
    {
      "id": 1,
      "task_id": "task-1",
      "workflow_id": "workflow-1",
      "step_id": "step-1",
      "slice_id": "slice-1",
      "role_slug": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
