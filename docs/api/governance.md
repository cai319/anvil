<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Governance（治理与指标） (`governance`)

[← API reference index](../api-reference.md)

预算、令牌、冻结、指标、运行态熔断与调度决策等治理读模型。

- Operations: 15

## Operations

### `GET /api/v1/audit` — List Audit

- Operation ID: `list_audit_api_v1_audit_get`
- Tags: `governance`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_id` | query | no | `string \| null` | - |
| `role` | query | no | `string \| null` | - |
| `action` | query | no | `string \| null` | - |
| `from` | query | no | `string \| null` | - |
| `to` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `AuditRowOut[]`

**Response example**

```json
[
  {
    "id": 1,
    "role_slug": "string",
    "task_id": "task-1",
    "action": "string",
    "payload": {},
    "created_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/budget` — Get Budget

- Operation ID: `get_budget_api_v1_budget_get`
- Tags: `governance`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

今日 Token 用量 + 四层闸门上限（前端只读，与 get_freeze/list_audit 一致无 token）。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `BudgetOut`

**Response example**

```json
{
  "role": "string",
  "input_tokens": 1,
  "output_tokens": 1,
  "total_tokens": 1,
  "today_total_tokens": 1,
  "max_parallel_system": 1
}
```

#### Errors

No documented error responses.

### `PUT /api/v1/budget` — Update Budget

- Operation ID: `update_budget_api_v1_budget_put`
- Tags: `governance`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

设置系统级/运行时级并发上限与每日 Token 预算（design §5.6 / §6.5）。

只更新请求里出现的字段；`daily_token_budget: ""` 表示清除预算（不限）。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `BudgetOut`

**Response example**

```json
{
  "role": "string",
  "input_tokens": 1,
  "output_tokens": 1,
  "total_tokens": 1,
  "today_total_tokens": 1,
  "max_parallel_system": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/control/dispatch-decision` — Get Dispatch Decision

- Operation ID: `get_dispatch_decision_api_v1_control_dispatch_decision_get`
- Tags: `governance`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#303: current dispatch decision + circuit state for a (task, role).

Read-only: it evaluates the same seam the scheduler and manual claim use
and never changes dispatch state. ``now`` may be supplied to inspect a
decision at a specific instant.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_id` | query | yes | `string` | - |
| `role` | query | yes | `string` | - |
| `now` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DispatchDecisionOut`

**Response example**

```json
{
  "outcome": "string",
  "reason": "string",
  "scope": "string",
  "task_id": "task-1",
  "role": "string",
  "runtime_id": "runtime-1",
  "observed_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/control/freeze` — Get Freeze

- Operation ID: `get_freeze_api_v1_control_freeze_get`
- Tags: `governance`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FreezeOut`

**Response example**

```json
{
  "frozen": true
}
```

#### Errors

No documented error responses.

### `POST /api/v1/control/freeze` — Set Freeze

- Operation ID: `set_freeze_api_v1_control_freeze_post`
- Tags: `governance`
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

Success status: `200`, content type `application/json`, schema `FreezeOut`

**Response example**

```json
{
  "frozen": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/control/freeze-all` — Freeze All

- Operation ID: `freeze_all_api_v1_control_freeze_all_post`
- Tags: `governance`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FreezeOut`

**Response example**

```json
{
  "frozen": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/control/resume-all` — Resume All

- Operation ID: `resume_all_api_v1_control_resume_all_post`
- Tags: `governance`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FreezeOut`

**Response example**

```json
{
  "frozen": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/control/runtime-circuits` — List Runtime Circuits

- Operation ID: `list_runtime_circuits_api_v1_control_runtime_circuits_get`
- Tags: `governance`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#308: runtime-scoped provider circuits (scope key, window, escalation).

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `now` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeCircuitsOut`

**Response example**

```json
{
  "circuits": [
    {
      "scope": "string",
      "scope_key": "string",
      "state": "string",
      "reason": "string",
      "failure_class": "string",
      "opened_at": "string"
    }
  ],
  "observed_at": "string",
  "enforced": true,
  "cooldown_seconds": 1.0
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/control/runtime-circuits/{runtime_id}/resume` — Resume Runtime Circuit

- Operation ID: `resume_runtime_circuit_api_v1_control_runtime_circuits__runtime_id__resume_post`
- Tags: `governance`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#308: manual resume clears only this runtime's quota circuit.

Persists an audited reset marker through ``dispatch_policy.clear`` and
resolves the incident's escalation card. Task/role circuits and other
runtimes are untouched.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `runtime_id` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeCircuitResumeOut`

**Response example**

```json
{
  "scope": "string",
  "scope_key": "string",
  "cleared_at": "string",
  "cleared_by": "string",
  "reason": "string",
  "runtime_id": "runtime-1"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/control/tick` — Control Tick

- Operation ID: `control_tick_api_v1_control_tick_post`
- Tags: `governance`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

编排器 tick：回收 lease 过期的认领，并处理已登记的 claim 延迟释放。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TickOut`

**Response example**

```json
{
  "released_claims": [
    "string"
  ],
  "reclaimed": [
    "string"
  ],
  "frozen": true,
  "dispatch": {},
  "starved": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/hitl/metrics` — Get Hitl Metrics

- Operation ID: `get_hitl_metrics_api_v1_hitl_metrics_get`
- Tags: `governance`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

HITL health: SLA/noise/autonomy metrics + open L3 ops (H11).

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `now` | query | no | `string \| null` | - |
| `since` | query | no | `string \| null` | - |
| `until` | query | no | `string \| null` | - |
| `task_id` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `HitlMetricsOut`

**Response example**

```json
{
  "metrics": {},
  "noise": {},
  "l3_ops": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tokens` — Token Summary

- Operation ID: `token_summary_api_v1_tokens_get`
- Tags: `governance`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Token totals plus optional additive attribution views (#360).

Default response is unchanged; ``breakdown``, ``top_runs`` and ``metrics``
are only added when explicitly requested.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `scope` | query | no | `string \| null` | - |
| `from` | query | no | `string \| null` | - |
| `to` | query | no | `string \| null` | - |
| `breakdown` | query | no | `enum (origin, status, role, stage, day) \| null` | - |
| `top_runs` | query | no | `integer \| null` | - |
| `metrics` | query | no | `boolean` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TokenSummaryOut`

**Response example**

```json
{
  "input_tokens": 1,
  "output_tokens": 1,
  "total_tokens": 1,
  "today_total_tokens": 1,
  "cache_read_tokens": 1,
  "cache_creation_tokens": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tokens/reset` — Reset Tokens

- Operation ID: `reset_tokens_api_v1_tokens_reset_post`
- Tags: `governance`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Reset the global token counter; history remains in token_usage.

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TokenResetOut`

**Response example**

```json
{
  "reset_at": "string",
  "previous_reset_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/work-items` — List Work Items

- Operation ID: `list_work_items_api_v1_work_items_get`
- Tags: `governance`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

四类 durable work item 的统一只读清单（wake/reminder/action_card/draft）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `kind` | query | no | `string \| null` | - |
| `pending` | query | no | `boolean` | - |
| `role` | query | no | `string \| null` | - |
| `task_id` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkItemsOut`

**Response example**

```json
{
  "items": [
    {
      "id": "item-1",
      "kind": "string",
      "pending": true,
      "role_slug": "string",
      "task_id": "task-1",
      "title": "Example"
    }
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
