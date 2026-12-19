<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Events（实时事件流） (`events`)

[← API reference index](../api-reference.md)

SSE 实时事件订阅与连接状态；流式端点不使用 JSON 响应。

- Operations: 2

## Operations

### `GET /api/v1/events` — Events

- Operation ID: `events_api_v1_events_get`
- Tags: `events`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `token` | query | no | `string \| null` | SSE-only query token |

#### Request

No request body.

#### Response

Success status: `200`, content type `text/event-stream`, schema `string`

**Response example**

```json
"text response"
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/events/stats` — Events Stats

- Operation ID: `events_stats_api_v1_events_stats_get`
- Tags: `events`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

SSE 背压指标；与事件流一致仅对人类 UI 可见。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `EventsStatsOut`

**Response example**

```json
{
  "subscribers": 1,
  "queue_depth": 1,
  "capacity": 1,
  "dropped": 1,
  "coalesced": 1,
  "published": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
