<!-- AUTO-GENERATED FILE - DO NOT EDIT BY HAND. -->
<!-- Source: dev/contracts/module_registry.json + actual Python imports -->
<!-- Regenerate: run: cd dev && .venv/bin/python scripts/gen_module_docs.py -->

# Anvil Architecture

> Generated from `dev/contracts/module_registry.json` and actual Python imports. Do not edit by hand.

Related generated docs: [Modules](MODULES.md) · [Configuration](CONFIG.md) · [API reference](api-reference.md) · [State machine](state-machine.md)

## Module map

| Module | Title | Owner | Files | Dependencies |
|---|---|---|---:|---|
| [`core_contracts`](MODULES.md#core_contracts) | Core contracts & configuration | Platform / API contracts | 27 | `api_models`, `cli`, `services`, `storage` |
| [`storage`](MODULES.md#storage) | SQLite storage | Platform storage | 26 | `core_contracts` |
| [`api_models`](MODULES.md#api_models) | API request/response models | API contracts | 27 | `core_contracts` |
| [`api`](MODULES.md#api) | HTTP API routers | API surface | 56 | `api_models`, `core_contracts`, `runtime_platform`, `services`, `storage` |
| [`services`](MODULES.md#services) | Domain services / use cases | Domain services | 233 | `compose`, `core_contracts`, `graph`, `runtime_platform`, `scheduler`, `storage` |
| [`graph`](MODULES.md#graph) | Execution graph & orchestrator | Execution kernel | 6 | `compose`, `core_contracts`, `prompts`, `runtime_platform`, `services`, `storage` |
| [`scheduler`](MODULES.md#scheduler) | Scheduler & maintenance phases | Scheduling | 16 | `api`, `compose`, `core_contracts`, `runtime_platform`, `services`, `storage` |
| [`runtime_platform`](MODULES.md#runtime_platform) | Runtime, daemon & sandbox | Runtime & sandbox | 27 | `core_contracts`, `services` |
| [`prompts`](MODULES.md#prompts) | Prompt templates | Prompt / context design | 1 | none |
| [`compose`](MODULES.md#compose) | Composition root & server | Platform composition | 5 | `api`, `core_contracts`, `graph`, `scheduler`, `services`, `storage` |
| [`cli`](MODULES.md#cli) | Anvil CLI | CLI | 31 | `core_contracts`, `services`, `storage` |

## Layering and import boundaries

Layers low → high are enforced by `dev/scripts/import_lint.py`: a module may
import only from the same or a lower layer, whether eager or lazy. Unlisted
upward/lazy imports, star imports and bulk package `__init__` imports fail
the drift check.

| Layer | Name | Module prefixes |
|---:|---|---|
| 0 | core | `anvil` · `anvil.prompts` |
| 1 | infra | `anvil.platform` · `anvil.runtimes` · `anvil.sandbox` |
| 2 | services | `anvil.services` |
| 3 | graph | `anvil.graph` |
| 4 | api | `anvil.api` |
| 5 | compose | `anvil.main` · `anvil.scheduler` · `anvil.scheduler_phases` · `anvil.server` |

Module overrides: `anvil.graph.render` → layer 0.

Sanctioned legacy lazy imports (each must stay narrow; new entries need a
removal plan):

| Importer | Target | Lazy | Reason |
|---|---|---|---|
| `anvil.platform.sandbox_manager` | `anvil.services.sandbox` | yes | platform oneshot callbacks record sandbox instances; injected at runtime |
| `anvil.sandbox.canary` | `anvil.services.runtime` | yes | canary reads runtime definitions owned by services |
| `anvil.sandbox.canary` | `anvil.services.sandbox` | yes | canary asks the sandbox service for the active backend |
| `anvil.services.context_assembler` | `anvil.graph.nodes` | yes | single-source run classification and protocol helpers live in graph.nodes |
| `anvil.services.delivery_queue` | `anvil.graph.nodes` | yes | #444 delivery-time plan resolution reuses graph prompt/spec helpers; main injects on_resolve_delivery in production and tests may override |
| `anvil.workflow_payload` | `anvil.services.weights` | yes | weight normalization is delegated to services without importing the package |


## Dependency edges

Dependencies below are direct imports observed in source (eager and lazy),
including the sanctioned legacy lazy imports listed above.

| Module | Depends on | Depended on by |
|---|---|---|
| `core_contracts` | `api_models`, `cli`, `services`, `storage` | `api`, `api_models`, `cli`, `compose`, `graph`, `runtime_platform`, `scheduler`, `services`, `storage` |
| `storage` | `core_contracts` | `api`, `cli`, `compose`, `core_contracts`, `graph`, `scheduler`, `services` |
| `api_models` | `core_contracts` | `api`, `core_contracts` |
| `api` | `api_models`, `core_contracts`, `runtime_platform`, `services`, `storage` | `compose`, `scheduler` |
| `services` | `compose`, `core_contracts`, `graph`, `runtime_platform`, `scheduler`, `storage` | `api`, `cli`, `compose`, `core_contracts`, `graph`, `runtime_platform`, `scheduler` |
| `graph` | `compose`, `core_contracts`, `prompts`, `runtime_platform`, `services`, `storage` | `compose`, `services` |
| `scheduler` | `api`, `compose`, `core_contracts`, `runtime_platform`, `services`, `storage` | `compose`, `services` |
| `runtime_platform` | `core_contracts`, `services` | `api`, `graph`, `scheduler`, `services` |
| `prompts` | none | `graph` |
| `compose` | `api`, `core_contracts`, `graph`, `scheduler`, `services`, `storage` | `graph`, `scheduler`, `services` |
| `cli` | `core_contracts`, `services`, `storage` | `core_contracts` |

## Interfaces and invariants

### `core_contracts` — Core contracts & configuration

- **Owner**: Platform / API contracts
- **Interface**: Environment configuration, shared Pydantic schema enums, status vocabulary, SSE/event contracts, canonical-name audit and shared utilities.
- **Invariants**:
  - Status vocabularies have a single definition in status_vocab.py; schemas and generated frontend/CLI consumers derive from it.
  - Canonical v1.8x names are enforced by contract_audit.py; legacy names require an explicit allowlist with a removal ticket.
  - Core modules have no import-time side effects on services/api/db; sanctioned lazy edges are contract_audit -> anvil_cli (CLI audit), workflow_payload -> services.weights (normalization) and perf_metrics -> db.connection (pool stats); no eager upward imports.
  - All runtime configuration and feature flags are registered in typed config_registry.py (owner/scope/default/consumer/test) with profiles and startup validation; docs/CONFIG.md is generated from it.
- **Dependencies**: `api_models`, `cli`, `services`, `storage`
- **Description**: Lowest backend layer: configuration, contracts, vocabularies, audit and helpers; only documented lazy edges leave the layer.

### `storage` — SQLite storage

- **Owner**: Platform storage
- **Interface**: Connection helpers, bounded connection pool, single schema/migration registry, state-writer manifest and transaction/PRAGMA policy.
- **Invariants**:
  - Schema version changes are explicit, declared in the single db/registry.py migration registry (bootstrap/expand/migrate/contract), and fail closed on unsupported versions.
  - Single-writer manifest (state_writers.json / state_writers.py) is the source for direct table/column writes; db/ is exempt for migrations and bootstrap.
  - Pool timeouts surface as retryable errors; WAL/connection PRAGMAs stay centralized.
- **Dependencies**: `core_contracts`
- **Description**: SQLite connection, pool, schema/migration registry and single-writer manifest layer.

### `api_models` — API request/response models

- **Owner**: API contracts
- **Interface**: Typed Pydantic request/response models split by domain, ContractRouter response binding and RESPONSE_MODELS registry.
- **Invariants**:
  - Every JSON success response has an explicit response model (#172).
  - Legacy flat anvil.api_models entry point re-exports all domain models.
  - Domain modules stay below the 700-line limit; response model registry has no stale endpoint names.
- **Dependencies**: `core_contracts`
- **Description**: Public HTTP model package and response-model registry.

### `api` — HTTP API routers

- **Owner**: API surface
- **Interface**: FastAPI routers mounted under /api/v1 with auth dependencies and typed responses; thin CLI/HTTP adapters over services/use_cases only.
- **Invariants**:
  - Handlers stay thin: permission checks, transaction boundaries and business rules live in services/use_cases.
  - Adapters never write lifecycle status columns directly (ADAPTER_FORBIDDEN_WRITES).
  - Human-only gates require the human session; agent tokens are rejected with 403.
  - Public input rejects legacy execution names with stable 422 hints.
- **Dependencies**: `api_models`, `core_contracts`, `runtime_platform`, `services`, `storage`
- **Description**: HTTP adapter layer exposing tasks, workflow, inbox, roles, knowledge and governance surfaces.

### `services` — Domain services / use cases

- **Owner**: Domain services
- **Interface**: Use-case orchestration and domain services: task/workflow lifecycle, canonical Slice execution kernel (readiness oracle, dispatch plan, durable recovery, work queue), Wait Catalog/HITL, knowledge, roles/RSI, verifier/evidence and persistence transactions.
- **Invariants**:
  - Transaction boundaries and persisted state columns live in services; each state column has one canonical writer declared in state_writers.json (db/ exempt for migrations).
  - Persisted Slice/Workflow/Cycle states stay minimal; ready/Blocked(reason) is derived only by services/readiness.py and never persisted.
  - Dispatch is a read-only plan followed by one transactional commit; durable work queues share claim-token/fence/lease contracts and recovery.
  - Wait facts come from the Wait Catalog; acceptance evidence is independent-verifier/engine recorded and bound to immutable candidate versions; rework creates new Attempts on affected Slices.
  - Experience/knowledge scopes (repo/role/task) and quality gates are enforced before writes.
- **Dependencies**: `compose`, `core_contracts`, `graph`, `runtime_platform`, `scheduler`, `storage`
- **Description**: Largest domain layer: use-case logic, execution kernel and persisted state transitions behind API adapters.

### `graph` — Execution graph & orchestrator

- **Owner**: Execution kernel
- **Interface**: LangGraph run lifecycle, orchestrator projection/pump, prompt rendering and checkpoint helpers.
- **Invariants**:
  - Run status transitions go through CAS-aware helpers and ledger events.
  - Canonical Slice execution state lives in workflow_slices and is written through services/workflow_state; graph never writes state columns directly.
  - Graph checkpoints stay isolated in a separate database file.
- **Dependencies**: `compose`, `core_contracts`, `prompts`, `runtime_platform`, `services`, `storage`
- **Description**: LangGraph runtime for run lifecycle and prompt/context rendering.

### `scheduler` — Scheduler & maintenance phases

- **Owner**: Scheduling
- **Interface**: Scheduler tick orchestration and phase modules; plan→commit dispatch (services/dispatch_plan) plus unified work-queue reconcile, recovery, governance, maintenance and wake phases.
- **Invariants**:
  - Dispatch plans are read-only and committed in one transaction with CAS/lease/fence; pending items expose the fixed Blocked(reason) vocabulary.
  - Scheduler phases are idempotent and dirty-marked for retry after failure; phase failures roll back without advancing running markers.
  - Reconcile is read-mostly; automatic repair requires an explicit flag/human action.
  - Maintenance/history-retention phases preserve ADR-0020 audit data and active task facts.
- **Dependencies**: `api`, `compose`, `core_contracts`, `runtime_platform`, `services`, `storage`
- **Description**: Periodic scheduler tick composed of focused phases.

### `runtime_platform` — Runtime, daemon & sandbox

- **Owner**: Runtime & sandbox
- **Interface**: Runtime definition loading, persistent role daemon/process management, platform process factories and OS-level sandbox backends.
- **Invariants**:
  - Human auth tokens are stripped from agent subprocess environments.
  - Sandbox mode validates platform support and fails closed in strict paths.
  - Role processes are managed per role; crashes release leases and surface recovery signals; runtime health/capacity facts feed readiness without direct state writes.
- **Dependencies**: `core_contracts`, `services`
- **Description**: Host integration: runtimes, role process daemon and sandbox boundaries.

### `prompts` — Prompt templates

- **Owner**: Prompt / context design
- **Interface**: Versioned Markdown prompt templates for planning, execution and shared role protocols.
- **Invariants**:
  - Human L1 gates and tool/permission boundaries cannot be downgraded by prompts.
  - Untrusted retrieved content is explicitly fenced from instructions.
  - Template wording changes are reviewable in the same repository as the code.
- **Dependencies**: none
- **Description**: Prompt assets loaded by context assembly and role execution.

### `compose` — Composition root & server

- **Owner**: Platform composition
- **Interface**: create_app wiring, ASGI server entrypoint, graceful shutdown and background worker lifecycle.
- **Invariants**:
  - Only the composition layer may import across all lower layers.
  - Background workers start and stop with the app lifespan and shut down cleanly.
  - Import-time side effects on the database are avoided; app creation fails closed on incompatible schema.
- **Dependencies**: `api`, `core_contracts`, `graph`, `scheduler`, `services`, `storage`
- **Description**: Application factory, server bootstrap and shutdown orchestration.

### `cli` — Anvil CLI

- **Owner**: CLI
- **Interface**: Typer command groups, shared CLI client helpers, epilogs and generated status vocabulary.
- **Invariants**:
  - Public execution flags use canonical names (--slice-id/--cycle-id/--loop-item-id/--logical-step-id); legacy --slice/--cycle are removed.
  - Exit codes stay stable: 0 success, 1 failure, 2 usage, 3 conflict, 4 permission.
  - CLI mutations call the same HTTP API as the UI; local-only commands (upgrade/migrate/doctor/invariants) are read-only or explicit offline tools and never private shortcuts for online state writes.
- **Dependencies**: `core_contracts`, `services`, `storage`
- **Description**: Command line interface package shipped with the backend.
