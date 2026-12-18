<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Workspaces（工作空间） (`workspaces`)

[← API reference index](../api-reference.md)

任务工作空间文件、知识条目与冲突解决。

- Operations: 24

## Operations

### `GET /api/v1/workspaces` — List Workspaces

- Operation ID: `list_workspaces_api_v1_workspaces_get`
- Tags: `workspaces`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ChannelOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "name": "Example",
    "repo": "string",
    "description": "string",
    "knowledge_repo": "string",
    "member_count": 1,
    "task_count": 1,
    "created_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workspaces` — Create Workspace

- Operation ID: `create_workspace_api_v1_workspaces_post`
- Tags: `workspaces`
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

Success status: `201`, content type `application/json`, schema `ChannelOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "repo": "string",
  "description": "string",
  "knowledge_repo": "string",
  "member_count": 1,
  "task_count": 1,
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workspaces/{ws_id}` — Get Workspace

- Operation ID: `get_workspace_api_v1_workspaces__ws_id__get`
- Tags: `workspaces`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ChannelOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "repo": "string",
  "description": "string",
  "knowledge_repo": "string",
  "member_count": 1,
  "task_count": 1,
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PATCH /api/v1/workspaces/{ws_id}` — Update Workspace

- Operation ID: `update_workspace_api_v1_workspaces__ws_id__patch`
- Tags: `workspaces`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `ChannelOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "repo": "string",
  "description": "string",
  "knowledge_repo": "string",
  "member_count": 1,
  "task_count": 1,
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/workspaces/{ws_id}` — Delete Workspace

- Operation ID: `delete_workspace_api_v1_workspaces__ws_id__delete`
- Tags: `workspaces`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workspaces/{ws_id}/diff` — Workspace Diff

- Operation ID: `workspace_diff_api_v1_workspaces__ws_id__diff_get`
- Tags: `workspaces`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkspaceDiffOut`

**Response example**

```json
{
  "id": "item-1",
  "changes": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workspaces/{ws_id}/knowledge` — List Workspace Knowledge

- Operation ID: `list_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_get`
- Tags: `workspaces`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |
| `status` | query | no | `string \| null` | - |
| `kind` | query | no | `string \| null` | - |
| `sort` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkspaceKnowledgeOut[]`

**Response example**

```json
[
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
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workspaces/{ws_id}/knowledge` — Create Workspace Knowledge

- Operation ID: `create_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_post`
- Tags: `workspaces`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `WorkspaceKnowledgeOut`

**Response example**

```json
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
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workspaces/{ws_id}/knowledge/harvest` — Harvest Workspace Knowledge

- Operation ID: `harvest_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_harvest_post`
- Tags: `workspaces`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `HarvestOut`

**Response example**

```json
{
  "cards": [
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
  "created": 1,
  "skipped": 1
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workspaces/{ws_id}/knowledge/review` — Review Workspace Knowledge

- Operation ID: `review_workspace_knowledge_api_v1_workspaces__ws_id__knowledge_review_get`
- Tags: `workspaces`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkspaceKnowledgeReviewOut`

**Response example**

```json
{
  "cards": [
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
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PATCH /api/v1/workspaces/{ws_id}/knowledge/{kid}` — Update Workspace Knowledge

- Operation ID: `update_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__patch`
- Tags: `workspaces`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |
| `kid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkspaceKnowledgeOut`

**Response example**

```json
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
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/workspaces/{ws_id}/knowledge/{kid}` — Delete Workspace Knowledge

- Operation ID: `delete_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__delete`
- Tags: `workspaces`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |
| `kid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workspaces/{ws_id}/knowledge/{kid}/approve` — Approve Workspace Knowledge

- Operation ID: `approve_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__approve_post`
- Tags: `workspaces`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |
| `kid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkspaceKnowledgeOut`

**Response example**

```json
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
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workspaces/{ws_id}/knowledge/{kid}/reject` — Reject Workspace Knowledge

- Operation ID: `reject_workspace_knowledge_api_v1_workspaces__ws_id__knowledge__kid__reject_post`
- Tags: `workspaces`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |
| `kid` | path | yes | `string` | - |

#### Request

Request body: **optional**, content type `application/json`, schema `object | null`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkspaceKnowledgeOut`

**Response example**

```json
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
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workspaces/{ws_id}/knowledge/{kid}/resolve-conflicts` — Resolve Workspace Knowledge Conflicts

- Operation ID: `resolve_workspace_knowledge_conflicts_api_v1_workspaces__ws_id__knowledge__kid__resolve_conflicts_post`
- Tags: `workspaces`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |
| `kid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkspaceKnowledgeOut`

**Response example**

```json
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
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workspaces/{ws_id}/members` — List Members

- Operation ID: `list_members_api_v1_workspaces__ws_id__members_get`
- Tags: `workspaces`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `MemberOut[]`

**Response example**

```json
[
  {
    "workspace_id": "workspace-1",
    "role_slug": "string",
    "access": "string",
    "joined_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workspaces/{ws_id}/members` — Add Member

- Operation ID: `add_member_api_v1_workspaces__ws_id__members_post`
- Tags: `workspaces`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `MemberOut[]`

**Response example**

```json
[
  {
    "workspace_id": "workspace-1",
    "role_slug": "string",
    "access": "string",
    "joined_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PATCH /api/v1/workspaces/{ws_id}/members/{role_slug}` — Update Member

- Operation ID: `update_member_api_v1_workspaces__ws_id__members__role_slug__patch`
- Tags: `workspaces`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |
| `role_slug` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `MemberOut[]`

**Response example**

```json
[
  {
    "workspace_id": "workspace-1",
    "role_slug": "string",
    "access": "string",
    "joined_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/workspaces/{ws_id}/members/{role_slug}` — Remove Member

- Operation ID: `remove_member_api_v1_workspaces__ws_id__members__role_slug__delete`
- Tags: `workspaces`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |
| `role_slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workspaces/{ws_id}/merge` — Merge Workspace

- Operation ID: `merge_workspace_api_v1_workspaces__ws_id__merge_post`
- Tags: `workspaces`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

手动合并分支（design §10）：先做越界校验，再 `git merge --no-ff`。

body: {branch, base_branch?}；越界文件直接 409，不做部分合并。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkspaceMergeOut`

**Response example**

```json
{
  "workspace": "string",
  "base_branch": "string",
  "branch": "string",
  "merged": true,
  "message": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workspaces/{ws_id}/participants` — List Participants

- Operation ID: `list_participants_api_v1_workspaces__ws_id__participants_get`
- Tags: `workspaces`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `ParticipantOut[]`

**Response example**

```json
[
  {
    "workspace_id": "workspace-1",
    "role_slug": "string",
    "joined_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workspaces/{ws_id}/participants` — Add Participant

- Operation ID: `add_participant_api_v1_workspaces__ws_id__participants_post`
- Tags: `workspaces`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `ParticipantOut[]`

**Response example**

```json
[
  {
    "workspace_id": "workspace-1",
    "role_slug": "string",
    "joined_at": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/workspaces/{ws_id}/participants/{role_slug}` — Remove Participant

- Operation ID: `remove_participant_api_v1_workspaces__ws_id__participants__role_slug__delete`
- Tags: `workspaces`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |
| `role_slug` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workspaces/{ws_id}/tree` — Workspace Tree

- Operation ID: `workspace_tree_api_v1_workspaces__ws_id__tree_get`
- Tags: `workspaces`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `ws_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkspaceTreeOut`

**Response example**

```json
{
  "id": "item-1",
  "root": "string",
  "files": [
    "string"
  ],
  "status": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
