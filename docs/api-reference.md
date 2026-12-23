<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: FastAPI OpenAPI schema + dev/contracts/api_docs_metadata.json -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_api_docs.py -->

# Anvil API Reference

> Generated from the live FastAPI OpenAPI document. Do not edit by hand.
>
> OpenAPI `3.1.0` · `Anvil` `1.89.0` · 506 operations / 433 paths / 34 tags.

Related generated docs: [Architecture](ARCHITECTURE.md) · [Modules](MODULES.md) · [Configuration](CONFIG.md)

## Authentication

All `/api/v1` endpoints accept the human session header `X-Anvil-Session` and optional role override `X-Anvil-Role`. Agent calls use a role-scoped session token and are rejected with `403` on human-only endpoints. These headers are documented globally rather than repeated on every operation.

## Tags

| Tag | Title | Operations | Reference |
|---|---|---:|---|
| `actions` | Actions（动作卡） | 4 | [api/actions.md](api/actions.md) |
| `agent-inbox` | Agent Inbox（角色收件箱） | 2 | [api/agent-inbox.md](api/agent-inbox.md) |
| `board` | Board（规划草案板） | 10 | [api/board.md](api/board.md) |
| `check-jobs` | Check Jobs（检查作业） | 11 | [api/check-jobs.md](api/check-jobs.md) |
| `context-slots` | Context Slots（上下文槽） | 4 | [api/context-slots.md](api/context-slots.md) |
| `evaluations` | Evaluations（执行评分） | 1 | [api/evaluations.md](api/evaluations.md) |
| `event-log` | Event Log（事件账本） | 2 | [api/event-log.md](api/event-log.md) |
| `events` | Events（实时事件流） | 2 | [api/events.md](api/events.md) |
| `evidence-release` | Evidence Release（验收证据） | 9 | [api/evidence-release.md](api/evidence-release.md) |
| `features` | Features（功能开关） | 4 | [api/features.md](api/features.md) |
| `findings` | Findings（问题板） | 24 | [api/findings.md](api/findings.md) |
| `governance` | Governance（治理与指标） | 15 | [api/governance.md](api/governance.md) |
| `human-todos` | Human Todos（人工待办） | 6 | [api/human-todos.md](api/human-todos.md) |
| `inbox` | Inbox（人类收件箱） | 2 | [api/inbox.md](api/inbox.md) |
| `jobs` | Jobs（后台作业） | 4 | [api/jobs.md](api/jobs.md) |
| `knowledge-repos` | Knowledge Repos（主题知识库） | 28 | [api/knowledge-repos.md](api/knowledge-repos.md) |
| `memory` | Memory（记忆与知识） | 39 | [api/memory.md](api/memory.md) |
| `mentions` | Mentions（提及与回复） | 2 | [api/mentions.md](api/mentions.md) |
| `operations` | Operations（运维操作） | 8 | [api/operations.md](api/operations.md) |
| `planning-feedback` | Planning Feedback（规划反馈） | 4 | [api/planning-feedback.md](api/planning-feedback.md) |
| `poc-jobs` | PoC Jobs（PoC 作业） | 10 | [api/poc-jobs.md](api/poc-jobs.md) |
| `reminders` | Reminders（提醒） | 5 | [api/reminders.md](api/reminders.md) |
| `roles` | Roles（角色） | 32 | [api/roles.md](api/roles.md) |
| `rsi` | RSI（角色演化） | 31 | [api/rsi.md](api/rsi.md) |
| `runs` | Runs（运行） | 15 | [api/runs.md](api/runs.md) |
| `runtime-proposals` | Runtime Proposals（运行时提案） | 7 | [api/runtime-proposals.md](api/runtime-proposals.md) |
| `runtimes` | Runtimes（运行时定义） | 16 | [api/runtimes.md](api/runtimes.md) |
| `sandbox` | Sandbox（执行沙箱） | 3 | [api/sandbox.md](api/sandbox.md) |
| `system` | System（系统元信息） | 7 | [api/system.md](api/system.md) |
| `tasks` | Tasks（任务） | 81 | [api/tasks.md](api/tasks.md) |
| `tooling` | Tooling（工具治理） | 20 | [api/tooling.md](api/tooling.md) |
| `workflow` | Workflow（工作流） | 55 | [api/workflow.md](api/workflow.md) |
| `workflow-templates` | Workflow Templates（工作流模板） | 19 | [api/workflow-templates.md](api/workflow-templates.md) |
| `workspaces` | Workspaces（工作空间） | 24 | [api/workspaces.md](api/workspaces.md) |

