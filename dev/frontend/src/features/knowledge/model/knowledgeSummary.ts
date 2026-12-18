/**
 * 知识页签计数：隐藏页签不再挂载取数，计数统一从一次 `/knowledge/stats`
 * 摘要响应派生。纯函数，便于 vitest 覆盖。
 */
import type { KnowledgeStats } from "../../../app/api";

/** 只依赖摘要里实际用到的字段，方便测试与后端演进。 */
export interface KnowledgeStatsInput {
  totals: { approved: number; proposed: number };
  task_knowledge: { active: number };
  /** `knowledge_stats.library_stats` 已返回，但前端类型历史上未声明。 */
  repo_quality?: { proposed?: number } | null;
  role_knowledge: { notes_total: number };
  lessons: { pending: number; approved: number };
}

export interface KnowledgeTabCounts {
  channel: number;
  task: number;
  topic: number;
  role: number;
  shared: number;
}

/**
 * 把统计摘要映射为知识页签徽标数字：
 * - channel：已批准 + 待批准频道知识（不含已拒绝/过期）；
 * - task：生效中的任务知识；
 * - topic：待审批的主题知识卡；
 * - role：角色知识总数；
 * - shared：待审 + 已批准共享经验。
 */
export function knowledgeTabCountsFromStats(
  stats: KnowledgeStatsInput,
): KnowledgeTabCounts {
  return {
    channel: stats.totals.approved + stats.totals.proposed,
    task: stats.task_knowledge.active,
    topic: stats.repo_quality?.proposed ?? 0,
    role: stats.role_knowledge.notes_total,
    shared: stats.lessons.pending + stats.lessons.approved,
  };
}

/** 演化提案页签徽标：待处理提案数。 */
export function countPendingProposals(
  proposals: readonly { status: string }[],
): number {
  return proposals.filter((proposal) => proposal.status === "pending").length;
}

/** 前端 `KnowledgeStats` 没有声明 `repo_quality`，这里显式桥接一次。 */
export function statsInputFrom(
  stats: KnowledgeStats & { repo_quality?: { proposed?: number } },
): KnowledgeStatsInput {
  return {
    totals: stats.totals,
    task_knowledge: stats.task_knowledge,
    repo_quality: stats.repo_quality,
    role_knowledge: stats.role_knowledge,
    lessons: stats.lessons,
  };
}
