<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Knowledge Repos（主题知识库） (`knowledge-repos`)

[← API reference index](../api-reference.md)

主题知识库及知识卡片的增删改查、检索、审批与质量处理。

- Operations: 28

## Operations

### `GET /api/v1/knowledge/card/template` — Card Template

- Operation ID: `card_template_api_v1_knowledge_card_template_get`
- Tags: `knowledge-repos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `kind` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `CardTemplateOut`

**Response example**

```json
{
  "kind": "string",
  "fields": {},
  "required": [
    "string"
  ],
  "body_md": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/card/validate` — Card Validate

- Operation ID: `card_validate_api_v1_knowledge_card_validate_post`
- Tags: `knowledge-repos`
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

Success status: `200`, content type `application/json`, schema `CardValidateOut`

**Response example**

```json
{
  "ok": true,
  "errors": [
    "string"
  ],
  "warnings": [
    "string"
  ],
  "completeness": {},
  "quality": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/knowledge/cards` — List Knowledge Cards

- Operation ID: `list_knowledge_cards_api_v1_knowledge_cards_get`
- Tags: `knowledge-repos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `status` | query | no | `string \| null` | - |
| `kind` | query | no | `string \| null` | - |
| `workspace_id` | query | no | `string \| null` | - |
| `q` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |
| `offset` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkspaceKnowledgePageOut`

**Response example**

```json
{
  "items": [
    {
      "id": "item-1",
      "workspace_id": "workspace-1",
      "workspace_name": "string",
      "repo": "string",
      "repo_id": "repo-1",
      "kind": "convention",
      "authority": "normative",
      "title": "Example",
      "tldr": "string",
      "body_md": "string",
      "status": "draft",
      "origin": "human",
      "created_at": "string",
      "updated_at": "string"
    }
  ],
  "total": 1,
  "limit": 1,
  "offset": 1,
  "has_more": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/knowledge/quality/summary` — Knowledge Quality Summary

- Operation ID: `knowledge_quality_summary_api_v1_knowledge_quality_summary_get`
- Tags: `knowledge-repos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `repo` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `KnowledgeQualitySummaryOut`

**Response example**

```json
{
  "score": 1.0,
  "counts": {},
  "dimensions": {},
  "blocking": [
    "string"
  ],
  "warnings": [
    "string"
  ],
  "checked_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/knowledge/repo-cards` — Repo Card Queue

- Operation ID: `repo_card_queue_api_v1_knowledge_repo_cards_get`
- Tags: `knowledge-repos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

跨主题知识库的卡片队列（默认待审批，人工审核视图）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `status` | query | no | `string \| null` | - |
| `q` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RepoCardsOut`

**Response example**

```json
{
  "cards": [
    {
      "id": "item-1",
      "repo": "string",
      "repo_id": "repo-1",
      "kind": "string",
      "title": "Example",
      "tldr": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PATCH /api/v1/knowledge/repo-cards/{card_id}` — Repo Card Update

- Operation ID: `repo_card_update_api_v1_knowledge_repo_cards__card_id__patch`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

人工补全/编辑 proposed 主题卡；body 由 fields 重新渲染。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `card_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `KnowledgeCardOut`

**Response example**

```json
{
  "id": "item-1",
  "repo": "string",
  "repo_id": "repo-1",
  "kind": "string",
  "title": "Example",
  "tldr": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repo-cards/{card_id}/approve` — Repo Card Approve

- Operation ID: `repo_card_approve_api_v1_knowledge_repo_cards__card_id__approve_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `card_id` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `KnowledgeCardOut`

**Response example**

```json
{
  "id": "item-1",
  "repo": "string",
  "repo_id": "repo-1",
  "kind": "string",
  "title": "Example",
  "tldr": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repo-cards/{card_id}/clean` — Repo Card Clean

- Operation ID: `repo_card_clean_api_v1_knowledge_repo_cards__card_id__clean_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

人工按需 LLM 清洗：默认 dry-run；显式传 cleaned+false 才写回 proposed。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `card_id` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `CleanPreviewOut`

**Response example**

```json
{
  "card": "string",
  "dry_run": true,
  "cleaned": {},
  "changed": true,
  "quality": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repo-cards/{card_id}/feedback` — Repo Card Feedback

- Operation ID: `repo_card_feedback_api_v1_knowledge_repo_cards__card_id__feedback_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `card_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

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

### `POST /api/v1/knowledge/repo-cards/{card_id}/reject` — Repo Card Reject

- Operation ID: `repo_card_reject_api_v1_knowledge_repo_cards__card_id__reject_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `card_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `KnowledgeCardOut`

**Response example**

```json
{
  "id": "item-1",
  "repo": "string",
  "repo_id": "repo-1",
  "kind": "string",
  "title": "Example",
  "tldr": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repo-cards/{card_id}/review` — Repo Card Review

- Operation ID: `repo_card_review_api_v1_knowledge_repo_cards__card_id__review_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `card_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `ReviewActionOut`

**Response example**

```json
{
  "card": "string",
  "action": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repo-cards/{card_id}/to-channel` — Repo Card To Channel

- Operation ID: `repo_card_to_channel_api_v1_knowledge_repo_cards__card_id__to_channel_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `card_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `CardTransferOut`

**Response example**

```json
{
  "card": "string",
  "workspace_id": "workspace-1",
  "target": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repo-cards/{card_id}/to-shared` — Repo Card To Shared

- Operation ID: `repo_card_to_shared_api_v1_knowledge_repo_cards__card_id__to_shared_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `card_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `CardTransferOut`

**Response example**

```json
{
  "card": "string",
  "workspace_id": "workspace-1",
  "target": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/knowledge/repos` — Repo List

- Operation ID: `repo_list_api_v1_knowledge_repos_get`
- Tags: `knowledge-repos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RepoCatalogOut`

**Response example**

```json
{
  "repos": [
    {
      "repo": "string",
      "display_name": "string",
      "description": "string",
      "status": "string",
      "samples": {}
    }
  ],
  "generated_at": "string",
  "stats": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repos` — Repo Create

- Operation ID: `repo_create_api_v1_knowledge_repos_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

人工创建/登记一个主题知识库。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `TopicRepoOut`

**Response example**

```json
{
  "id": "item-1",
  "repo": "string",
  "display_name": "string",
  "description": "string",
  "status": "string",
  "locked": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repos/refresh` — Repo Refresh

- Operation ID: `repo_refresh_api_v1_knowledge_repos_refresh_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RepoRefreshOut`

**Response example**

```json
{
  "ok": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/knowledge/repos/stats` — Repo Stats

- Operation ID: `repo_stats_api_v1_knowledge_repos_stats_get`
- Tags: `knowledge-repos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RepoStatsOut`

**Response example**

```json
{
  "repos": 1,
  "bindings": 1,
  "themes": 1,
  "by_repo": [
    {}
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repos/suggest` — Repo Suggest

- Operation ID: `repo_suggest_api_v1_knowledge_repos_suggest_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

Request body: **required**, content type `application/json`, schema `SuggestIn`

**Request example**

```json
{
  "title": "Example",
  "description": "string",
  "tags": [
    "string"
  ],
  "repo": "string",
  "workspace_id": "workspace-1",
  "task_id": "task-1"
}
```

#### Response

Success status: `200`, content type `application/json`, schema `RepoSuggestOut`

**Response example**

```json
{
  "suggestions": [
    {}
  ],
  "repo": "string",
  "workspace_id": "workspace-1"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/knowledge/repos/{repo}` — Repo Profile

- Operation ID: `repo_profile_api_v1_knowledge_repos__repo__get`
- Tags: `knowledge-repos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `repo` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `RepoProfileOut`

**Response example**

```json
{
  "repo": "string",
  "display_name": "string",
  "description": "string",
  "status": "string",
  "samples": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/knowledge/repos/{repo}/cards` — Repo Cards

- Operation ID: `repo_cards_api_v1_knowledge_repos__repo__cards_get`
- Tags: `knowledge-repos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `repo` | path | yes | `string` | - |
| `status` | query | no | `string \| null` | - |
| `q` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `KnowledgeCardOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "repo": "string",
    "repo_id": "repo-1",
    "kind": "string",
    "title": "Example",
    "tldr": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repos/{repo}/cards` — Repo Card Create

- Operation ID: `repo_card_create_api_v1_knowledge_repos__repo__cards_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

Agent/human propose 一张主题知识卡；默认 proposed，人工 approve 后生效。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `repo` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `KnowledgeCardOut`

**Response example**

```json
{
  "id": "item-1",
  "repo": "string",
  "repo_id": "repo-1",
  "kind": "string",
  "title": "Example",
  "tldr": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repos/{repo}/lock` — Repo Lock

- Operation ID: `repo_lock_api_v1_knowledge_repos__repo__lock_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `repo` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `TopicRepoOut`

**Response example**

```json
{
  "id": "item-1",
  "repo": "string",
  "display_name": "string",
  "description": "string",
  "status": "string",
  "locked": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repos/{repo}/merge` — Repo Merge

- Operation ID: `repo_merge_api_v1_knowledge_repos__repo__merge_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `repo` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `TopicRepoOut`

**Response example**

```json
{
  "id": "item-1",
  "repo": "string",
  "display_name": "string",
  "description": "string",
  "status": "string",
  "locked": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/knowledge/repos/{repo}/rename` — Repo Rename

- Operation ID: `repo_rename_api_v1_knowledge_repos__repo__rename_post`
- Tags: `knowledge-repos`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `repo` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `TopicRepoOut`

**Response example**

```json
{
  "id": "item-1",
  "repo": "string",
  "display_name": "string",
  "description": "string",
  "status": "string",
  "locked": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/knowledge/review-candidates` — Knowledge Review Candidates

- Operation ID: `knowledge_review_candidates_api_v1_knowledge_review_candidates_get`
- Tags: `knowledge-repos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `repo` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ReviewCandidatesOut`

**Response example**

```json
{
  "cards": [
    {
      "id": "item-1",
      "repo": "string",
      "repo_id": "repo-1",
      "kind": "string",
      "title": "Example",
      "tldr": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/knowledge/stats` — Knowledge Library Stats

- Operation ID: `knowledge_library_stats_api_v1_knowledge_stats_get`
- Tags: `knowledge-repos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `KnowledgeLibraryStatsOut`

**Response example**

```json
{
  "totals": {},
  "workspaces": [
    {}
  ],
  "by_kind": {},
  "by_status": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/knowledge/task-cards` — List Task Knowledge Cards

- Operation ID: `list_task_knowledge_cards_api_v1_knowledge_task_cards_get`
- Tags: `knowledge-repos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `status` | query | no | `string \| null` | - |
| `workspace_id` | query | no | `string \| null` | - |
| `q` | query | no | `string \| null` | - |
| `limit` | query | no | `integer` | - |
| `offset` | query | no | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TaskKnowledgePageOut`

**Response example**

```json
{
  "items": [
    {
      "id": "item-1",
      "task_id": "task-1",
      "task_title": "string",
      "task_status": "string",
      "workspace_id": "workspace-1",
      "workspace_name": "string",
      "origin": "task",
      "kind": "convention",
      "title": "Example",
      "tldr": "string",
      "body_md": "string",
      "status": "active",
      "created_at": "string",
      "updated_at": "string"
    }
  ],
  "total": 1,
  "limit": 1,
  "offset": 1,
  "has_more": true
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/knowledge/topic-repos` — Topic Repo List

- Operation ID: `topic_repo_list_api_v1_knowledge_topic_repos_get`
- Tags: `knowledge-repos`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

主题知识库注册表 + 卡片/待审/绑定任务计数（管理页）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `status` | query | no | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TopicReposOut`

**Response example**

```json
{
  "repos": [
    {
      "id": "item-1",
      "repo": "string",
      "display_name": "string",
      "description": "string",
      "status": "string",
      "locked": true
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
