<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Sandbox（执行沙箱） (`sandbox`)

[← API reference index](../api-reference.md)

执行沙箱状态与自检端点；仅人类 token 可用。

- Operations: 3

## State transitions

### sandbox_job

沙箱作业状态（PoC 与 check job 共用）。

- Vocabulary: `SANDBOX_JOB_STATUSES`
- States: `queued`, `waiting_approval`, `running`, `succeeded`, `failed`, `canceled`, `rejected`

| From | To | Trigger |
|---|---|---|
| `queued` | `waiting_approval` | requires human approval |
| `waiting_approval` | `running` | human approves |
| `waiting_approval` | `rejected` | human rejects |
| `queued` | `running` | worker claims |
| `running` | `succeeded` | job exits 0 |
| `running` | `failed` | job fails |
| `queued` | `canceled` | cancel requested |
| `running` | `canceled` | cancel requested |

## Operations

### `POST /api/v1/sandbox/provision` — Sandbox Provision

- Operation ID: `sandbox_provision_api_v1_sandbox_provision_post`
- Tags: `sandbox`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Windows WSL 兼容入口；wsl_direct 为 no-op，仍要求 consent。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `SandboxProvisionOut`

**Response example**

```json
{
  "ok": true,
  "distro": "string",
  "returncode": 1,
  "log": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/sandbox/self-check` — Sandbox Self Check

- Operation ID: `sandbox_self_check_api_v1_sandbox_self_check_post`
- Tags: `sandbox`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

真实金丝雀；``{"force": true}`` 忽略缓存重跑。

``?async=true`` / ``Prefer: respond-async`` 快速返回 job handle。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `SandboxSelfCheckOut`

**Response example**

```json
{
  "ok": true,
  "checks": {},
  "warnings": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/sandbox/status` — Sandbox Status

- Operation ID: `sandbox_status_api_v1_sandbox_status_get`
- Tags: `sandbox`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SandboxStatusOut`

**Response example**

```json
{
  "mode": "string",
  "enabled": true,
  "standard": {},
  "strict": {},
  "substrates": {},
  "warnings": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
