<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Actions（动作卡） (`actions`)

[← API reference index](../api-reference.md)

可操作动作卡片的审批、驳回与查询；动作完成后推进对应对象状态。

- Operations: 4

## Operations

### `GET /api/v1/action-cards` — List Actions

- Operation ID: `list_actions_api_v1_action_cards_get`
- Tags: `actions`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `status` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ActionCardOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "task_id": "task-1",
    "role_slug": "string",
    "kind": "string",
    "status": "string",
    "payload": {}
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/action-cards` — Create Action

- Operation ID: `create_action_api_v1_action_cards_post`
- Tags: `actions`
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

Success status: `201`, content type `application/json`, schema `ActionCardOut`

**Response example**

```json
{
  "id": "item-1",
  "task_id": "task-1",
  "role_slug": "string",
  "kind": "string",
  "status": "string",
  "payload": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/action-cards/{cid}/approve` — Approve Action

- Operation ID: `approve_action_api_v1_action_cards__cid__approve_post`
- Tags: `actions`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `cid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ActionCardOut`

**Response example**

```json
{
  "id": "item-1",
  "task_id": "task-1",
  "role_slug": "string",
  "kind": "string",
  "status": "string",
  "payload": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |

### `POST /api/v1/action-cards/{cid}/reject` — Reject Action

- Operation ID: `reject_action_api_v1_action_cards__cid__reject_post`
- Tags: `actions`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `cid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ActionCardOut`

**Response example**

```json
{
  "id": "item-1",
  "task_id": "task-1",
  "role_slug": "string",
  "kind": "string",
  "status": "string",
  "payload": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；FastAPI 校验错误使用 `HTTPValidationError`。 |
