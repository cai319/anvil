<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Roles（角色） (`roles`)

[← API reference index](../api-reference.md)

角色画像、运行时绑定、版本发布/回滚、会话与评估入口。

- Operations: 32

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

### `GET /api/v1/roles` — List Roles

- Operation ID: `list_roles_api_v1_roles_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `include_deleted` | query | no | `boolean` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleOut[]`

**Response example**

```json
[
  {
    "slug": "example-slug",
    "display_name": "string",
    "avatar_color": "string",
    "avatar": "string",
    "home_path": "string",
    "enabled": true,
    "created_at": "string",
    "updated_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles` — Create Role

- Operation ID: `create_role_api_v1_roles_post`
- Tags: `roles`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `RoleIn`

**Request example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "avatar_color": "string",
  "avatar": "string",
  "kind": "string",
  "description": "string"
}
```

#### Response

Success status: `201`, content type `application/json`, schema `RoleOut`

**Response example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "avatar_color": "string",
  "avatar": "string",
  "home_path": "string",
  "enabled": true,
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/auto` — Auto Create Role

- Operation ID: `auto_create_role_api_v1_roles_auto_post`
- Tags: `roles`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

从自然人一句描述自动生成角色（能力/定位/职责/系统提示）并创建。

owner 2026-10-19：定义角色时可以「一句话生成」其能力与定位作为基础背景。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `RoleOut`

**Response example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "avatar_color": "string",
  "avatar": "string",
  "home_path": "string",
  "enabled": true,
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/expand` — Expand Role

- Operation ID: `expand_role_api_v1_roles_expand_post`
- Tags: `roles`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Agent 自行扩展团队（Raft 风格）：创建新 agent 并继承创建者的 runtime。

约束：仅 Agent 会话可调用；每日至多 N 个（默认 3）；总角色数上限；
不继承/不允许设置 tools、permission_mode 以外的高权限字段。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `RoleOut`

**Response example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "avatar_color": "string",
  "avatar": "string",
  "home_path": "string",
  "enabled": true,
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/onboarding/ensure` — Ensure Onboarding Role

- Operation ID: `ensure_onboarding_role_api_v1_roles_onboarding_ensure_post`
- Tags: `roles`
- **Idempotency**: **Idempotent** — 幂等确保内置任务助理 Cindy 存在；重复调用不会创建重复角色。

确保内置任务助理 Cindy 存在；供 anvil init/运维显式调用（幂等）。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleOut`

**Response example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "avatar_color": "string",
  "avatar": "string",
  "home_path": "string",
  "enabled": true,
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/runtime` — List Role Runtimes

- Operation ID: `list_role_runtimes_api_v1_roles_runtime_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

所有角色的运行时状态；任务大厅据此判断角色忙在哪张任务卡上。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleRuntimeStatusOut[]`

**Response example**

```json
[
  {
    "role_slug": "string",
    "alive": true,
    "status": "starting",
    "busy_since": "string",
    "pid": 1,
    "session_id": "session-1"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}` — Get Role

- Operation ID: `get_role_api_v1_roles__slug__get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleOut`

**Response example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "avatar_color": "string",
  "avatar": "string",
  "home_path": "string",
  "enabled": true,
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/roles/{slug}` — Update Role

- Operation ID: `update_role_api_v1_roles__slug__put`
- Tags: `roles`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `RoleIn`

**Request example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "avatar_color": "string",
  "avatar": "string",
  "kind": "string",
  "description": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `RoleOut`

**Response example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "avatar_color": "string",
  "avatar": "string",
  "home_path": "string",
  "enabled": true,
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/roles/{slug}` — Delete Role

- Operation ID: `delete_role_api_v1_roles__slug__delete`
- Tags: `roles`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/roles/{slug}/avatar` — Update Role Avatar

- Operation ID: `update_role_avatar_api_v1_roles__slug__avatar_put`
- Tags: `roles`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

角色头像独立更新：只改外观，不重存整份角色配置。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `RoleOut`

**Response example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "avatar_color": "string",
  "avatar": "string",
  "home_path": "string",
  "enabled": true,
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/catalog` — Role Catalog

