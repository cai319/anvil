<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# RSI（角色演化） (`rsi`)

[← API reference index](../api-reference.md)

角色复盘、候选晋级/拒绝、评估状态与基线回填。

- Operations: 31

## Operations

### `POST /api/v1/roles/import` — Import Role

- Operation ID: `import_role_api_v1_roles_import_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `multipart/form-data`, schema `Body_import_role_api_v1_roles_import_post`

**Request example**

```json
{
  "file": "example.txt",
  "mode": "string",
  "slug": "example-slug",
  "allow_charter_change": true
}
```

#### Response

Success status: `200`, content type `application/json`, schema `RoleImportOut`

**Response example**

```json
{
  "slug": "example-slug",
  "created": true,
  "mode": "string",
  "version": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/import/preview` — Import Preview

- Operation ID: `import_preview_api_v1_roles_import_preview_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `multipart/form-data`, schema `Body_import_preview_api_v1_roles_import_preview_post`

**Request example**

```json
{
  "file": "example.txt"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `RoleImportPreviewOut`

**Response example**

```json
{
  "slug": "example-slug",
  "display_name": "string",
  "version": 1,
  "conflicts": [
    "string"
  ],
  "charter_change": true,
  "files": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/publish` — Publish Status

- Operation ID: `publish_status_api_v1_roles__slug__publish_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RolePublishStatusOut`

**Response example**

```json
{
  "role": "string",
  "active_evolution": 1,
  "published": "string",
  "draft": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/{slug}/publish` — Publish Role

- Operation ID: `publish_role_api_v1_roles__slug__publish_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `RolePublishOut`

**Response example**

```json
{
  "role": "string",
  "version": 1,
  "manifest_digest": "string",
  "previous_version": 1,
  "created": true,
  "published_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/roles/{slug}/rsi` — Set Role Rsi

- Operation ID: `set_role_rsi_api_v1_roles__slug__rsi_put`
- Tags: `rsi`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `RoleRsiIn`

**Request example**

```json
{
  "enabled": true
}
```

#### Response

Success status: `200`, content type `application/json`, schema `RoleRsiOut`

**Response example**

```json
{
  "slug": "example-slug",
  "rsi": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/{slug}/versions/baseline` — Ensure Baseline

- Operation ID: `ensure_baseline_api_v1_roles__slug__versions_baseline_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleBaselineOut`

**Response example**

```json
{
  "slug": "example-slug",
  "version": 1,
  "created": true,
  "changed": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/{slug}/versions/dedupe-config` — Dedupe Config Versions

- Operation ID: `dedupe_config_versions_api_v1_roles__slug__versions_dedupe_config_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `dry_run` | query | no | `boolean` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleDedupeOut`

**Response example**

```json
{
  "slug": "example-slug",
  "dry_run": true,
  "deleted": [
    "string"
  ],
  "kept": [
    "string"
  ],
  "skipped": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/versions/duplicates` — Versions Duplicates

- Operation ID: `versions_duplicates_api_v1_roles__slug__versions_duplicates_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `kind` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleVersionDuplicatesOut`

**Response example**

```json
{
  "slug": "example-slug",
  "groups": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/{slug}/versions/gc` — Snapshot Gc

- Operation ID: `snapshot_gc_api_v1_roles__slug__versions_gc_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Reclaim unreferenced published snapshots (human, explicit only).

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `GcIn | null`

**Request example**

```json
"string"
```

#### Response

Success status: `200`, content type `application/json`, schema `RoleGcOut`

**Response example**

```json
{
  "role": "string",
  "dry_run": true,
  "retention_days": 1,
  "limit": 1,
  "deleted": [
    "string"
  ],
  "skipped": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/{slug}/versions/purge` — Versions Purge

- Operation ID: `versions_purge_api_v1_roles__slug__versions_purge_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `PurgeIn`

**Request example**

```json
{
  "versions": [
    1
  ],
  "dry_run": true
}
```

#### Response

Success status: `200`, content type `application/json`, schema `RolePurgeOut`

**Response example**

```json
{
  "slug": "example-slug",
  "dry_run": true,
  "purged": [
    "string"
  ],
  "blocked": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/versions/summary` — Versions Summary

- Operation ID: `versions_summary_api_v1_roles__slug__versions_summary_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleVersionSummaryOut`

**Response example**

```json
{
  "slug": "example-slug",
  "role": "string",
  "total": 1,
  "by_kind": {},
  "by_status": {},
  "latest": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/versions/{version}/diff` — Version Diff

- Operation ID: `version_diff_api_v1_roles__slug__versions__version__diff_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `version` | path | yes | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleVersionDiffOut`

**Response example**

```json
{
  "slug": "example-slug",
  "from_version": 1,
  "to_version": 1,
  "changes": [
    "string"
  ],
  "charter_changed": true,
  "blocking": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/versions/{version}/export` — Export Version

- Operation ID: `export_version_api_v1_roles__slug__versions__version__export_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `version` | path | yes | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/zip`, schema `string`

**Response example**

```json
"<binary>"
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/versions/{version}/performance` — Version Performance

- Operation ID: `version_performance_api_v1_roles__slug__versions__version__performance_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `version` | path | yes | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RolePerformanceOut`

**Response example**

```json
{
  "slug": "example-slug",
  "version": 1,
  "runs": 1,
  "success_rate": 1.0,
  "metrics": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/{slug}/versions/{version}/restore-config` — Restore Config

- Operation ID: `restore_config_api_v1_roles__slug__versions__version__restore_config_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `version` | path | yes | `integer` | - |
| `dry_run` | query | no | `boolean` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleRestoreConfigOut`

**Response example**

```json
{
  "slug": "example-slug",
  "version": 1,
  "dry_run": true,
  "restored": {},
  "changed": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/roles/{slug}/versions/{version}/switch` — Switch Version

- Operation ID: `switch_version_api_v1_roles__slug__versions__version__switch_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `version` | path | yes | `integer` | - |
| `restore_charter` | query | no | `boolean` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleSwitchOut`

**Response example**

```json
{
  "slug": "example-slug",
  "version": 1,
  "previous_version": 1,
  "switched": true,
  "charter_restored": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/roles/{slug}/working-set` — Get Working Set

- Operation ID: `get_working_set_api_v1_roles__slug__working_set_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RoleWorkingSetOut`

**Response example**

```json
{
  "slug": "example-slug",
  "hash": "string",
  "files": [
    "string"
  ],
  "size_bytes": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/rsi/candidates` — List Candidates

- Operation ID: `list_candidates_api_v1_rsi_candidates_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `role` | query | no | `string \| null` | - |
| `status` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RsiCandidatesOut`

**Response example**

```json
{
  "items": [
    {
      "id": "item-1",
      "role_slug": "string",
      "kind": "string",
      "status": "string",
      "content_md": "string",
      "portrait_refs": [
        "string"
      ]
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/rsi/candidates/{candidate_id}/approve` — Approve Candidate

- Operation ID: `approve_candidate_api_v1_rsi_candidates__candidate_id__approve_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `candidate_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RsiApproveOut`

**Response example**

```json
{
  "candidate_id": "candidate-1",
  "version": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/rsi/candidates/{candidate_id}/reject` — Reject Candidate

- Operation ID: `reject_candidate_api_v1_rsi_candidates__candidate_id__reject_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `candidate_id` | path | yes | `string` | - |
| `note` | query | no | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RsiCandidateOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "kind": "string",
  "status": "string",
  "content_md": "string",
  "portrait_refs": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/rsi/evaluations/{run_id}` — Get Evaluation

- Operation ID: `get_evaluation_api_v1_rsi_evaluations__run_id__get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `run_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `EvaluationOut`

**Response example**

```json
{
  "id": "item-1",
  "role_slug": "string",
  "suite_id": "suite-1",
  "status": "string",
  "candidate_version": 1,
  "baseline_version": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/rsi/roles/{slug}/backfill` — Rsi Backfill

- Operation ID: `rsi_backfill_api_v1_rsi_roles__slug__backfill_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Replay valid reflection artifacts from previously failed runs.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RsiBackfillOut`

**Response example**

```json
{
  "items": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/rsi/roles/{slug}/evaluations` — List Evaluations

- Operation ID: `list_evaluations_api_v1_rsi_roles__slug__evaluations_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `EvaluationsOut`

**Response example**

```json
{
  "items": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/rsi/roles/{slug}/evaluations` — Enqueue Evaluation

- Operation ID: `enqueue_evaluation_api_v1_rsi_roles__slug__evaluations_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `EvalIn`

**Request example**

```json
{
  "suite_id": "suite-1",
  "candidate_id": "candidate-1",
  "candidate_version": 1,
  "baseline_version": 1,
  "noise_floor": 1.0,
  "minimum_effect": 1.0
}
```

#### Response

Success status: `200`, content type `application/json`, schema `EvaluationEnqueueOut`

**Response example**

```json
{
  "run_id": "run-1",
  "status": "string",
  "candidate_version": 1,
  "baseline_version": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/rsi/roles/{slug}/observations` — Observations

- Operation ID: `observations_api_v1_rsi_roles__slug__observations_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RsiObservationsOut`

**Response example**

```json
{
  "items": [
    {}
  ],
  "count": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/rsi/roles/{slug}/retro` — Retro

- Operation ID: `retro_api_v1_rsi_roles__slug__retro_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `RetroIn`

**Request example**

```json
{
  "task_id": "task-1",
  "content": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `RetroOut`

**Response example**

```json
{
  "event_id": "event-1",
  "role": "string",
  "task_id": "task-1"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/rsi/roles/{slug}/status` — Rsi Status

- Operation ID: `rsi_status_api_v1_rsi_roles__slug__status_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

RSI health: last reflection cycles, outcomes, errors, next due.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RsiStatusOut`

**Response example**

```json
{
  "role": "string",
  "enabled": true,
  "role_enabled": true,
  "health": "string",
  "counts": {},
  "latest_ingest": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/rsi/roles/{slug}/trigger` — Trigger

- Operation ID: `trigger_api_v1_rsi_roles__slug__trigger_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RsiTriggerOut`

**Response example**

```json
{
  "due": true,
  "reasons": [
    "string"
  ],
  "observations": 1,
  "cooldown_until": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/rsi/suite/freeze` — Freeze Suite

- Operation ID: `freeze_suite_api_v1_rsi_suite_freeze_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `suite_id` | query | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SuiteFreezeOut`

**Response example**

```json
{
  "suite_id": "suite-1",
  "digest": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/rsi/suite/items` — Add Suite Item

- Operation ID: `add_suite_item_api_v1_rsi_suite_items_post`
- Tags: `rsi`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `suite_id` | query | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `SuiteItemOut`

**Response example**

```json
{
  "suite_id": "suite-1",
  "item_id": "item-1"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/rsi/suite/status` — Suite Status

- Operation ID: `suite_status_api_v1_rsi_suite_status_get`
- Tags: `rsi`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `SuiteStatusOut`

**Response example**

```json
{
  "suites": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
