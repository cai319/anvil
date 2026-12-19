<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Workflow（工作流） (`workflow`)

[← API reference index](../api-reference.md)

工作流定义、步骤/Slice 推进、修订审批、暂停/终止与上下文包。

- Operations: 55

## State transitions

### run

Run 执行状态；suspended 表示等待下一条消息而非失败。

- Vocabulary: `RUN_STATUSES`
- States: `created`, `projecting`, `running`, `submitted`, `reviewing`, `suspended`, `completed`, `failed`, `abandoned`

| From | To | Trigger |
|---|---|---|
| `created` | `projecting` | delivery starts |
| `projecting` | `running` | runtime process started |
| `running` | `suspended` | turn ended / waiting for input |
| `suspended` | `running` | next delivery / wake |
| `running` | `submitted` | agent submits |
| `submitted` | `reviewing` | review starts |
| `running` | `completed` | successful completion |
| `running` | `failed` | terminal failure |
| `suspended` | `failed` | watchdog timeout / failure |
| `created` | `abandoned` | ttl cleanup / stale run |
| `suspended` | `abandoned` | idle ttl cleanup |

### workflow

Workflow 行状态；草案审批状态保存在 board_drafts。

- Vocabulary: `WORKFLOW_STATUSES`
- States: `running`, `done`, `terminated`

| From | To | Trigger |
|---|---|---|
| `running` | `done` | all slices approved/skipped and no pending waits |
| `running` | `terminated` | human terminate / cancel |

### workflow_step

Step/Slice 持久化状态（canonical 为 workflow_slices.status，workflow_steps 是同事务兼容投影）；ready/Blocked(reason) 由 readiness 纯函数派生，不落库。

- Vocabulary: `WORKFLOW_STEP_STATUSES`
- States: `pending`, `running`, `submitted`, `approved`, `rejected`, `failed`, `skipped`

| From | To | Trigger |
|---|---|---|
| `pending` | `running` | scheduler dispatch |
| `running` | `submitted` | agent submit |
| `submitted` | `approved` | review approve |
| `submitted` | `rejected` | review reject (legacy read compatibility) |
| `submitted` | `failed` | verification failed |
| `running` | `failed` | technical/semantic failure |
| `pending` | `skipped` | human skip / cancelled downstream |
| `failed` | `pending` | recovery retry / rework |

### cycle

Cycle 持久化状态；Split Plan 发布事务原子创建 published Cycle 与 Slices，planned/rejected 仅历史或防御读兼容；可执行性由 readiness 派生，不落库。

- Vocabulary: `CYCLE_STATUSES`
- States: `planned`, `published`, `rejected`

| From | To | Trigger |
|---|---|---|
| `planned` | `published` | Split Plan publish (atomic with Cycles + Slices) |
| `planned` | `rejected` | Split Plan rejected or superseded before publish |

### cycle_split_plan

Cycle Split Plan 生命周期（planned -> validated -> published/rejected）；发布为单事务且按 plan hash 幂等。

- Vocabulary: `SPLIT_PLAN_STATUSES`
- States: `planned`, `validated`, `published`, `rejected`

| From | To | Trigger |
|---|---|---|
| `planned` | `validated` | exact Loop Body coverage and constraints validated |
| `validated` | `published` | publish transaction commits Cycles + Materials + Slices |
| `planned` | `rejected` | validation rejected or superseded before publish |
| `validated` | `rejected` | publish conflict or superseded by revised plan |
| `published` | `rejected` | superseded by revised plan for the same Loop |

## Operations

### `GET /api/v1/cycle-split-plans/{plan_id}` — Get Cycle Split Plan

- Operation ID: `get_cycle_split_plan_api_v1_cycle_split_plans__plan_id__get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `plan_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `CycleSplitPlanOut`

**Response example**

```json
{
  "plan_id": "plan-1",
  "workflow_id": "workflow-1",
  "loop_item_id": "loop_item-1",
  "producer_slice_id": "producer_slice-1",
  "plan_hash": "string",
  "state": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/cycle-split-plans/{plan_id}/instantiate` — Instantiate Cycle Slices

