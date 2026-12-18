/**
 * 执行评分的展示与人工校准投影（纯函数，不依赖 React）。
 *
 * 后端给出确定性系统分、置信度、policy kind、breakdown 与证据；这里只做
 * 文案/链接投影与校准草稿校验。核心约束：证据不足时绝不把 `null` 分数
 * 渲染成 0；不做跨角色排名；人工校准只在 done 且两个 flag 都开启时出现，
 * 且不改变系统分与任务状态。
 */
import type {
  EvaluationBreakdown, RoleEvaluation,
} from "../../tasks/api/tasks";
import { taskTabHref } from "../../../shared/domain/taskTab";

/** 运行时功能开关 key（services/features.py 注册）。 */
export const ROLE_EVALUATION_UI_FLAG = "role_evaluation_ui";
export const ROLE_EVALUATION_HUMAN_FLAG = "role_evaluation_human";

type FlagList = ReadonlyArray<{ key: string; value: boolean }> | null | undefined;

function flagEnabled(flags: FlagList, key: string): boolean {
  return Boolean(flags?.some((flag) => flag.key === key && flag.value));
}

/** 默认关闭：只有显式开启且值为 true 时才展示卡片。 */
export function roleEvaluationUiEnabled(flags: FlagList): boolean {
  return flagEnabled(flags, ROLE_EVALUATION_UI_FLAG);
}

/** 人工校准开关（ticket 08 端点同一 flag）；默认关闭。 */
export function roleEvaluationHumanEnabled(flags: FlagList): boolean {
  return flagEnabled(flags, ROLE_EVALUATION_HUMAN_FLAG);
}

/**
 * 人工校准 UI 需要只读卡片与人工开关同时开启（REE-READ-6 / REE-SHADOW-3）。
 * 任一关闭时不渲染任何校准入口或 badge。
 */
export function roleEvaluationCalibrationEnabled(flags: FlagList): boolean {
  return roleEvaluationUiEnabled(flags) && roleEvaluationHumanEnabled(flags);
}

/** 只有 done 任务展示校准；closed 不展示入口（REE-HUMAN-1）。 */
export function calibrationTaskEligible(
  status: string | null | undefined,
): boolean {
  return status === "done";
}

export interface ScoreDisplay {
  insufficient: boolean;
  /** 分数文本，或「证据不足」。 */
  text: string;
  /** 满分后缀；证据不足时为空。 */
  suffix: string;
}

export function scoreDisplay(evaluation: RoleEvaluation): ScoreDisplay {
  if (evaluation.insufficient_evidence || evaluation.system_score == null) {
    return { insufficient: true, text: "证据不足", suffix: "" };
  }
  return {
    insufficient: false,
    text: evaluation.system_score.toFixed(1),
    suffix: "/ 5",
  };
}

export interface ConfidenceDisplay {
  percent: number;
  low: boolean;
  label: string;
}

/** 置信度按服务端 `low_confidence` 与本地阈值取并集，阈值漂移也不误标。 */
export const LOW_CONFIDENCE_PERCENT = 40;

export function confidenceDisplay(evaluation: RoleEvaluation): ConfidenceDisplay {
  const raw = Number.isFinite(evaluation.system_confidence)
    ? evaluation.system_confidence : 0;
  const percent = Math.round(Math.max(0, Math.min(1, raw)) * 100);
  const low = evaluation.low_confidence || percent < LOW_CONFIDENCE_PERCENT;
  return { percent, low, label: low ? "低置信度" : "置信度" };
}

const POLICY_KIND_LABELS: Record<string, string> = {
  executor: "执行策略",
  planner: "计划策略",
  aggregation: "聚合策略",
};

export function policyKindLabel(kind: string | null | undefined): string {
  if (!kind) return "未知策略";
  return POLICY_KIND_LABELS[kind] ?? kind;
}

const DIMENSION_LABELS: Record<string, string> = {
  // executor
  own_step_acceptance: "自有步骤验收",
  first_pass: "一次通过",
  process_stability: "过程稳定性",
  review_quality: "评审质量",
  cost: "成本",
  // planner
  final_plan_acceptance: "最终计划采纳",
  decomposition_dependency_validity: "分解与依赖有效性",
  acceptance_coverage: "验收覆盖",
  downstream_first_pass: "下游一次通过",
  planning_cost: "计划成本",
  // aggregation
  contract_coverage: "契约覆盖",
  evidence_traceability: "证据可追溯",
  downstream_rework: "下游返工",
};