## Error Schema

Non-2xx JSON responses use the unified error envelope (#486). The legacy `detail` payload is preserved and an `error` object is added:

- `error.code`: stable category (`bad_request`, `unauthorized`, `forbidden`, `not_found`, `conflict`, `validation_error`, `rate_limited`, `service_unavailable`)
- `error.message` / `error.action`: human-readable reason and actionable next step
- `error.details` / `error.domain_code`: structured details when the legacy `detail` is an object (e.g. evidence/claim facts)
- `HTTPException` errors: `{"detail": "<message>", "error": {...}}`
- structured errors: `{"detail": {"code": "...", "message": "..."}, "error": {...}}`
- request validation errors (`422`): `{"detail": [ValidationError, ...], "error": {...}}`

### Status codes

| Status | Meaning |
|---|---|
| `400` | 请求格式或业务参数非法。 |
| `401` | 缺少或无效的 `X-Anvil-Session` 人类会话令牌。 |
| `403` | 身份无权执行该操作（例如 Agent token 调用人类专属端点）。 |
| `404` | 目标对象不存在或对调用者不可见。 |
| `409` | 状态冲突：对象当前状态不符合迁移前提（重复提交、已终态或门禁未满足）。错误信封 `error.code=conflict`，`error.action` 给出重试提示。 |
| `422` | 请求校验失败；typed 请求模型校验失败返回统一错误信封 `error.code=validation_error` 与字段级 `detail` / `error.details`。 |
| `429` | 队列/配额或速率受限，可稍后重试。 |
| `500` | 未处理的服务端错误。 |
| `503` | 数据库繁忙或依赖暂不可用，响应可能带 `Retry-After`。 |

### Error examples

**统一错误信封（404：保留 detail，新增 error）** (`404`)

```json
{
  "detail": "task not found",
  "error": {
    "code": "not_found",
    "message": "task not found",
    "status": 404,
    "action": "Verify the resource id and that the resource exists."
  }
}
```

**结构化错误 detail（带稳定 error code 与 domain_code）** (`409`)

```json
{
  "detail": {
    "code": "strict_sandbox_unavailable",
    "message": "strict sandbox is unavailable"
  },
  "error": {
    "code": "conflict",
    "message": "strict sandbox is unavailable",
    "status": 409,
    "action": "Refresh the resource state and retry the operation.",
    "details": {
      "code": "strict_sandbox_unavailable",
      "message": "strict sandbox is unavailable"
    },
    "domain_code": "strict_sandbox_unavailable"
  }
}
```

**请求校验错误（422：typed 请求模型）** (`422`)

```json
{
  "detail": [
    {
      "loc": [
        "body",
        "draft_ids"
      ],
      "msg": "Input should be a valid list",
      "type": "list_type"
    }
  ],
  "error": {
    "code": "validation_error",
    "message": "request validation failed",
    "status": 422,
    "action": "Correct the request fields and retry.",
    "details": [
      {
        "loc": [
          "body",
          "draft_ids"
        ],
        "msg": "Input should be a valid list",
        "type": "list_type"
      }
    ]
  }
}
```

### Error component schemas

#### `HTTPValidationError`

```json
{
  "properties": {
    "detail": {
      "items": {
        "$ref": "#/components/schemas/ValidationError"
      },
      "type": "array",
      "title": "Detail"
    }
  },
  "type": "object",
  "title": "HTTPValidationError"
}
```

#### `ValidationError`

```json
{
  "properties": {
    "loc": {
      "items": {
        "anyOf": [
          {
            "type": "string"
          },
          {
            "type": "integer"
          }
        ]
      },
      "type": "array",
      "title": "Location"
    },
    "msg": {
      "type": "string",
      "title": "Message"
    },
    "type": {
      "type": "string",
      "title": "Error Type"
    },
    "input": {
      "title": "Input"
    },
    "ctx": {
      "type": "object",
      "title": "Context"
    }
  },
  "type": "object",
  "required": [
    "loc",
    "msg",
    "type"
  ],
  "title": "ValidationError"
}
```

## State Transitions

State vocabularies come from `anvil/status_vocab.py`; each tag page repeats the entities relevant to that tag.

### task

任务生命周期（审批与执行门禁由服务层校验）。

- Vocabulary: `TASK_STATUSES`
- States: `todo`, `in_progress`, `in_review`, `done`, `closed`

| From | To | Trigger |
|---|---|---|
| `todo` | `in_progress` | claim / workflow step starts / planning starts |
| `in_progress` | `in_review` | submit (workflow steps complete) |
| `in_review` | `done` | final review approve / acceptance |
| `in_review` | `in_progress` | final review reject (rework) |
| `todo` | `closed` | cancel / manual close |
| `in_progress` | `closed` | cancel / manual close |
| `in_review` | `closed` | cancel / manual close |
| `closed` | `todo` | reopen |

### run

Run 执行状态；suspended 表示等待下一条消息而非失败。

- Vocabulary: `RUN_STATUSES`
- States: `created`, `projecting`, `running`, `submitted`, `reviewing`, `suspended`, `completed`, `failed`, `abandoned`

| From | To | Trigger |
|---|---|---|
| `created` | `projecting` | delivery starts |
| `projecting` | `running` | runtime process started |
| `running` | `suspended` | turn ended / waiting for input |
| `suspended` | `running` | next delivery / wake |
| `running` | `submitted` | agent submits |
| `submitted` | `reviewing` | review starts |
| `running` | `completed` | successful completion |
| `running` | `failed` | terminal failure |
| `suspended` | `failed` | watchdog timeout / failure |
| `created` | `abandoned` | ttl cleanup / stale run |
| `suspended` | `abandoned` | idle ttl cleanup |

### workflow

Workflow 行状态；草案审批状态保存在 board_drafts。

- Vocabulary: `WORKFLOW_STATUSES`
- States: `running`, `done`, `terminated`

| From | To | Trigger |
|---|---|---|
| `running` | `done` | all slices approved/skipped and no pending waits |
| `running` | `terminated` | human terminate / cancel |

### workflow_step

Step/Slice 持久化状态（canonical 为 workflow_slices.status，workflow_steps 是同事务兼容投影）；ready/Blocked(reason) 由 readiness 纯函数派生，不落库。

- Vocabulary: `WORKFLOW_STEP_STATUSES`
- States: `pending`, `running`, `submitted`, `approved`, `rejected`, `failed`, `skipped`

| From | To | Trigger |
|---|---|---|
| `pending` | `running` | scheduler dispatch |
| `running` | `submitted` | agent submit |
| `submitted` | `approved` | review approve |
| `submitted` | `rejected` | review reject (legacy read compatibility) |
| `submitted` | `failed` | verification failed |
| `running` | `failed` | technical/semantic failure |
| `pending` | `skipped` | human skip / cancelled downstream |
| `failed` | `pending` | recovery retry / rework |

### cycle

Cycle 持久化状态；Split Plan 发布事务原子创建 published Cycle 与 Slices，planned/rejected 仅历史或防御读兼容；可执行性由 readiness 派生，不落库。

- Vocabulary: `CYCLE_STATUSES`
- States: `planned`, `published`, `rejected`

| From | To | Trigger |
|---|---|---|
| `planned` | `published` | Split Plan publish (atomic with Cycles + Slices) |
| `planned` | `rejected` | Split Plan rejected or superseded before publish |

### cycle_split_plan

Cycle Split Plan 生命周期（planned -> validated -> published/rejected）；发布为单事务且按 plan hash 幂等。

- Vocabulary: `SPLIT_PLAN_STATUSES`
- States: `planned`, `validated`, `published`, `rejected`

| From | To | Trigger |
|---|---|---|
| `planned` | `validated` | exact Loop Body coverage and constraints validated |
| `validated` | `published` | publish transaction commits Cycles + Materials + Slices |
| `planned` | `rejected` | validation rejected or superseded before publish |
| `validated` | `rejected` | publish conflict or superseded by revised plan |
| `published` | `rejected` | superseded by revised plan for the same Loop |

### claim

任务角色认领状态。

- Vocabulary: `CLAIM_STATUSES`
- States: `pending`, `working`, `submitted`, `released`, `approved`

| From | To | Trigger |
|---|---|---|
| `pending` | `working` | role starts work |
| `working` | `submitted` | role submits claim |
| `submitted` | `approved` | human approves |
| `submitted` | `released` | claim released / rejected |

### finding

问题发现项状态；withdrawn 为作者撤回终态，不计入门禁。

- Vocabulary: `FINDING_STATUSES`
- States: `draft`, `submitted`, `confirmed`, `false_positive`, `changes_requested`, `withdrawn`

| From | To | Trigger |
|---|---|---|
| `draft` | `submitted` | submit finding |
| `submitted` | `confirmed` | reviewer confirms |
| `submitted` | `false_positive` | reviewer marks false positive |
| `submitted` | `changes_requested` | reviewer requests changes |
| `changes_requested` | `submitted` | resubmit finding |
| `draft` | `withdrawn` | author withdraws |
| `submitted` | `withdrawn` | author withdraws |

### background_job

统一后台作业状态；终态不可逆。

- Vocabulary: `BACKGROUND_JOB_STATUSES`
- States: `queued`, `running`, `succeeded`, `failed`, `timed_out`, `canceled`

| From | To | Trigger |
|---|---|---|
| `queued` | `running` | worker claims |
| `running` | `succeeded` | handler returns |
| `running` | `failed` | handler raises |
| `running` | `timed_out` | timeout exceeded |
| `queued` | `canceled` | cancel requested |
| `running` | `canceled` | cancel requested |

### sandbox_job

沙箱作业状态（PoC 与 check job 共用）。

- Vocabulary: `SANDBOX_JOB_STATUSES`
- States: `queued`, `waiting_approval`, `running`, `succeeded`, `failed`, `canceled`, `rejected`

| From | To | Trigger |
|---|---|---|
| `queued` | `waiting_approval` | requires human approval |
| `waiting_approval` | `running` | human approves |
| `waiting_approval` | `rejected` | human rejects |
| `queued` | `running` | worker claims |
| `running` | `succeeded` | job exits 0 |
| `running` | `failed` | job fails |
| `queued` | `canceled` | cancel requested |
| `running` | `canceled` | cancel requested |

### role_runtime

常驻角色进程状态。

- Vocabulary: `ROLE_RUNTIME_STATUSES`
- States: `starting`, `idle`, `busy`, `dead`

| From | To | Trigger |
|---|---|---|
| `starting` | `idle` | process ready |
| `idle` | `busy` | run delivered |
| `busy` | `idle` | turn completed / suspended |
| `starting` | `dead` | startup failed |
| `idle` | `dead` | process exit / idle release |
| `busy` | `dead` | process crash |

### mention

任务内 @human 提及生命周期状态。

- Vocabulary: `MENTION_STATES`
- States: `live`, `answered`, `superseded`, `suppressed`

| From | To | Trigger |
|---|---|---|
| `live` | `answered` | human/role replies |
| `live` | `superseded` | newer mention or object terminal |
| `live` | `suppressed` | terminal task/board state |

### dispatch

任务派遣派生状态（task_dispatches 的读模型）。

- Vocabulary: `DISPATCH_STATUSES`
- States: `none`, `open`, `return_ready`, `returning`, `returned`, `no_return`, `cancelled`

| From | To | Trigger |
|---|---|---|
| `none` | `open` | child task created |
| `open` | `return_ready` | child task done |
| `return_ready` | `returning` | return delivery started |
| `returning` | `returned` | parent acknowledged return |
| `returning` | `no_return` | no parent delivery needed |
| `open` | `cancelled` | dispatch cancelled |

## Generated build checks

```bash
cd dev
.venv/bin/python scripts/gen_api_docs.py --check
.venv/bin/python scripts/check_openapi_breaking.py
.venv/bin/python scripts/gen_api_client.py --check
```
