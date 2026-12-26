<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# System（系统元信息） (`system`)

[← API reference index](../api-reference.md)

系统元信息、版本兼容面与运维健康检查。

- Operations: 7

## Operations

### `GET /api/v1/system/diagnostics` — Get Diagnostics

- Operation ID: `get_diagnostics_api_v1_system_diagnostics_get`
- Tags: `system`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Recent structured operational events in this process, newest first.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `minimum` | query | no | `enum (DEBUG, INFO, WARNING, ERROR, CRITICAL)` | - |
| `source` | query | no | `enum (system, scheduler, task, runtime, frontend) \| null` | - |
| `q` | query | no | `string` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `DiagnosticsOut`

**Response example**

```json
{
  "level": "DEBUG",
  "capacity": 1,
  "archiving": true,
  "dropped": 1,
  "items": [
    {
      "id": 1,
      "at": "string",
      "level": "DEBUG",
      "source": "system",
      "event": "string",
      "context": {
        "key": "string"
      }
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/system/frontend-metrics` — Post Frontend Metrics

- Operation ID: `post_frontend_metrics_api_v1_system_frontend_metrics_post`
- Tags: `system`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Ingest a frontend request-chain batch for ``/system/metrics`` (#491).

Human-only like the rest of the system metrics surface; bounded by the
typed request model (max 1000 latency samples / 100 samples per batch).

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `FrontendChainMetricsIn`

**Request example**

```json
{
  "client_id": "client-1",
  "captured_at": "string",
  "requests_total": 1,
  "errors_total": 1,
  "latencies_ms": [
    1.0
  ],
  "first_load_ms": 1.0
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FrontendChainReportOut`

**Response example**

```json
{
  "ok": true,
  "reports": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/system/invariants` — Get Invariants

- Operation ID: `get_invariants_api_v1_system_invariants_get`
- Tags: `system`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Read-only execution invariant audit (#468).

Reports violating Slice/Cycle/Loop/HumanTodo objects and reasons without
writing business state. Global across tasks, so it shares the human-only
visibility boundary with ``GET /system/reconcile``.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `workflow_id` | query | no | `string \| null` | filter to one workflow id |
| `task_id` | query | no | `string \| null` | filter to one task id |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `InvariantAuditOut`

**Response example**

```json
{
  "ok": true,
  "checked_at": "string",
  "filters": {
    "key": "string"
  },
  "counts": {
    "key": 1
  },
  "total": 1,
  "audited": {
    "key": 1
  }
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/system/meta` — Get Meta

- Operation ID: `get_meta_api_v1_system_meta_get`
- Tags: `system`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Read-only compatibility probe: schema/definition/API/event versions.

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SystemMetaOut`

**Response example**

```json
{
  "schema_version": 1,
  "database_schema_version": 1,
  "target_schema_version": 1,
  "definition_schema_version": 1,
  "api_version": "string",
  "event_schema_version": 1,
  "build_version": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/system/metrics` — Get Metrics

- Operation ID: `get_metrics_api_v1_system_metrics_get`
- Tags: `system`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Human-visible process/database performance readings (#446/#455).

Exposes RSS, SQLite connection pool state (limit/open/active/idle/waiters),
request concurrency, scheduler last-tick timings/counts, SSE subscriber and
backpressure counters, role delivery queue depth/retries, and main/graph
database + WAL sizes. The additive ``slo`` section (#491) exposes
scheduler phase failures/durations, recovery success rate/MTTR, retry/
backoff, lease, human-wait, Context Packet, workflow/queue histograms,
frontend chain metrics, thresholds and alerts. Agent tokens are rejected
(403): these process-level readings are not task-scoped. The handler reads
the in-process snapshot, file metadata and read-only DB aggregates for the
persisted SLO sections on the request connection.

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SystemMetricsOut`

**Response example**

```json
{
  "captured_at": "string",
  "rss_bytes": 1,
  "rss_mib": 1.0,
  "pool": {
    "enabled": true,
    "limit": 1,
    "open": 1,
    "active": 1,
    "in_use": 1,
    "idle": 1
  },
  "requests": {
    "active": 1,
    "peak": 1,
    "total": 1
  },
  "scheduler": {
    "enabled": true,
    "running": true,
    "interval_seconds": 1.0,
    "stalled_phase": "string",
    "stall_seconds": 1.0,
    "ticks_total": 1
  },
  "pool_limit": 1,
  "connections_open": 1,
  "connections_active": 1,
  "connections_idle": 1,
  "connections_waiting": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/system/reconcile` — Get Reconcile

- Operation ID: `get_reconcile_api_v1_system_reconcile_get`
- Tags: `system`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Read-only runtime reconciliation report (doctor/status page).

报告聚合了全库跨任务的 run/task/role/过期 token 信息，无法按单个任务再
安全脱敏，因此只对 human 开放（P0-6）；agent token 越权读取返回 403。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ReconcileReportOut`

**Response example**

```json
{
  "ok": true,
  "stale_hours": 1.0,
  "checked_at": "string",
  "counts": {
    "expired_role_tokens": 1,
    "stale_runs": 1,
    "stale_workflows": 1,
    "missing_or_disabled_runtimes": 1,
    "legacy_context_slots": 1,
    "state_drift": 1
  },
  "expired_role_tokens": [
    {
      "role_slug": "string",
      "expires_at": "string"
    }
  ],
  "stale_runs": [
    {
      "run_id": "run-1",
      "role_slug": "string",
      "task_id": "task-1",
      "status": "string",
      "started_at": "string",
      "suspend_kind": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/system/reconcile/repair` — Repair Reconcile

- Operation ID: `repair_reconcile_api_v1_system_reconcile_repair_post`
- Tags: `system`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Human-authorized repair of one reconciliation category; writes audit.

``state_drift`` 修复需要推进生命周期图，因此使用 app 的 orchestrator；
该动作仍只对 human 开放，scheduler tick 不会自动调用。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `ReconcileRepairOut`

**Response example**

```json
{
  "action": "string",
  "changed": 1,
  "before": {
    "ok": true,
    "stale_hours": 1.0,
    "checked_at": "string",
    "counts": {
      "expired_role_tokens": 1,
      "stale_runs": 1,
      "stale_workflows": 1,
      "missing_or_disabled_runtimes": 1,
      "legacy_context_slots": 1,
      "state_drift": 1
    },
    "expired_role_tokens": [
      {
        "role_slug": "string",
        "expires_at": "string"
      }
    ],
    "stale_runs": [
      {
        "run_id": "run-1",
        "role_slug": "string",
        "task_id": "task-1",
        "status": "string",
        "started_at": "string",
        "suspend_kind": "string"
      }
    ]
  },
  "after": {
    "ok": true,
    "stale_hours": 1.0,
    "checked_at": "string",
    "counts": {
      "expired_role_tokens": 1,
      "stale_runs": 1,
      "stale_workflows": 1,
      "missing_or_disabled_runtimes": 1,
      "legacy_context_slots": 1,
      "state_drift": 1
    },
    "expired_role_tokens": [
      {
        "role_slug": "string",
        "expires_at": "string"
      }
    ],
    "stale_runs": [
      {
        "run_id": "run-1",
        "role_slug": "string",
        "task_id": "task-1",
        "status": "string",
        "started_at": "string",
        "suspend_kind": "string"
      }
    ]
  }
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
