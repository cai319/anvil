# ContextFitRemediation runbook

Spec: #380. Tickets: #381, #382, #384–#391.

ContextFitRemediation turns a “context does not fit” failure into a
cause-classified, cheap-first remedy. It never creates or splits a Slice/Step,
never changes acceptance, and never releases a HITL gate.

## Routing

| Evidence | Outcome |
|---|---|
| Cold CIC / tool output / payload / catalog / window misconfiguration | R0 shaping |
| Repeated re-read, or low confidence | R1 strategy change |
| `intrinsic_scope` with joint context and no repeated re-read | R2 budget ladder (200K → 240K → 280K) |
| Planning/scoping repeatedly exhausted | PlanningFeedback for Cindy |
| Acceptance/scope/requirements change, or unattributable ops | R4 structured HumanTodo |
| `system_restart`, `token_budget_exceeded` | Never treated as context-fit |

The absolute effective-window ceiling is `CONTEXT_FIT_GLOBAL_CAP` (default
400K). R2 itself stops at 280K; the 280K–400K headroom is reserved for
evidence-backed `model_window_mismatch` correction.

## Flags

| Env | Default | Meaning |
|---|---|---|
| `CONTEXT_FIT_REMEDIATION` | `shadow` | `shadow` records only; `enforce` acts |
| `CONTEXT_FIT_R0` | `1` | Shaping retries |
| `CONTEXT_FIT_R1` | `1` | Strategy/subagent/recitation retries |
| `CONTEXT_FIT_R2` | `0` | Budget ladder (opt-in) |
| `CONTEXT_FIT_R4` | `1` | Structured human escalation |
| `CONTEXT_FIT_GLOBAL_CAP` | `400000` | Absolute effective-window cap |
| `CONTEXT_FIT_STEP_CAP` | `3` | Remediation attempts per step |
| `CONTEXT_FIT_TASK_CAP` | `6` | Remediation attempts per task |
| `CONTEXT_FIT_BACKOFF_BASE_SECONDS` | `2` | Exponential backoff base |
| `CONTEXT_FIT_BACKOFF_MAX_SECONDS` | `60` | Backoff ceiling |
| `CONTEXT_FIT_TOOL_CATALOG_LIMIT_ITEMS` | `20` | Catalog items kept for a retry |
| `CONTEXT_FIT_SUBAGENT_SUMMARY_MAX_TOKENS` | `2000` | Subagent summary contract |

Planning-time `workflow_steps.subagent_hint` is authoritative and is never
rewritten by remediation. Loop body metadata (including `subagent_hint` and
decision fields) is validated before expansion and copied to each expanded
loop slice; invalid metadata is rejected instead of defaulted. The hint is
delivered by `services/subagent_hint.py` as a read-only block in the default
cold wake Context Packet when the step is hinted and the runtime declares
`supports_subagents`; it is not projected into `CLAUDE.md` / `AGENTS.md`. R1
strategy changes (enable / delta-only / skip) are delivered with the retry
wake payload.

## Rollout

1. **Shadow (default).** Classification, remediation ledger and
   PlanningFeedback are recorded; Run/Step/wake/retry behavior is unchanged.
   Watch `GET /api/v1/context-fit/metrics`.
2. **Enable R0/R1.** Set `CONTEXT_FIT_REMEDIATION=enforce` with
   `CONTEXT_FIT_R0=1`, `CONTEXT_FIT_R1=1`. R0/R1 then reset the failed step
   through the normal failure/retry lifecycle with a cold, shaped retry.
3. **Enable R2 selectively.** Set `CONTEXT_FIT_R2=1` per role/task. Every R2
   use writes a low-severity PlanningFeedback; exhaustion/disabled writes an
   elevated one. The override is reverted when the step succeeds.
4. **Keep R4 for judgment calls.** Planning/scoping problems never create a
   HumanTodo; they stay as PlanningFeedback for Cindy’s next planning or
   revision.

## Rollback

Set `CONTEXT_FIT_REMEDIATION=shadow` (or the relevant level flag to `0`).
No data migration or repair is required. Additive tables
`context_remediations`, `context_fit_step_overrides` and
`context_fit_anomalies` remain readable and are never destructively migrated.

## Endpoints

- `GET /api/v1/tasks/{task_id}/planning-feedback` — open PlanningFeedback.
- `POST /api/v1/planning-feedback/{id}/status` — `acknowledged|applied|dismissed`.
- `GET /api/v1/context-fit/metrics?task_id=…` — cause/level/mode counts,
  confidence, success, escalation rate, cost, recurrence, resolution time.
- `GET /api/v1/context-fit/replay/{run_id}` — read-only historical replay.

## Troubleshooting

- **Still `context_rotation_loop` after R0:** check the metrics cause. If it
  is `intrinsic_scope` and R2 is disabled, enable R2 or let the elevated
  PlanningFeedback route the split decision to Cindy.
- **R2 reaches 280K and still fails:** the budget ladder is exhausted; the
  PlanningFeedback record is the signal to revise the Slice/Step, not to keep
  retrying.
- **HumanTodo for a planning problem:** R4 should not fire for planning issues.
  Check the todo kind: `l2_request` is acceptance/scope; `l3_ops` is ops.
- **Subagent hint seems ignored:** the hint lives in the cold wake Context
  Packet (not in projected `CLAUDE.md`); check the step's `subagent_hint`, the
  runtime's `supports_subagents` capability (DB/YAML), and
  `subagent_hint.downgraded` audit events for planning-time downgrades. The
  graph shadow projection has been removed since v1.87.2; `subagent_hint` is
  the only seam.
- **Window/catalog override persists:** overrides are per step and cleared on
  success; a failed step keeps its bounded retry override until the next
  successful run or override rewrite.
