import { formatDuration } from "./time";

/** 父 step 卡片上的阻塞委派条目（后端 WorkflowStepOut.blocked_by）。 */
export interface StepDelegationBlock {
  task_id: string;
  title?: string | null;
  status?: string | null;
  assignee?: string | null;
  artifact_step_id?: string | null;
  artifact_step_title?: string | null;
  blocking_step_id?: string | null;
  lineage?: string | null;
}

/** 时间线事件 payload（kind="delegation"）。 */
export interface DelegationTimelinePayload {
  delegation_id?: string;
  title?: string | null;
  lineage?: string | null;
  reason?: string | null;
}

export interface DelegationMetricsView {
  total?: number;
  post_approval_artifact_sync?: number;
  create_blocked?: number;
  requests?: { pending?: number; consumed?: number; cancelled?: number };
  starvation_seconds?: number;
  max_starvation_seconds?: number;
  request_create_latency_seconds?: number;
  avg_request_create_seconds?: number;
  max_request_create_seconds?: number;
}

export interface DelegationMetricItem {
  key: "total" | "artifact-sync" | "blocked" | "starvation" | "latency";
  label: string;
  value: string;
  title: string;
}

/** 「被委派 <id> 阻塞（产物来自 S2）」；无 artifact 的旧委派省略括号。 */
export function delegationBlockLabel(block: StepDelegationBlock): string {
  const artifact = block.artifact_step_id
    ? `（产物来自 ${block.artifact_step_id}）` : "";
  return `被委派 ${block.task_id} 阻塞${artifact}`;
}

/** 时间线：委派创建原因与血缘。 */
export function delegationTimelineText(payload: DelegationTimelinePayload): string {
  const title = payload.title ? `「${payload.title}」` : "";
  let text = `创建委派${title}`;
  if (payload.lineage) text += ` · 血缘：${payload.lineage}`;
  if (payload.reason) text += ` · 原因：${payload.reason}`;
  return text;
}

/** 指标条：无委派活动时返回空数组，避免全 0 噪声。 */
export function delegationMetricItems(
  metrics: DelegationMetricsView,
): DelegationMetricItem[] {
  const total = Number(metrics.total) || 0;
  const pending = Number(metrics.requests?.pending) || 0;
  const artifactSync = Number(metrics.post_approval_artifact_sync) || 0;
  const blocked = Number(metrics.create_blocked) || 0;
  const starvation = Number(metrics.starvation_seconds) || 0;
  const maxStarvation = Number(metrics.max_starvation_seconds) || 0;
  const latency = Number(metrics.avg_request_create_seconds) || 0;
  const maxLatency = Number(metrics.max_request_create_seconds) || 0;
  if (total === 0 && pending === 0 && blocked === 0) return [];
  return [
    {
      key: "total", label: "委派",
      value: `${total} · 待创建 ${pending}`,
      title: "已创建的委派工单与尚未消费的委派请求",
    },
    {
      key: "artifact-sync", label: "产物同步委派", value: `${artifactSync}`,
      title: "artifact step 已通过后仍需同步产物的委派数量",
    },
    {
      key: "blocked", label: "创建受阻", value: `${blocked} 次`,
      title: "父 step 角色或创建窗口拒绝的委派创建尝试",
    },
    {
      key: "starvation", label: "委派饥饿", value: formatDuration(starvation),
      title: `pending 委派请求累计等待；最长 ${formatDuration(maxStarvation)}`,
    },
    {
      key: "latency", label: "请求→创建", value: formatDuration(latency),
      title: `平均请求到创建委派的耗时；最长 ${formatDuration(maxLatency)}`,
    },
  ];
}