- Operation ID: `role_catalog_api_v1_roles__slug__catalog_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleCatalogOut`

**Response example**

```json
{
  "skills": [
    "string"
  ],
  "mcp": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/roles/{slug}/catalog` — Update Role Catalog

- Operation ID: `update_role_catalog_api_v1_roles__slug__catalog_put`
- Tags: `roles`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `RoleToolsOut`

**Response example**

```json
{
  "preset": "string",
  "max_tool_tokens": 1,
  "allowlist": [
    {}
  ],
  "skills": [
    "string"
  ],
  "mcp": [
    "string"
  ],
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/{slug}/clone` — Clone Role

- Operation ID: `clone_role_api_v1_roles__slug__clone_post`
- Tags: `roles`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `201`, content type `application/json`, schema `RoleOut`

**Response example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "avatar_color": "string",
  "avatar": "string",
  "home_path": "string",
  "enabled": true,
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/effective-config` — Effective Config

- Operation ID: `effective_config_api_v1_roles__slug__effective_config_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleEffectiveConfigOut`

**Response example**

```json
{
  "role": "string",
  "runtime": {},
  "workspace": {},
  "tools": {},
  "projection": {},
  "effective": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/evaluations` — Role Evaluations

- Operation ID: `role_evaluations_api_v1_roles__slug__evaluations_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

只读角色执行评分聚合（REE-READ-2 / REE-READ-4）。

human 可读任意角色；角色 token 只能读自己。响应只含聚合统计，绝不返回
逐任务人工评论。历史数据在评分开关关闭后仍可读。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `since` | query | no | `string \| null` | - |
| `until` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleEvaluationAggregateOut`

**Response example**

```json
{
  "n": 1,
  "scored": 1,
  "mean": 1.0,
  "median": 1.0,
  "distribution": {
    "key": 1
  },
  "insufficient": 1,
  "role_slug": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/{slug}/generate` — Generate Role

- Operation ID: `generate_role_api_v1_roles__slug__generate_post`
- Tags: `roles`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

用角色自己的运行时生成画像；``?async=true`` 返回 job handle。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `RoleGenerateOut`

**Response example**

```json
{
  "working_mode": "string",
  "skill_description": "string",
  "system_prompt": "string",
  "responsibilities": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/home` — Role Home

- Operation ID: `role_home_api_v1_roles__slug__home_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleHomeTreeOut`

**Response example**

```json
{
  "slug": "example-slug",
  "home_path": "string",
  "files": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/home/file` — Role Home File

- Operation ID: `role_home_file_api_v1_roles__slug__home_file_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

只读展示角色 home 内文件（design §10；默认只读，编辑请用「给角色发指令」）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `path` | query | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleHomeFileOut`

**Response example**

```json
{
  "slug": "example-slug",
  "path": "example.txt",
  "content": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/home/history` — Role Home History

- Operation ID: `role_home_history_api_v1_roles__slug__home_history_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `path` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleHomeHistoryOut`

**Response example**

```json
{
  "slug": "example-slug",
  "path": "example.txt",
  "commits": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/{slug}/message` — Message Role

- Operation ID: `message_role_api_v1_roles__slug__message_post`
- Tags: `roles`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

向角色直接发指令（design §10 唤醒源之一）：创建无任务 run 并立即派发。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `RunOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "task_id": "task-1",
  "status": "created",
  "profile_snapshot": "string",
  "worktree_path": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/metrics` — Role Metrics

- Operation ID: `role_metrics_api_v1_roles__slug__metrics_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

角色执行指标（design §10 / §6.5）：run 分布 + Token 用量 + 任务吞吐。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleMetricsOut`

**Response example**

```json
{
  "role": "string",
  "runs": 1,
  "runs_by_status": {
    "key": 1
  },
  "tasks_total": 1,
  "tasks_done": 1,
  "input_tokens": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/profile` — Role Profile

- Operation ID: `role_profile_api_v1_roles__slug__profile_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleProfileOut`

**Response example**

```json
{
  "system_prompt": "string",
  "responsibilities": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/roles/{slug}/profile` — Update Role Profile

- Operation ID: `update_role_profile_api_v1_roles__slug__profile_put`
- Tags: `roles`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `RoleProfileOut`

**Response example**

```json
{
  "system_prompt": "string",
  "responsibilities": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/{slug}/rollback/{version}` — Rollback Role

- Operation ID: `rollback_role_api_v1_roles__slug__rollback__version__post`
- Tags: `roles`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `version` | path | yes | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleOut`

**Response example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "avatar_color": "string",
  "avatar": "string",
  "home_path": "string",
  "enabled": true,
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/runtime` — Role Runtime

- Operation ID: `role_runtime_api_v1_roles__slug__runtime_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

角色当前运行时：进程忙闲、内存指标、正在处理的任务、队列、上下文槽。

任务详情用它回答「这个角色现在是不是在忙别的任务、本任务排了几条」。
RSS/轮次/回收遥测属于进程级人类可见面；Agent 读取自身运行时只保留
既有上下文 token、队列深度与活跃子代理字段，其余内存遥测脱敏为 null。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleRuntimeStatusOut`

**Response example**

```json
{
  "role_slug": "string",
  "alive": true,
  "status": "starting",
  "busy_since": "string",
  "pid": 1,
  "session_id": "session-1"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/roles/{slug}/runtime` — Update Role Runtime

- Operation ID: `update_role_runtime_api_v1_roles__slug__runtime_put`
- Tags: `roles`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

绑定运行时并/或设置思考强度；保留 permission_mode 等其它运行时字段。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `RoleOut`

**Response example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "avatar_color": "string",
  "avatar": "string",
  "home_path": "string",
  "enabled": true,
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/{slug}/session-reset` — Reset Role Session

- Operation ID: `reset_role_session_api_v1_roles__slug__session_reset_post`
- Tags: `roles`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

重置角色常驻会话上下文；保留 MEMORY.md / notes。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleSessionResetOut`

**Response example**

```json
{
  "slug": "example-slug",
  "reset": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/subagents` — Role Subagents

- Operation ID: `role_subagents_api_v1_roles__slug__subagents_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

角色历史运行时子代理（只读观测）；Agent 只能读自己。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `status` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SubagentRecordOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "run_id": "run-1",
    "role_slug": "string",
    "task_id": "task-1",
    "tool_use_id": "tool_use-1",
    "tool_name": "string",
    "status": "string",
    "started_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/tools` — Role Tools

- Operation ID: `role_tools_api_v1_roles__slug__tools_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleToolsOut`

**Response example**

```json
{
  "preset": "string",
  "max_tool_tokens": 1,
  "allowlist": [
    {}
  ],
  "skills": [
    "string"
  ],
  "mcp": [
    "string"
  ],
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/roles/{slug}/tools` — Update Role Tools

- Operation ID: `update_role_tools_api_v1_roles__slug__tools_put`
- Tags: `roles`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `ToolsIn`

**Request example**

```json
{
  "preset": "string",
  "allowlist": [
    {}
  ],
  "max_tool_tokens": 1
}
```

#### Response

Success status: `200`, content type `application/json`, schema `RoleToolsOut`

**Response example**

```json
{
  "preset": "string",
  "max_tool_tokens": 1,
  "allowlist": [
    {}
  ],
  "skills": [
    "string"
  ],
  "mcp": [
    "string"
  ],
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/versions` — Role Versions

- Operation ID: `role_versions_api_v1_roles__slug__versions_get`
- Tags: `roles`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `kind` | query | no | `string \| null` | - |
| `status` | query | no | `string \| null` | - |
| `source` | query | no | `string \| null` | - |
| `limit` | query | no | `integer \| null` | - |
| `offset` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleVersionOut[]`

**Response example**

```json
[
  {
    "version": 1,
    "display_name": "string",
    "source": "string",
    "kind": "string",
    "status": "string",
    "created_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tools/estimate` — Estimate Tools

- Operation ID: `estimate_tools_api_v1_tools_estimate_post`
- Tags: `roles`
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

Success status: `200`, content type `application/json`, schema `ToolEstimateOut`

**Response example**

```json
{
  "estimate": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
