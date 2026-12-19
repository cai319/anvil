<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Tooling（工具治理） (`tooling`)

[← API reference index](../api-reference.md)

技能/MCP 导入、工具预设、问题跟踪器设置与异步测试。

- Operations: 20

## Operations

### `GET /api/v1/mcp/servers` — List Mcp Servers

- Operation ID: `list_mcp_servers_api_v1_mcp_servers_get`
- Tags: `tooling`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `McpServerOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "name": "Example",
    "transport": "string",
    "command": "string",
    "args": [
      "string"
    ],
    "env": {}
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/mcp/servers` — Create Mcp Server

- Operation ID: `create_mcp_server_api_v1_mcp_servers_post`
- Tags: `tooling`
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

Success status: `201`, content type `application/json`, schema `McpServerOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "transport": "string",
  "command": "string",
  "args": [
    "string"
  ],
  "env": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/mcp/servers/{mid}` — Get Mcp Server

- Operation ID: `get_mcp_server_api_v1_mcp_servers__mid__get`
- Tags: `tooling`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `mid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `McpServerOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "transport": "string",
  "command": "string",
  "args": [
    "string"
  ],
  "env": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/mcp/servers/{mid}` — Update Mcp Server

- Operation ID: `update_mcp_server_api_v1_mcp_servers__mid__put`
- Tags: `tooling`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `mid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `McpServerOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "transport": "string",
  "command": "string",
  "args": [
    "string"
  ],
  "env": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/mcp/servers/{mid}` — Delete Mcp Server

- Operation ID: `delete_mcp_server_api_v1_mcp_servers__mid__delete`
- Tags: `tooling`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `mid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/mcp/servers/{mid}/test` — Test Mcp Server

- Operation ID: `test_mcp_server_api_v1_mcp_servers__mid__test_post`
- Tags: `tooling`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

MCP 握手探测（stdio：initialize + tools/list），刷新工具缓存。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `mid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `McpTestOut`

**Response example**

```json
{
  "ok": true,
  "server": "string",
  "tools": [
    "string"
  ],
  "message": "string",
  "elapsed_ms": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/mcp/servers/{mid}/tools` — Mcp Server Tools

- Operation ID: `mcp_server_tools_api_v1_mcp_servers__mid__tools_get`
- Tags: `tooling`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `mid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `McpToolsOut`

**Response example**

```json
{
  "server": "string",
  "tools": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/skills` — List Skills

- Operation ID: `list_skills_api_v1_skills_get`
- Tags: `tooling`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `runtime` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SkillOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "name": "Example",
    "description": "string",
    "content": "string",
    "runtime": "string",
    "created_at": "string",
    "updated_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/skills` — Create Skill

- Operation ID: `create_skill_api_v1_skills_post`
- Tags: `tooling`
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

Success status: `201`, content type `application/json`, schema `SkillOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "description": "string",
  "content": "string",
  "runtime": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/skills/{sid}` — Get Skill

- Operation ID: `get_skill_api_v1_skills__sid__get`
- Tags: `tooling`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `sid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SkillOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "description": "string",
  "content": "string",
  "runtime": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/skills/{sid}` — Update Skill

- Operation ID: `update_skill_api_v1_skills__sid__put`
- Tags: `tooling`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `sid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `SkillOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "description": "string",
  "content": "string",
  "runtime": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/skills/{sid}` — Delete Skill

- Operation ID: `delete_skill_api_v1_skills__sid__delete`
- Tags: `tooling`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `sid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/skills/{sid}/compat` — Skill Compat

- Operation ID: `skill_compat_api_v1_skills__sid__compat_get`
- Tags: `tooling`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `sid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SkillCompatOut`

**Response example**

```json
{
  "skill": "string",
  "runtime": "string",
  "compatible": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/skills/{sid}/versions` — Skill Versions

- Operation ID: `skill_versions_api_v1_skills__sid__versions_get`
- Tags: `tooling`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `sid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SkillVersionOut[]`

**Response example**

```json
[
  {
    "version": 1,
    "created_at": "string",
    "chars": 1
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tooling/import/mcp` — Import Mcp

- Operation ID: `import_mcp_api_v1_tooling_import_mcp_post`
- Tags: `tooling`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `multipart/form-data`, schema `Body_import_mcp_api_v1_tooling_import_mcp_post`

**Request example**

```json
{
  "runtime": "string",
  "overwrite": true,
  "paths": "string",
  "files": [
    "string"
  ]
}
```

#### Response

Success status: `201`, content type `application/json`, schema `ToolImportOut`

**Response example**

```json
{
  "imported": [
    "string"
  ],
  "updated": [
    "string"
  ],
  "skipped": [
    "string"
  ],
  "count": 1,
  "runtime": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tooling/import/skills` — Import Skills

- Operation ID: `import_skills_api_v1_tooling_import_skills_post`
- Tags: `tooling`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `multipart/form-data`, schema `Body_import_skills_api_v1_tooling_import_skills_post`

**Request example**

```json
{
  "runtime": "string",
  "overwrite": true,
  "paths": "string",
  "files": [
    "string"
  ]
}
```

#### Response

Success status: `201`, content type `application/json`, schema `ToolImportOut`

**Response example**

```json
{
  "imported": [
    "string"
  ],
  "updated": [
    "string"
  ],
  "skipped": [
    "string"
  ],
  "count": 1,
  "runtime": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tooling/issue-tracker` — Get Issue Tracker

- Operation ID: `get_issue_tracker_api_v1_tooling_issue_tracker_get`
- Tags: `tooling`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `IssueTrackerSettingsOut`

**Response example**

```json
{
  "server_url": "string",
  "configured": true,
  "source_prefix": "string",
  "field_max_chars": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/tooling/issue-tracker` — Save Issue Tracker

- Operation ID: `save_issue_tracker_api_v1_tooling_issue_tracker_put`
- Tags: `tooling`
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

Success status: `200`, content type `application/json`, schema `IssueTrackerSettingsOut`

**Response example**

```json
{
  "server_url": "string",
  "configured": true,
  "source_prefix": "string",
  "field_max_chars": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tooling/issue-tracker/test` — Test Issue Tracker

- Operation ID: `test_issue_tracker_api_v1_tooling_issue_tracker_test_post`
- Tags: `tooling`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

连通性测试；``?async=true`` / ``Prefer: respond-async`` 返回 job handle。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `IssueTrackerTestOut`

**Response example**

```json
{
  "ok": true,
  "endpoint": "string",
  "status": 1,
  "latency_ms": 1,
  "elapsed_ms": 1,
  "error_type": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/tools/presets` — List Tool Presets

- Operation ID: `list_tool_presets_api_v1_tools_presets_get`
- Tags: `tooling`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ToolPresetOut`

**Response example**

```json
{
  "presets": {}
}
```

#### Errors

No documented error responses.
