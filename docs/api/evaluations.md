<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Evaluations（执行评分） (`evaluations`)

[← API reference index](../api-reference.md)

角色执行评分的只读查询与可选人工校准注释。

- Operations: 1

## Operations

### `POST /api/v1/evaluations/{evaluation_id}/annotations` — Create Evaluation Annotation

- Operation ID: `create_evaluation_annotation_api_v1_evaluations__evaluation_id__annotations_post`
- Tags: `evaluations`
- **Idempotency**: **Non-idempotent** — POST/PATCH 默认非幂等：重复调用可能创建新对象或推进状态；调用方需基于状态检查、对象 ID 或幂等键防重。

#### Parameters

| Name | In | Required | Type | Description |
|---|---|---|---|---|
| `evaluation_id` | path | yes | `string` | - |

#### Request

Request body: **required**, content type `application/json`, schema `object`

**Request example**

```json
{}
```

#### Response

Success status: `201`, content type `application/json`, schema `RoleEvaluationAnnotationOut`

**Response example**

```json
{
  "id": "item-1",
  "evaluation_id": "evaluation-1",
  "rater": "string",
  "kind": "string",
  "score": 1.0,
  "comment": "string",
  "created_at": "string"
}
```

#### Errors

| Status | Schema | Description |
|---|---|---|
| `422` | `HTTPValidationError` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