export function dimensionLabel(name: string): string {
  return DIMENSION_LABELS[name] ?? name;
}

export interface DimensionRow {
  name: string;
  label: string;
  weight: number;
  raw: number;
  normalized: number;
  contribution: number;
}

export function dimensionRows(
  breakdown: EvaluationBreakdown | null | undefined,
): DimensionRow[] {
  return (breakdown?.dimensions ?? []).map((dim) => ({
    name: dim.dimension,
    label: dimensionLabel(dim.dimension),
    weight: dim.weight,
    raw: dim.raw,
    normalized: dim.normalized,
    contribution: dim.contribution,
  }));
}

export type EvidenceKind = "step" | "review" | "cost" | "plan" | "downstream";

export interface EvidenceItem {
  key: string;
  label: string;
  kind: EvidenceKind;
  /** 有稳定任务内入口时提供链接（目前只有工作流页签可深链）。 */
  href?: string;
}

function finiteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function strings(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string =>
        typeof item === "string" && item.trim().length > 0)
    : [];
}

/** 证据链接/摘要：step 可跳到工作流页签，评审与成本只展示计数。 */
export function evidenceItems(
  evaluation: RoleEvaluation, taskId: string,
): EvidenceItem[] {
  const evidence = evaluation.evidence ?? {};
  const workflowHref = taskTabHref(taskId, "workflow");
  const items: EvidenceItem[] = [];

  for (const stepId of strings(evidence.owned_steps)) {
    items.push({
      key: `step:${stepId}`,
      label: `步骤 ${stepId}`,
      kind: "step",
      href: workflowHref,
    });
  }

  // Planner has no workflow step; it points at the approved plan artifact.
  const planner = evidence.planner_evidence;
  if (planner && typeof planner === "object") {
    const draftId = typeof planner.draft_id === "string" ? planner.draft_id : "";
    if (draftId) {
      items.push({ key: "plan:draft", label: `计划草案 ${draftId}`, kind: "plan" });
    }
    const planSteps = strings(evidence.plan_steps);
    if (planSteps.length) {
      items.push({
        key: "plan:steps",
        label: `计划 ${planSteps.length} 步`,
        kind: "plan",
        href: workflowHref,
      });
    }
    const downstream = Array.isArray(evidence.downstream_steps)
      ? evidence.downstream_steps.length : 0;
    if (downstream) {
      items.push({
        key: "plan:downstream",
        label: `下游 ${downstream} 步`,
        kind: "downstream",
      });
    }
  }

  const reviews = evidence.reviews;
  const reviewTotal = finiteNumber(reviews?.total) ?? 0;
  if (reviewTotal > 0) {
    const rejected = finiteNumber(reviews?.rejected) ?? 0;
    items.push({
      key: "reviews",
      label: `评审 ${reviewTotal} 次${rejected ? ` · 驳回 ${rejected}` : ""}`,
      kind: "review",
    });
  }

  const tokens = finiteNumber(evidence.tokens);
  if (tokens != null && tokens > 0) {
    items.push({
      key: "cost",
      label: `成本 ${tokens.toLocaleString("en-US")} tokens`,
      kind: "cost",
    });
  }

  return items;
}

const INSUFFICIENT_REASON_LABELS: Record<string, string> = {
  no_owned_steps: "该角色在本任务最终工作流中没有自有步骤",
  no_engine_evidence: "自有步骤没有可归因的引擎证据",
  all_failures_unattributable: "失败均归因于基础设施/平台原因，已排除",
  no_planner_evidence: "没有最终批准的计划产物",
};

/** 证据不足原因中文化；未知原因原样保留，避免丢失后端新增细节。 */
export function insufficientReasons(evaluation: RoleEvaluation): string[] {
  return (evaluation.breakdown?.insufficient_reasons ?? []).map(
    (reason) => INSUFFICIENT_REASON_LABELS[reason] ?? reason);
}

/* ── 人工校准（REE-HUMAN / ticket 09） ───────────────────────────── */

/** human 与系统共用的 1–5 分行为锚点（REE-HUMAN-2）。 */
export interface HumanScoreAnchor {
  score: number;
  label: string;
}

export const HUMAN_SCORE_ANCHORS: readonly HumanScoreAnchor[] = [
  { score: 1, label: "明显不合格" },
  { score: 2, label: "有较大问题" },
  { score: 3, label: "合格" },
  { score: 4, label: "良好" },
  { score: 5, label: "优秀" },
];

