<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Workflow Templates（工作流模板） (`workflow-templates`)

[← API reference index](../api-reference.md)

模板的增删改查、版本迁移与回滚。

- Operations: 19

## Operations

### `POST /api/v1/tasks/{task_id}/plan-seed` — Set Plan Seed

- Operation ID: `set_plan_seed_api_v1_tasks__task_id__plan_seed_post`
- Tags: `workflow-templates`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_id` | path | yes | `string` | - |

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

### `DELETE /api/v1/tasks/{task_id}/plan-seed` — Clear Plan Seed

- Operation ID: `clear_plan_seed_api_v1_tasks__task_id__plan_seed_delete`
- Tags: `workflow-templates`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_id` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/tasks/{task_id}/workflow/from-template` — Apply Template

- Operation ID: `apply_template_api_v1_tasks__task_id__workflow_from_template_post`
- Tags: `workflow-templates`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `task_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `TemplateApplyOut`

**Response example**

```json
{
  "workflow": "string",
  "applied": true,
  "template_id": "template-1",
  "version": 1,
  "task_id": "task-1",
  "participants_added": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflow-templates` — List Templates

- Operation ID: `list_templates_api_v1_workflow_templates_get`
- Tags: `workflow-templates`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `q` | query | no | `string \| null` | - |
| `status` | query | no | `string \| null` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowTemplateOut[]`

**Response example**

```json
[
  {
    "id": "item-1",
    "name": "Example",
    "description": "string",
    "tags": [
      "string"
    ],
    "use_mode": "string",
    "status": "string"
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflow-templates` — Create Template

- Operation ID: `create_template_api_v1_workflow_templates_post`
- Tags: `workflow-templates`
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

Success status: `201`, content type `application/json`, schema `WorkflowTemplateOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "description": "string",
  "tags": [
    "string"
  ],
  "use_mode": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflow-templates/import` — Import Template

- Operation ID: `import_template_api_v1_workflow_templates_import_post`
- Tags: `workflow-templates`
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

Success status: `201`, content type `application/json`, schema `WorkflowTemplateOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "description": "string",
  "tags": [
    "string"
  ],
  "use_mode": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflow-templates/import-sources` — Import Sources

- Operation ID: `import_sources_api_v1_workflow_templates_import_sources_get`
- Tags: `workflow-templates`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

No endpoint-specific parameters (global auth headers apply).

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TemplateImportSourcesOut`

**Response example**

```json
{
  "workflows": [
    {}
  ],
  "drafts": [
    {}
  ],
  "sops": [
    {
      "name": "Example",
      "steps": [
        "string"
      ]
    }
  ]
}
```

#### Errors

No documented error responses.

### `GET /api/v1/workflow-templates/{tid}` — Get Template

- Operation ID: `get_template_api_v1_workflow_templates__tid__get`
- Tags: `workflow-templates`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowTemplateOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "description": "string",
  "tags": [
    "string"
  ],
  "use_mode": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `DELETE /api/v1/workflow-templates/{tid}` — Delete Template

- Operation ID: `delete_template_api_v1_workflow_templates__tid__delete`
- Tags: `workflow-templates`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP DELETE 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

永久删除模板及全部版本；运行中引用会返回 409。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `204`

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflow-templates/{tid}/archive` — Archive

- Operation ID: `archive_api_v1_workflow_templates__tid__archive_post`
- Tags: `workflow-templates`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowTemplateOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "description": "string",
  "tags": [
    "string"
  ],
  "use_mode": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `PUT /api/v1/workflow-templates/{tid}/draft` — Save Draft

- Operation ID: `save_draft_api_v1_workflow_templates__tid__draft_put`
- Tags: `workflow-templates`
- **Idempotency**: **Idempotent (HTTP method)** — HTTP PUT 按 HTTP 语义幂等；重复调用最终状态一致（状态门禁可能返回 404/409）。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowTemplateOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "description": "string",
  "tags": [
    "string"
  ],
  "use_mode": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflow-templates/{tid}/duplicate` — Duplicate

- Operation ID: `duplicate_api_v1_workflow_templates__tid__duplicate_post`
- Tags: `workflow-templates`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `WorkflowTemplateOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "description": "string",
  "tags": [
    "string"
  ],
  "use_mode": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflow-templates/{tid}/migrate-v2` — Migrate V2

- Operation ID: `migrate_v2_api_v1_workflow_templates__tid__migrate_v2_post`
- Tags: `workflow-templates`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

显式把 v1 legacy 模板迁移为 v2 草稿（不自动迁移）。

迁移失败返回 409，已存储的 v1 定义与已发布版本保持不变。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowTemplateOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "description": "string",
  "tags": [
    "string"
  ],
  "use_mode": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflow-templates/{tid}/preview-apply` — Preview Apply

- Operation ID: `preview_apply_api_v1_workflow_templates__tid__preview_apply_post`
- Tags: `workflow-templates`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `TemplateApplyPreviewOut`

**Response example**

```json
{
  "template": {},
  "task": {},
  "issues": [
    {
      "severity": "string",
      "code": "string",
      "message": "string",
      "step_id": "step-1",
      "role": "string"
    }
  ],
  "definition": {},
  "meeple_role_binding": {
    "key": "string"
  },
  "task_roles": [
    "string"
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflow-templates/{tid}/publish` — Publish

- Operation ID: `publish_api_v1_workflow_templates__tid__publish_post`
- Tags: `workflow-templates`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowTemplateOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "description": "string",
  "tags": [
    "string"
  ],
  "use_mode": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflow-templates/{tid}/rollback` — Rollback

- Operation ID: `rollback_api_v1_workflow_templates__tid__rollback_post`
- Tags: `workflow-templates`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `WorkflowTemplateOut`

**Response example**

```json
{
  "id": "item-1",
  "name": "Example",
  "description": "string",
  "tags": [
    "string"
  ],
  "use_mode": "string",
  "status": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `POST /api/v1/workflow-templates/{tid}/validate` — Validate Template

- Operation ID: `validate_template_api_v1_workflow_templates__tid__validate_post`
- Tags: `workflow-templates`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `200`, content type `application/json`, schema `TemplateValidateOut`

**Response example**

```json
{
  "issues": [
    {
      "severity": "string",
      "code": "string",
      "message": "string",
      "step_id": "step-1",
      "role": "string"
    }
  ]
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflow-templates/{tid}/versions` — Versions

- Operation ID: `versions_api_v1_workflow_templates__tid__versions_get`
- Tags: `workflow-templates`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TemplateVersionOut[]`

**Response example**

```json
[
  {
    "version": 1,
    "state": "string",
    "revision": 1,
    "created_at": "string",
    "published_at": "string",
    "definition": {}
  }
]
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |

### `GET /api/v1/workflow-templates/{tid}/versions/{version}` — Get Version

- Operation ID: `get_version_api_v1_workflow_templates__tid__versions__version__get`
- Tags: `workflow-templates`
- **Idempotency**: **Safe / idempotent (HTTP readonly)** — HTTP GET 是只读安全请求，重复调用不改变状态。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `tid` | path | yes | `string` | - |
| `version` | path | yes | `integer` | - |

#### Request

No request body.

#### Response

Success status: `200`, content type `application/json`, schema `TemplateVersionOut`

**Response example**

```json
{
  "version": 1,
  "state": "string",
  "revision": 1,
  "created_at": "string",
  "published_at": "string",
  "definition": {}
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
