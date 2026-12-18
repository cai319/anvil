<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Evidence Release（验收证据） (`evidence-release`)

[← API reference index](../api-reference.md)

候选版本登记、验收证据记录、发布与放行校验；Acceptance Evidence 由引擎记录并绑定候选版本/获批修订/验收规则，验证者须独立于执行者，交付件变化使旧证据失效。

- Operations: 9

## Operations

### `GET /api/v1/workflows/{wid}/candidates` — List Candidates

- Operation ID: `list_candidates_api_v1_workflows__wid__candidates_get`
- Tags: `evidence-release`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `slice_id` | query | no | `string \| null` | - |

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

### `POST /api/v1/workflows/{wid}/candidates` — Register Candidate

- Operation ID: `register_candidate_api_v1_workflows__wid__candidates_post`
- Tags: `evidence-release`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Register an immutable candidate reference for a workflow/slice.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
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

### `GET /api/v1/workflows/{wid}/evidence` — Get Evidence

- Operation ID: `get_evidence_api_v1_workflows__wid__evidence_get`
- Tags: `evidence-release`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

Agent Evidence and Acceptance Evidence are returned as separate lists.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `slice_id` | query | no | `string \| null` | - |
| `include_invalidated` | query | no | `boolean` | - |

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

### `POST /api/v1/workflows/{wid}/evidence/acceptance` — Record Acceptance Evidence

- Operation ID: `record_acceptance_evidence_api_v1_workflows__wid__evidence_acceptance_post`
- Tags: `evidence-release`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Engine-only Acceptance Evidence; agents cannot record a pass.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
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

### `POST /api/v1/workflows/{wid}/evidence/agent` — Record Agent Evidence

- Operation ID: `record_agent_evidence_api_v1_workflows__wid__evidence_agent_post`
- Tags: `evidence-release`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Submit Agent Evidence: input only, never a gate result.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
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

### `GET /api/v1/workflows/{wid}/releases` — List Releases

- Operation ID: `list_releases_api_v1_workflows__wid__releases_get`
- Tags: `evidence-release`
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

### `POST /api/v1/workflows/{wid}/releases` — Release Candidate

- Operation ID: `release_candidate_api_v1_workflows__wid__releases_post`
- Tags: `evidence-release`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Human-gated release transaction: candidate = revision = rules = evidence.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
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

### `GET /api/v1/workflows/{wid}/releases/{release_id}` — Get Release

- Operation ID: `get_release_api_v1_workflows__wid__releases__release_id__get`
- Tags: `evidence-release`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `release_id` | path | yes | `string` | - |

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

### `POST /api/v1/workflows/{wid}/releases/{release_id}/verify` — Verify Release

- Operation ID: `verify_release_api_v1_workflows__wid__releases__release_id__verify_post`
- Tags: `evidence-release`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Re-check the released target is still the accepted candidate/revision.

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `wid` | path | yes | `string` | - |
| `release_id` | path | yes | `string` | - |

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