/** 评论长度上限（REE-HUMAN-6）。 */
export const HUMAN_COMMENT_MAX = 2000;

export type AnnotationKind = "accepted" | "adjusted" | "skipped";

export interface AnnotationBody {
  kind: AnnotationKind;
  score?: number;
  comment?: string;
}

export interface AnnotationSubmission {
  ok: boolean;
  error: string | null;
  body: AnnotationBody | null;
}

/**
 * 校验一次校准动作并生成 POST body。
 *
 * accepted 需要系统分（证据不足时后端拒绝采纳）；adjusted 必须选择 1–5
 * 整数分；skipped 不需要分数。评论可选、去空白后不超过 2000 字。
 */
export function annotationSubmission(
  kind: string,
  score: number | null,
  comment: string,
  systemScore: number | null,
): AnnotationSubmission {
  const trimmed = (comment ?? "").trim();
  if (trimmed.length > HUMAN_COMMENT_MAX) {
    return {
      ok: false,
      error: `评论不能超过 ${HUMAN_COMMENT_MAX} 字`,
      body: null,
    };
  }
  if (kind === "accepted") {
    if (systemScore == null) {
      return {
        ok: false,
        error: "系统分缺失，无法采纳；请调整评分或跳过",
        body: null,
      };
    }
    return {
      ok: true,
      error: null,
      body: trimmed ? { kind, comment: trimmed } : { kind },
    };
  }
  if (kind === "adjusted") {
    if (score == null || !Number.isInteger(score) || score < 1 || score > 5) {
      return { ok: false, error: "调整评分必须选择 1–5 的整数分", body: null };
    }
    return {
      ok: true,
      error: null,
      body: trimmed ? { kind, score, comment: trimmed } : { kind, score },
    };
  }
  if (kind === "skipped") {
    return { ok: true, error: null, body: { kind } };
  }
  return { ok: false, error: "未知的人工校准动作", body: null };
}

export type HumanDecisionTone = "accepted" | "adjusted" | "skipped";

export interface HumanDecisionBadge {
  kind: string;
  label: string;
  /** 人工分文本（跳过时为空）。 */
  scoreText: string | null;
  /** 与系统分的差异说明（采纳或跳过时为空）。 */
  deltaText: string | null;
  comment: string | null;
  tone: HumanDecisionTone;
}

function fixed1(value: number | null | undefined): string | null {
  return typeof value === "number" && Number.isFinite(value)
    ? value.toFixed(1) : null;
}

function round1(value: number): number {
  return Math.round(value * 10) / 10;
}

/** 已完成的人工决策投影；没有 annotation 时返回 null（仍可校准）。 */
export function humanDecisionBadge(
  evaluation: RoleEvaluation,
): HumanDecisionBadge | null {
  const annotation = evaluation.human_annotation;
  if (!annotation) return null;
  const kind = annotation.kind ?? "";
  const humanScore = annotation.score ?? evaluation.human_score ?? null;
  const scoreText = fixed1(humanScore);

  if (kind === "skipped") {
    return {
      kind, label: "已跳过人工校准", scoreText: null, deltaText: null,
      comment: annotation.comment ?? null, tone: "skipped",
    };
  }
  if (kind === "accepted") {
    return {
      kind, label: "已采纳系统分",
      scoreText: scoreText ? `${scoreText} / 5` : null,
      deltaText: scoreText ? "与系统分一致" : null,
      comment: annotation.comment ?? null, tone: "accepted",
    };
  }
  if (kind === "adjusted") {
    const delta = evaluation.delta
      ?? (humanScore != null && evaluation.system_score != null
        ? round1(humanScore - evaluation.system_score) : null);
    return {
      kind, label: "已调整人工评分",
      scoreText: scoreText ? `${scoreText} / 5` : null,
      deltaText: delta == null ? null
        : `较系统分 ${delta > 0 ? "+" : ""}${delta.toFixed(1)}`,
      comment: annotation.comment ?? null, tone: "adjusted",
    };
  }
  // 后端未来新增 kind：保留原始值，按已记录展示，绝不丢失。
  return {
    kind, label: `人工记录：${kind || "未知"}`,
    scoreText: scoreText ? `${scoreText} / 5` : null,
    deltaText: null, comment: annotation.comment ?? null, tone: "adjusted",
  };
}
