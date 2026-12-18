<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Runtime Proposals（运行时提案） (`runtime-proposals`)

[← API reference index](../api-reference.md)

运行时问题提案的创建、证据追加、流转与导出。

- Operations: 7

## Operations

### `GET /api/v1/runtime-proposals` — List Proposals

- Operation ID: `list_proposals_api_v1_runtime_proposals_get`
- Tags: `runtime-proposals`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `status` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeProposalsOut`

**Response example**

```json
{
  "items": [
    {
      "id": "item-1",
      "component_type": "string",
      "component_key": "string",
      "runtime_id": "runtime-1",
      "title": "Example",
      "severity": "string",
      "status": "string",
      "summary": "string",
      "created_at": "string",
      "updated_at": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/runtime-proposals` — Create Proposal

- Operation ID: `create_proposal_api_v1_runtime_proposals_post`
- Tags: `runtime-proposals`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `anvil__api__runtime_proposals__ProposalIn`

**Request example**

```json
{
  "component_type": "string",
  "component_key": "string",
  "title": "Example",
  "summary": "string",
  "proposed_change_md": "string",
  "severity": "string"
}
```

#### Response

Success status: `201`, content type `application/json`, schema `RuntimeProposalOut`

**Response example**

```json
{
  "id": "item-1",
  "component_type": "string",
  "component_key": "string",
  "runtime_id": "runtime-1",
  "title": "Example",
  "severity": "string",
  "status": "string",
  "summary": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runtime-proposals/{proposal_id}` — Get Proposal

- Operation ID: `get_proposal_api_v1_runtime_proposals__proposal_id__get`
- Tags: `runtime-proposals`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `proposal_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeProposalOut`

**Response example**

```json
{
  "id": "item-1",
  "component_type": "string",
  "component_key": "string",
  "runtime_id": "runtime-1",
  "title": "Example",
  "severity": "string",
  "status": "string",
  "summary": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/runtime-proposals/{proposal_id}/evidence` — Add Evidence

- Operation ID: `add_evidence_api_v1_runtime_proposals__proposal_id__evidence_post`
- Tags: `runtime-proposals`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `proposal_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `EvidenceIn`

**Request example**

```json
{
  "evidence": {}
}
```

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeProposalOut`

**Response example**

```json
{
  "id": "item-1",
  "component_type": "string",
  "component_key": "string",
  "runtime_id": "runtime-1",
  "title": "Example",
  "severity": "string",
  "status": "string",
  "summary": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/runtime-proposals/{proposal_id}/export` — Export

- Operation ID: `export_api_v1_runtime_proposals__proposal_id__export_post`
- Tags: `runtime-proposals`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `proposal_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeProposalExportOut`

**Response example**

```json
{
  "id": "item-1",
  "path": "example.txt"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/runtime-proposals/{proposal_id}/markdown` — Get Markdown

- Operation ID: `get_markdown_api_v1_runtime_proposals__proposal_id__markdown_get`
- Tags: `runtime-proposals`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `proposal_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeProposalMarkdownOut`

**Response example**

```json
{
  "id": "item-1",
  "content": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/runtime-proposals/{proposal_id}/transition` — Transition

- Operation ID: `transition_api_v1_runtime_proposals__proposal_id__transition_post`
- Tags: `runtime-proposals`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `proposal_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `TransitionIn`

**Request example**

```json
{
  "status": "string",
  "note": "string"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `RuntimeProposalOut`

**Response example**

```json
{
  "id": "item-1",
  "component_type": "string",
  "component_key": "string",
  "runtime_id": "runtime-1",
  "title": "Example",
  "severity": "string",
  "status": "string",
  "summary": "string",
  "created_at": "string",
  "updated_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