- Operation ID: `instantiate_cycle_slices_api_v1_cycle_split_plans__plan_id__instantiate_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `plan_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `InstantiateCycleSlicesOut`

**Response example**

```json
{
  "created": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/cycle-split-plans/{plan_id}/publish` — Publish Cycle Split Plan

- Operation ID: `publish_cycle_split_plan_api_v1_cycle_split_plans__plan_id__publish_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `plan_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `CycleSplitPlanOut`

**Response example**

```json
{
  "plan_id": "plan-1",
  "workflow_id": "workflow-1",
  "loop_item_id": "loop_item-1",
  "producer_slice_id": "producer_slice-1",
  "plan_hash": "string",
  "state": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/cycles/{cid}/working-sets` — List Cycle Working Sets

- Operation ID: `list_cycle_working_sets_api_v1_cycles__cid__working_sets_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `cid` | path | yes | `string` | - |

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

### `POST /api/v1/slices/{sid}/entry-material-deliveries` — Record Entry Material Delivery

- Operation ID: `record_entry_material_delivery_api_v1_slices__sid__entry_material_deliveries_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `sid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `EntryMaterialDeliveryIn`

**Request example**

```json
{
  "material_id": "material-1",
  "attempt_id": "attempt-1",
  "run_id": "run-1",
  "mode": "string",
  "delivery_mode": "string",
  "content": "string"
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

### `POST /api/v1/slices/{sid}/entry-material-reads` — Record Entry Material Read

- Operation ID: `record_entry_material_read_api_v1_slices__sid__entry_material_reads_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `sid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `EntryMaterialReadIn`

**Request example**

```json
{
  "material_id": "material-1",
  "attempt_id": "attempt-1",
  "run_id": "run-1",
  "mode": "string",
  "version": "string",
  "digest": "string"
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

### `GET /api/v1/slices/{sid}/entry-materials` — Get Entry Materials

- Operation ID: `get_entry_materials_api_v1_slices__sid__entry_materials_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `sid` | path | yes | `string` | - |
| `attempt_id` | query | no | `string \| null` | - |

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

### `POST /api/v1/slices/{sid}/working-set` — Submit Working Set

- Operation ID: `submit_working_set_api_v1_slices__sid__working_set_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `sid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `WorkingSetSubmitIn`

**Request example**

```json
{
  "content": "string",
  "attempt_id": "attempt-1",
  "run_id": "run-1",
  "submitter": "string"
}
```

#### Response

Success status: `201`, content type `application/json`, schema `object`

**Response example**

```json
{}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/slices/{sid}/working-set-binding` — Bind Working Set

- Operation ID: `bind_working_set_api_v1_slices__sid__working_set_binding_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `sid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `WorkingSetBindingIn`

**Request example**

```json
{
  "working_set_id": "working_set-1",
  "version": 1
}
```

#### Response

Success status: `201`, content type `application/json`, schema `object`

**Response example**

```json
{}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{tid}/dossier` — Get Task Dossier

- Operation ID: `get_task_dossier_api_v1_tasks__tid__dossier_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `workflow_id` | query | no | `string \| null` | - |
| `format` | query | no | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DossierOut`

**Response example**

```json
{
  "workflow": {},
  "metrics": {},
  "steps": [
    {}
  ],
  "packets": [
    {}
  ],
  "digest": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{tid}/leases` — List Leases

- Operation ID: `list_leases_api_v1_tasks__tid__leases_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskLeasesOut`

**Response example**

```json
{
  "paths": [
    {
      "id": "item-1",
      "resource_type": "step",
      "resource_key": "string",
      "holder_type": "string",
      "holder": "string",
      "run_id": "run-1",
      "status": "active",
      "acquired_at": "string"
    }
  ],
  "steps": [
    {
      "workflow_id": "workflow-1",
      "step_id": "step-1",
      "status": "string",
      "lease_id": "lease-1",
      "fence_token": 1,
      "holder": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{tid}/replay/log` — Download Replay Log

- Operation ID: `download_replay_log_api_v1_tasks__tid__replay_log_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `text/plain`, schema `string`

**Response example**

```json
"text response"
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/reservations` — Reserve Paths

- Operation ID: `reserve_paths_api_v1_tasks__tid__reservations_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `WorkflowReservationsIn`

**Request example**

```json
{
  "paths": [
    "string"
  ],
  "holder": "string",
  "ttl_seconds": 1
}
```

#### Response

Success status: `200`, content type `application/json`, schema `ReservationsOut`

**Response example**

```json
{
  "paths": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/tasks/{tid}/reservations` — Release Reservations

- Operation ID: `release_reservations_api_v1_tasks__tid__reservations_delete`
- Tags: `workflow`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `WorkflowReservationsIn`

**Request example**

```json
{
  "paths": [
    "string"
  ],
  "holder": "string",
  "ttl_seconds": 1
}
```

#### Response

Success status: `200`, content type `application/json`, schema `ReleasedReservationsOut`

**Response example**

```json
{
  "released": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{tid}/workflow` — Get Task Workflow

- Operation ID: `get_task_workflow_api_v1_tasks__tid__workflow_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "id": "item-1",
  "task_id": "task-1",
  "status": "running",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{tid}/workflow-weight` — Get Workflow Weight

- Operation ID: `get_workflow_weight_api_v1_tasks__tid__workflow_weight_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WeightAuthoritiesOut`

**Response example**

```json
{
  "task_id": "task-1",
  "requested": {
    "weight": "string",
    "source": "string",
    "reason": "string"
  },
  "effective": "string",
  "running_workflow_id": "running_workflow-1",
  "running_execution_no": 1,
  "running_weight": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/workflow-weight` — Set Workflow Weight

- Operation ID: `set_workflow_weight_api_v1_tasks__tid__workflow_weight_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `WorkflowWeightIn`

**Request example**

```json
{
  "weight": "string",
  "reason": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `TaskWeightOut`

**Response example**

```json
{
  "task_id": "task-1",
  "weight": "string",
  "requires_restart": true,
  "running_workflow_id": "running_workflow-1",
  "running_execution_no": 1,
  "running_weight": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/tasks/{tid}/workflow-weight` — Clear Workflow Weight

- Operation ID: `clear_workflow_weight_api_v1_tasks__tid__workflow_weight_delete`
- Tags: `workflow`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskWeightOut`

**Response example**

```json
{
  "task_id": "task-1",
  "weight": "string",
  "requires_restart": true,
  "running_workflow_id": "running_workflow-1",
  "running_execution_no": 1,
  "running_weight": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{tid}/workflow/restart` — Restart Workflow

- Operation ID: `restart_workflow_api_v1_tasks__tid__workflow_restart_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `WorkflowRestartIn`

**Request example**

```json
{
  "reason": "string",
  "note": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "id": "item-1",
  "task_id": "task-1",
  "status": "running",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{tid}/workflow/summary` — Get Task Workflow Summary

- Operation ID: `get_task_workflow_summary_api_v1_tasks__tid__workflow_summary_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowSummaryOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "id": "item-1",
  "task_id": "task-1",
  "status": "running",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tasks/{tid}/workflows` — List Task Workflows

- Operation ID: `list_task_workflows_api_v1_tasks__tid__workflows_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowHistoryOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "task_id": "task-1",
    "status": "string",
    "created_by": "string",
    "created_at": "string",
    "updated_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}` — Get Workflow

- Operation ID: `get_workflow_api_v1_workflows__wid__get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "id": "item-1",
  "task_id": "task-1",
  "status": "running",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/approve` — Approve Workflow Revision

- Operation ID: `approve_workflow_revision_api_v1_workflows__wid__approve_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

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

### `POST /api/v1/workflows/{wid}/bind-roles` — Bind Workflow Roles

- Operation ID: `bind_workflow_roles_api_v1_workflows__wid__bind_roles_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `BindRolesIn`

**Request example**

```json
{
  "meeple_role_binding": {}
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

### `GET /api/v1/workflows/{wid}/check-ledger` — Get Check Ledger

- Operation ID: `get_check_ledger_api_v1_workflows__wid__check_ledger_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `CheckLedgerReportOut`

**Response example**

```json
{
  "workflow_id": "workflow-1",
  "task_id": "task-1",
  "definitions": {},
  "n_total": 1,
  "n_qualified": 1,
  "valid_red": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}/check-ledger/rows` — Get Check Ledger Rows

- Operation ID: `get_check_ledger_rows_api_v1_workflows__wid__check_ledger_rows_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `record_type` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `CheckLedgerRowOut[]`

**Response example**

```json
[
  {
    "id": 1,
    "workflow_id": "workflow-1",
    "task_id": "task-1",
    "record_type": "string",
    "check_id": "check-1",
    "classification": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}/contract` — Get Workflow Contract

- Operation ID: `get_workflow_contract_api_v1_workflows__wid__contract_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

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

### `GET /api/v1/workflows/{wid}/cycle-split-plans` — List Cycle Split Plans

- Operation ID: `list_cycle_split_plans_api_v1_workflows__wid__cycle_split_plans_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

List Split Plans for a workflow (newest first, with cycles/materials).

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `loop_item_id` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `CycleSplitPlansOut`

**Response example**

```json
{
  "workflow_id": "workflow-1",
  "plans": [
    {
      "plan_id": "plan-1",
      "workflow_id": "workflow-1",
      "loop_item_id": "loop_item-1",
      "producer_slice_id": "producer_slice-1",
      "plan_hash": "string",
      "state": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/cycle-split-plans` — Submit Cycle Split Plan

- Operation ID: `submit_cycle_split_plan_api_v1_workflows__wid__cycle_split_plans_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `CycleSplitPlanIn`

**Request example**

```json
{
  "loop_item_id": "loop_item-1",
  "producer_slice_id": "producer_slice-1",
  "plan": {}
}
```

#### Response

Success status: `201`, content type `application/json`, schema `CycleSplitPlanOut`

**Response example**

```json
{
  "plan_id": "plan-1",
  "workflow_id": "workflow-1",
  "loop_item_id": "loop_item-1",
  "producer_slice_id": "producer_slice-1",
  "plan_hash": "string",
  "state": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}/cycles` — Get Execution Cycles

- Operation ID: `get_execution_cycles_api_v1_workflows__wid__cycles_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `loop_item_id` | query | no | `string \| null` | - |
| `cycle_id` | query | no | `string \| null` | - |
| `limit` | query | no | `integer \| null` | - |
| `offset` | query | no | `integer` | - |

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

### `GET /api/v1/workflows/{wid}/cycles/{cid}/slices` — Get Cycle Slices

- Operation ID: `get_cycle_slices_api_v1_workflows__wid__cycles__cid__slices_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `cid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `CycleSlicesOut`

**Response example**

```json
{
  "workflow_id": "workflow-1",
  "cycle_id": "cycle-1",
  "slices": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}/dispatch-plan` — Get Dispatch Plan

- Operation ID: `get_dispatch_plan_api_v1_workflows__wid__dispatch_plan_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Read-only plan→commit explanation for every pending Slice (#478).

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DispatchPlanOut`

**Response example**

```json
{
  "workflow_id": "workflow-1",
  "task_id": "task-1",
  "workflow_status": "string",
  "mode": "string",
  "generated_at": "string",
  "pending": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}/dossier` — Get Dossier

- Operation ID: `get_dossier_api_v1_workflows__wid__dossier_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `format` | query | no | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DossierOut`

**Response example**

```json
{
  "workflow": {},
  "metrics": {},
  "steps": [
    {}
  ],
  "packets": [
    {}
  ],
  "digest": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/dossier/rebuild` — Rebuild Dossier

- Operation ID: `rebuild_dossier_api_v1_workflows__wid__dossier_rebuild_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DossierOut`

**Response example**

```json
{
  "workflow": {},
  "metrics": {},
  "steps": [
    {}
  ],
  "packets": [
    {}
  ],
  "digest": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}/execution-slices` — Get Execution Slices

- Operation ID: `get_execution_slices_api_v1_workflows__wid__execution_slices_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `cycle_id` | query | no | `string \| null` | - |
| `slice_id` | query | no | `string \| null` | - |
| `loop_item_id` | query | no | `string \| null` | - |
| `status` | query | no | `string \| null` | - |
| `limit` | query | no | `integer \| null` | - |
| `offset` | query | no | `integer` | - |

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

### `GET /api/v1/workflows/{wid}/explain` — Get Dispatch Plan

- Operation ID: `get_dispatch_plan_api_v1_workflows__wid__explain_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Read-only plan→commit explanation for every pending Slice (#478).

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DispatchPlanOut`

**Response example**

```json
{
  "workflow_id": "workflow-1",
  "task_id": "task-1",
  "workflow_status": "string",
  "mode": "string",
  "generated_at": "string",
  "pending": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}/flat-slices` — List Flat Slices

- Operation ID: `list_flat_slices_api_v1_workflows__wid__flat_slices_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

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

### `GET /api/v1/workflows/{wid}/graph` — Get Graph

- Operation ID: `get_graph_api_v1_workflows__wid__graph_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `mode` | query | no | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowGraphOut`

**Response example**

```json
{
  "mode": "planned",
  "workflow_id": "workflow-1",
  "nodes": [
    {
      "step_id": "step-1",
      "title": "Example",
      "role_slug": "string",
      "depends_on": [
        "string"
      ],
      "kind": "string",
      "gate": true,
      "origin": "string"
    }
  ],
  "added": [
    {
      "step_id": "step-1",
      "title": "Example",
      "role_slug": "string",
      "depends_on": [
        "string"
      ],
      "kind": "string",
      "gate": true,
      "origin": "string"
    }
  ],
  "missing": [
    {
      "step_id": "step-1",
      "title": "Example",
      "role_slug": "string",
      "depends_on": [
        "string"
      ],
      "kind": "string",
      "gate": true,
      "origin": "string"
    }
  ],
  "changed": [
    {
      "step_id": "step-1",
      "field": "string",
      "planned": "string",
      "actual": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}/metrics` — Get Metrics

- Operation ID: `get_metrics_api_v1_workflows__wid__metrics_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowMetricsOut`

**Response example**

```json
{
  "workflow_id": "workflow-1",
  "task_id": "task-1",
  "execution_no": 1,
  "status": "string",
  "weight": "string",
  "weight_source": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/reject` — Reject Workflow Revision

- Operation ID: `reject_workflow_revision_api_v1_workflows__wid__reject_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `WorkflowRejectIn | null`

**Request example**

```json
"string"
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

### `POST /api/v1/workflows/{wid}/revisions` — Create Workflow Revision

- Operation ID: `create_workflow_revision_api_v1_workflows__wid__revisions_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `WorkflowRevisionIn`

**Request example**

```json
{
  "intent": {},
  "rationale": "string",
  "goal": "string"
}
```

#### Response

Success status: `201`, content type `application/json`, schema `BoardDraftOut`

**Response example**

```json
{
  "id": "item-1",
  "workspace_id": "workspace-1",
  "goal": "string",
  "tree": {},
  "tree_json": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/revisions/preview` — Preview Workflow Revision

- Operation ID: `preview_workflow_revision_api_v1_workflows__wid__revisions_preview_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `WorkflowRevisionIn`

**Request example**

```json
{
  "intent": {},
  "rationale": "string",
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

### `GET /api/v1/workflows/{wid}/rework-packets` — Get Rework Packets

- Operation ID: `get_rework_packets_api_v1_workflows__wid__rework_packets_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#481: structured ReworkPackets targeting physical Slices of this workflow.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ReworkPacketsOut`

**Response example**

```json
{
  "workflow_id": "workflow-1",
  "packets": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}/slices` — Get Slices

- Operation ID: `get_slices_api_v1_workflows__wid__slices_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowSlicesOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "workflow_id": "workflow-1",
  "task_id": "task-1"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}/split-plan-context` — Get Split Plan Context

- Operation ID: `get_split_plan_context_api_v1_workflows__wid__split_plan_context_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Read-only Split Planner context: approved Loop Body Logical Steps.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SplitPlanContextOut`

**Response example**

```json
{
  "workflow_id": "workflow-1",
  "task_id": "task-1",
  "loops": [
    {}
  ],
  "limits": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/steps/{sid}/decide` — Decide Step

- Operation ID: `decide_step_api_v1_workflows__wid__steps__sid__decide_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `sid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `StepDecideIn`

**Request example**

```json
{
  "approve": true,
  "feedback": "string",
  "packet_id": "packet-1",
  "rework_targets": [
    "string"
  ],
  "reasons": [
    "string"
  ],
  "override_reason": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "id": "item-1",
  "task_id": "task-1",
  "status": "running",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/steps/{sid}/escalate` — Escalate Step

- Operation ID: `escalate_step_api_v1_workflows__wid__steps__sid__escalate_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `sid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `StepEscalateIn`

**Request example**

```json
{
  "reason": "string",
  "triggers": [
    "string"
  ],
  "proposed_decision": "string",
  "proposed_feedback": "string",
  "evidence": [
    "string"
  ]
}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "id": "item-1",
  "task_id": "task-1",
  "status": "running",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}/steps/{sid}/packet` — Get Packet

- Operation ID: `get_packet_api_v1_workflows__wid__steps__sid__packet_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `sid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `StepPacketOut`

**Response example**

```json
{
  "step": {},
  "packet": "string",
  "decisions": [
    {
      "id": "item-1",
      "workflow_id": "workflow-1",
      "step_id": "step-1",
      "decision": "string",
      "actor": "string",
      "note": "string"
    }
  ],
  "can_decide": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/steps/{sid}/packet/refresh` — Refresh Packet

- Operation ID: `refresh_packet_api_v1_workflows__wid__steps__sid__packet_refresh_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `sid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `PacketRefreshOut`

**Response example**

```json
{
  "packet": "string",
  "decisions": [
    {
      "id": "item-1",
      "workflow_id": "workflow-1",
      "step_id": "step-1",
      "decision": "string",
      "actor": "string",
      "note": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/steps/{sid}/plan` — Plan Step

- Operation ID: `plan_step_api_v1_workflows__wid__steps__sid__plan_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `sid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `StepPlanIn`

**Request example**

```json
{
  "slices": [
    {}
  ],
  "cycles": [
    {}
  ]
}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "id": "item-1",
  "task_id": "task-1",
  "status": "running",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/steps/{sid}/replan` — Replan Step

- Operation ID: `replan_step_api_v1_workflows__wid__steps__sid__replan_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `sid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `StepReplanIn`

**Request example**

```json
{
  "reason": "string",
  "slice_spec": {},
  "red_evidence": "string",
  "approve": true
}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "id": "item-1",
  "task_id": "task-1",
  "status": "running",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/steps/{sid}/retry` — Retry Step

- Operation ID: `retry_step_api_v1_workflows__wid__steps__sid__retry_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `sid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowRetryOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "id": "item-1",
  "task_id": "task-1",
  "status": "running",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/steps/{sid}/review` — Review Step

- Operation ID: `review_step_api_v1_workflows__wid__steps__sid__review_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `sid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `StepReviewIn`

**Request example**

```json
{
  "approve": true,
  "feedback": "string",
  "reasons": [
    "string"
  ],
  "rework_targets": [
    "string"
  ],
  "packet_id": "packet-1",
  "override_reason": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "id": "item-1",
  "task_id": "task-1",
  "status": "running",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflows/{wid}/steps/{sid}/submit` — Submit Step

- Operation ID: `submit_step_api_v1_workflows__wid__steps__sid__submit_post`
- Tags: `workflow`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `sid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `StepSubmitIn`

**Request example**

```json
{
  "summary": "string",
  "evidence": [
    "string"
  ],
  "changed_paths": [
    "string"
  ],
  "slice_spec": {},
  "candidate_version_ref": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "id": "item-1",
  "task_id": "task-1",
  "status": "running",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflows/{wid}/summary` — Get Workflow Summary

- Operation ID: `get_workflow_summary_api_v1_workflows__wid__summary_get`
- Tags: `workflow`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowSummaryOut`

**Response example**

```json
{
  "evidence_remediation_count": 1,
  "evidence_remediation_in_progress": true,
  "evidence_remediation_round": 1,
  "evidence_remediation_strategy": "string",
  "evidence_remediation_next_at": "string",
  "evidence_remediation_target_slice_ids": [
    "string"
  ],
  "id": "item-1",
  "task_id": "task-1",
  "status": "running",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
