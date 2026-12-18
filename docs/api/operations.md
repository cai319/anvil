<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Operations（运维操作） (`operations`)

[← API reference index](../api-reference.md)

运维状态、启停、审批与角色版本回滚等人类操作。

- Operations: 8

## Operations

### `POST /api/v1/operations/cycles/resume` — Resume Cycles

- Operation ID: `resume_cycles_api_v1_operations_cycles_resume_post`
- Tags: `operations`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **optional**, content type `application/json`, schema `OperationActionIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `OperationSwitchOut`

**Response example**

```json
{
  "operation": "string",
  "stopped": true,
  "changed": true,
  "reason": "string",
  "actor": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/operations/cycles/stop` — Stop Cycles

- Operation ID: `stop_cycles_api_v1_operations_cycles_stop_post`
- Tags: `operations`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **optional**, content type `application/json`, schema `OperationActionIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `OperationSwitchOut`

**Response example**

```json
{
  "operation": "string",
  "stopped": true,
  "changed": true,
  "reason": "string",
  "actor": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/operations/publishing/resume` — Resume Publishing

- Operation ID: `resume_publishing_api_v1_operations_publishing_resume_post`
- Tags: `operations`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **optional**, content type `application/json`, schema `OperationActionIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `OperationSwitchOut`

**Response example**

```json
{
  "operation": "string",
  "stopped": true,
  "changed": true,
  "reason": "string",
  "actor": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/operations/publishing/stop` — Stop Publishing

- Operation ID: `stop_publishing_api_v1_operations_publishing_stop_post`
- Tags: `operations`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **optional**, content type `application/json`, schema `OperationActionIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `OperationSwitchOut`

**Response example**

```json
{
  "operation": "string",
  "stopped": true,
  "changed": true,
  "reason": "string",
  "actor": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/operations/roles/{slug}/rollback/{version}` — Rollback Role

- Operation ID: `rollback_role_api_v1_operations_roles__slug__rollback__version__post`
- Tags: `operations`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `version` | path | yes | `integer` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `OperationActionIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `RollbackOperationOut`

**Response example**

```json
{
  "operation": "string",
  "role": "string",
  "version": 1,
  "previous_version": 1,
  "manifest_digest": "string",
  "created": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/operations/status` — Get Operations Status

- Operation ID: `get_operations_status_api_v1_operations_status_get`
- Tags: `operations`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `OperationsStatusOut`

**Response example**

```json
{
  "cycles": {},
  "publishing": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/operations/workflows/{wid}/pause` — Pause Workflow

- Operation ID: `pause_workflow_api_v1_operations_workflows__wid__pause_post`
- Tags: `operations`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `OperationActionIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowOperationOut`

**Response example**

```json
{
  "operation": "string",
  "workflow_id": "workflow-1",
  "task_id": "task-1",
  "paused_runs": [
    "string"
  ],
  "terminated": true,
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/operations/workflows/{wid}/terminate` — Terminate Workflow

- Operation ID: `terminate_workflow_api_v1_operations_workflows__wid__terminate_post`
- Tags: `operations`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `OperationActionIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowOperationOut`

**Response example**

```json
{
  "operation": "string",
  "workflow_id": "workflow-1",
  "task_id": "task-1",
  "paused_runs": [
    "string"
  ],
  "terminated": true,
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
