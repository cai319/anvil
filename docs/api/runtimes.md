<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Runtimes（运行时定义） (`runtimes`)

[← API reference index](../api-reference.md)

运行时定义的注册、自检与列表查询。

- Operations: 16

## State transitions

### role_runtime

常驻角色进程状态。

- Vocabulary: `ROLE_RUNTIME_STATUSES`
- States: `starting`, `idle`, `busy`, `dead`

| From | To | Trigger |
|---|---|---|
| `starting` | `idle` | process ready |
| `idle` | `busy` | run delivered |
| `busy` | `idle` | turn completed / suspended |
| `starting` | `dead` | startup failed |
| `idle` | `dead` | process exit / idle release |
| `busy` | `dead` | process crash |

## Operations

### `GET /api/v1/runtimes` — List Runtimes

- Operation ID: `list_runtimes_api_v1_runtimes_get`
- Tags: `runtimes`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "display_name": "string",
    "executable_path": "string",
    "detected_version": "string",
    "status": "ready",
    "capabilities": {}
  }
]
```

#### Errors

No documented error responses.

### `POST /api/v1/runtimes` — Register Runtime

- Operation ID: `register_runtime_api_v1_runtimes_post`
- Tags: `runtimes`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `RuntimeIn`

**Request example**

```json
{
  "id": "item-1",
  "display_name": "string",
  "executable_path": "string",
  "executable": "string",
  "detected_version": "string",
  "status": "ready"
}
```

#### Response

Success status: `201`, content type `application/json`, schema `RuntimeOut`

**Response example**

```json
{
  "id": "item-1",
  "display_name": "string",
  "executable_path": "string",
  "detected_version": "string",
  "status": "ready",
  "capabilities": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runtimes/compatibility` — Runtime Compatibility

- Operation ID: `runtime_compatibility_api_v1_runtimes_compatibility_get`
- Tags: `runtimes`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Runtime × CLI version × OS/backend compatibility matrix + release gate.

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeCompatibilityMatrixOut`

**Response example**

```json
{
  "generated_at": "string",
  "runtimes": [
    {
      "runtime_id": "runtime-1",
      "display_name": "string",
      "enabled": true,
      "runtime_status": "string",
      "detected_version": "string",
      "capabilities": {},
      "compatibility": "ok"
    }
  ],
  "gate": {
    "ok": true,
    "missing": [
      "string"
    ],
    "stale": [
      "string"
    ],
    "failed": [
      "string"
    ]
  }
}
```

#### Errors

No documented error responses.

### `GET /api/v1/runtimes/default` — Get Default Runtime

- Operation ID: `get_default_runtime_api_v1_runtimes_default_get`
- Tags: `runtimes`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

当前默认运行时（AI 生成画像/角色使用）。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DefaultRuntimeOut`

**Response example**

```json
{
  "id": "item-1",
  "runtime": {}
}
```

#### Errors

No documented error responses.

### `PUT /api/v1/runtimes/default` — Set Default Runtime

- Operation ID: `set_default_runtime_api_v1_runtimes_default_put`
- Tags: `runtimes`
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

Success status: `200`, content type `application/json`, schema `DefaultRuntimeOut`

**Response example**

```json
{
  "id": "item-1",
  "runtime": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/runtimes/discover` — Discover Runtimes

- Operation ID: `discover_runtimes_api_v1_runtimes_discover_post`
- Tags: `runtimes`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "display_name": "string",
    "executable_path": "string",
    "detected_version": "string",
    "status": "ready",
    "capabilities": {}
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runtimes/{rid}` — Get Runtime

- Operation ID: `get_runtime_api_v1_runtimes__rid__get`
- Tags: `runtimes`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeOut`

**Response example**

```json
{
  "id": "item-1",
  "display_name": "string",
  "executable_path": "string",
  "detected_version": "string",
  "status": "ready",
  "capabilities": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/runtimes/{rid}` — Update Runtime

- Operation ID: `update_runtime_api_v1_runtimes__rid__put`
- Tags: `runtimes`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `RuntimeIn`

**Request example**

```json
{
  "id": "item-1",
  "display_name": "string",
  "executable_path": "string",
  "executable": "string",
  "detected_version": "string",
  "status": "ready"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeOut`

**Response example**

```json
{
  "id": "item-1",
  "display_name": "string",
  "executable_path": "string",
  "detected_version": "string",
  "status": "ready",
  "capabilities": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/runtimes/{rid}` — Delete Runtime

- Operation ID: `delete_runtime_api_v1_runtimes__rid__delete`
- Tags: `runtimes`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runtimes/{rid}/capabilities` — Runtime Capabilities

- Operation ID: `runtime_capabilities_api_v1_runtimes__rid__capabilities_get`
- Tags: `runtimes`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeCapabilitiesOut`

**Response example**

```json
{
  "id": "item-1",
  "capabilities": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runtimes/{rid}/catalog` — Runtime Catalog

- Operation ID: `runtime_catalog_api_v1_runtimes__rid__catalog_get`
- Tags: `runtimes`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

该运行时自身的默认 skill / MCP 列表（供角色勾选加载）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeCatalogOut`

**Response example**

```json
{
  "runtime": "string",
  "skills": [
    {}
  ],
  "mcp_servers": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runtimes/{rid}/definition` — Get Runtime Definition

- Operation ID: `get_runtime_definition_api_v1_runtimes__rid__definition_get`
- Tags: `runtimes`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

返回运行时的 YAML 原文与来源，供 UI 编辑；可能含 MCP env，仅 human 可读。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeDefinitionOut`

**Response example**

```json
{
  "id": "item-1",
  "yaml": "string",
  "source": "string",
  "builtin": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/runtimes/{rid}/definition` — Put Runtime Definition

- Operation ID: `put_runtime_definition_api_v1_runtimes__rid__definition_put`
- Tags: `runtimes`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

新增/覆盖用户运行时定义：写 YAML → 探测 → 落库。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeOut`

**Response example**

```json
{
  "id": "item-1",
  "display_name": "string",
  "executable_path": "string",
  "detected_version": "string",
  "status": "ready",
  "capabilities": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/runtimes/{rid}/health` — Health Runtime

- Operation ID: `health_runtime_api_v1_runtimes__rid__health_post`
- Tags: `runtimes`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

健康检查：在临时目录跑一次最小任务（design §2.4），会消耗少量额度。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeHealthOut`

**Response example**

```json
{
  "id": "item-1",
  "ok": true,
  "status": "string",
  "detail": "string",
  "log": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runtimes/{rid}/models` — List Runtime Models

- Operation ID: `list_runtime_models_api_v1_runtimes__rid__models_get`
- Tags: `runtimes`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

仅返回所选运行时的本地模型标识，不读取远端账户。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `string[]`

**Response example**

```json
[
  "string"
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/runtimes/{rid}/probe` — Probe Runtime

- Operation ID: `probe_runtime_api_v1_runtimes__rid__probe_post`
- Tags: `runtimes`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeOut`

**Response example**

```json
{
  "id": "item-1",
  "display_name": "string",
  "executable_path": "string",
  "detected_version": "string",
  "status": "ready",
  "capabilities": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
