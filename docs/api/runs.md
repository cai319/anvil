<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Runs（运行） (`runs`)

[← API reference index](../api-reference.md)

角色 Run 的手动启动、查询、重启、重置、上下文包与可见性投影。

- Operations: 15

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

### `GET /api/v1/runs` — List Runs

- Operation ID: `list_runs_api_v1_runs_get`
- Tags: `runs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

active=true 只返回活跃会话（含挂起等待），供主页实时看板使用。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `role_slug` | query | no | `string \| null` | - |
| `task_id` | query | no | `string \| null` | - |
| `active` | query | no | `boolean` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RunSummaryOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "role_slug": "string",
    "task_id": "task-1",
    "status": "created",
    "started_at": "string",
    "ended_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/runs` — Start Run

- Operation ID: `start_run_api_v1_runs_post`
- Tags: `runs`
- **Idempotency**: **Idempotent** — 按 (task_id, cycle_id, role_slug) 幂等：已有活跃 run 时直接返回它，不再 spawn 第二个进程。

手动「指派并执行」：人类为任务拉起角色 run。

Agent 的唤醒路径是 @mention/step 调度，不经过该端点；若允许 Agent 调用，
它就能替任意角色拉起进程（冒充/烧 token）。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`

**Request example**

```json
{
  "task_id": "T-1",
  "role_slug": "coder",
  "cycle_id": "C-1"
}
```

#### Response

Success status: `201`, content type `application/json`, schema `RunOut`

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

### `GET /api/v1/runs/{rid}` — Get Run

- Operation ID: `get_run_api_v1_runs__rid__get`
- Tags: `runs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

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

### `DELETE /api/v1/runs/{rid}` — Release Run

- Operation ID: `release_run_api_v1_runs__rid__delete`
- Tags: `runs`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

释放进程（design §10 DELETE /runs/{id}）。

与投影/唤醒并发时靠 CAS 先行协调：只有从活跃态成功迁到 abandoned 才算赢得
取消；随后再终止进程、清 session。这样不会出现「已取消却拉起进程」——spawn
投递前的 CAS 会因终态失败，刚起的进程由 spawn 的清理分支回收。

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

### `GET /api/v1/runs/{rid}/context-manifest` — Context Manifest

- Operation ID: `context_manifest_api_v1_runs__rid__context_manifest_get`
- Tags: `runs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

本次 run 的 CIC/投影上下文清单（只含来源/预算元数据，不含正文）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |
| `kind` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ContextManifestOut[]`

**Response example**

```json
[
  {
    "id": 1,
    "manifest_schema_version": 1,
    "run_id": "run-1",
    "role_slug": "string",
    "task_id": "task-1",
    "cycle_key": "string",
    "kind": "string",
    "created_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runs/{rid}/context-packet` — Context Packet

- Operation ID: `context_packet_api_v1_runs__rid__context_packet_get`
- Tags: `runs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

v1.8x 公开上下文包（``context_packet``）；``CIC`` 仅内部名。

返回该 run 最近一次按地址组装的上下文包 manifest：完整地址、区块
（scope/source/version/digest）、裁剪、session mode、恢复与候选版本。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ContextManifestOut`

**Response example**

```json
{
  "id": 1,
  "manifest_schema_version": 1,
  "run_id": "run-1",
  "role_slug": "string",
  "task_id": "task-1",
  "cycle_key": "string",
  "kind": "string",
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/runs/{rid}/full-reset` — Full Reset

- Operation ID: `full_reset_api_v1_runs__rid__full_reset_post`
- Tags: `runs`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

full reset：会话与记忆全清，仅保留 profile/instruction；先自动备份 home。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RunResetOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "task_id": "task-1",
  "status": "created",
  "profile_snapshot": "string",
  "worktree_path": "string",
  "reset": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runs/{rid}/log` — Run Log

- Operation ID: `run_log_api_v1_runs__rid__log_get`
- Tags: `runs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

该 run 的 stdout/stderr 日志。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RunLogOut`

**Response example**

```json
{
  "run_id": "run-1",
  "exists": true,
  "content": "string",
  "log_path": "string",
  "truncated": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/runs/{rid}/restart` — Restart Run

- Operation ID: `restart_run_api_v1_runs__rid__restart_post`
- Tags: `runs`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

restart：结束进程、保留会话记忆，重新拉起（design §6.3）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RunResetOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "task_id": "task-1",
  "status": "created",
  "profile_snapshot": "string",
  "worktree_path": "string",
  "reset": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runs/{rid}/sandbox` — Run Sandbox

- Operation ID: `run_sandbox_api_v1_runs__rid__sandbox_get`
- Tags: `runs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

该 run 的沙箱实例/能力/峰值/退出原因；前端运行详情卡片使用。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RunSandboxOut`

**Response example**

```json
{
  "run_id": "run-1",
  "instance_id": "instance-1",
  "instance": {},
  "backend": "string",
  "profile": "string",
  "network": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/runs/{rid}/session-reset` — Session Reset

- Operation ID: `session_reset_api_v1_runs__rid__session_reset_post`
- Tags: `runs`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

session reset：丢弃会话上下文，保留 MEMORY.md 与 notes。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RunResetOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "task_id": "task-1",
  "status": "created",
  "profile_snapshot": "string",
  "worktree_path": "string",
  "reset": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runs/{rid}/snapshot` — Run Snapshot

- Operation ID: `run_snapshot_api_v1_runs__rid__snapshot_get`
- Tags: `runs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

该 run 冻结的 profile 快照（config snapshot）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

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

### `GET /api/v1/runs/{rid}/subagents` — Run Subagents

- Operation ID: `run_subagents_api_v1_runs__rid__subagents_get`
- Tags: `runs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

该 run 的运行时子代理观测记录（只读；Anvil 不管理其状态机）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |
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

### `GET /api/v1/runs/{rid}/timeline` — Run Timeline

- Operation ID: `run_timeline_api_v1_runs__rid__timeline_get`
- Tags: `runs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

该 run 的生命周期迁移事件（运行会话追溯）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RunTimelineEventOut[]`

**Response example**

```json
[
  {
    "key": "string",
    "ts": "string",
    "kind": "string",
    "role": "string",
    "task_id": "task-1",
    "run_id": "run-1"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runs/{rid}/visibility` — Run Visibility

- Operation ID: `run_visibility_api_v1_runs__rid__visibility_get`
- Tags: `runs`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

该 run 地址的统一可见性投影；可选授权一次运行时文件读取。

CIC/timeline/inbox/subagent/file 共用同一套 task|cycle|slice|private 规则
（v1.8x #222）。``path`` 存在时返回该路径是否可读及命中的可见性级别。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `rid` | path | yes | `string` | - |
| `path` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RunVisibilityOut`

**Response example**

```json
{
  "viewer": {},
  "visibility_values": [
    "string"
  ],
  "subagent_output_reusable": true,
  "file": "example.txt"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
