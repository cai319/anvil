<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Features（功能开关） (`features`)

[← API reference index](../api-reference.md)

运行时功能开关的读取、切换与恢复默认；默认值来自环境配置。

- Operations: 4

## Operations

### `GET /api/v1/features` — List Feature Flags

- Operation ID: `list_feature_flags_api_v1_features_get`
- Tags: `features`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FeatureFlagsOut`

**Response example**

```json
{
  "flags": [
    {
      "key": "string",
      "title": "Example",
      "summary": "string",
      "description": "string",
      "category": "string",
      "config_attr": "string",
      "value": true,
      "default": true,
      "overridden": true
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/features` — Update Feature Group

- Operation ID: `update_feature_group_api_v1_features_put`
- Tags: `features`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `FlagGroupUpdate`

**Request example**

```json
{
  "value": true,
  "keys": [
    "string"
  ]
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FeatureFlagsOut`

**Response example**

```json
{
  "flags": [
    {
      "key": "string",
      "title": "Example",
      "summary": "string",
      "description": "string",
      "category": "string",
      "config_attr": "string",
      "value": true,
      "default": true,
      "overridden": true
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/features/{key}` — Update Feature Flag

- Operation ID: `update_feature_flag_api_v1_features__key__put`
- Tags: `features`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `key` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `FlagUpdate`

**Request example**

```json
{
  "value": true
}
```

#### Response

Success status: `200`, content type `application/json`, schema `FeatureFlagOut`

**Response example**

```json
{
  "key": "string",
  "title": "Example",
  "summary": "string",
  "description": "string",
  "category": "string",
  "config_attr": "string",
  "value": true,
  "default": true,
  "overridden": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/features/{key}` — Reset Feature Flag

- Operation ID: `reset_feature_flag_api_v1_features__key__delete`
- Tags: `features`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `key` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `FeatureFlagOut`

**Response example**

```json
{
  "key": "string",
  "title": "Example",
  "summary": "string",
  "description": "string",
  "category": "string",
  "config_attr": "string",
  "value": true,
  "default": true,
  "overridden": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
