import type { InboxItem } from "../../../app/api";
import {
  blockerCardView,
  findingBoardCardView,
  plainMarkdown,
} from "../model/inboxLayout";
import {
  autoRemediationBlockerText,
  forbiddenContextBlockerText,
  isForbiddenContextBlocker,
  isAutoRemediationBlocker,
} from "../model/inboxRules";
import { roleBlockerText } from "../../roles-runtime/model/roleBlockerText";

/** Expanded row detail: pure projection of inbox metadata. */
export function InboxItemDetail({ item: it }: { item: InboxItem }) {
  const boardView = findingBoardCardView(it);
  const blockerView = blockerCardView(it);
  return (
    <div className="inbox-row-detail">
      {boardView && (
        <div className="inbox-lesson-meta">
          <span className="inbox-meta-chip">共 {boardView.total} 条</span>
          {boardView.pending > 0 && (
            <span className="inbox-meta-chip">{boardView.pending} 条待确认</span>
          )}
          {boardView.gatingPending > 0 && (
            <span className="inbox-meta-chip">{boardView.gatingPending} 条阻断</span>
          )}
          <span className="inbox-meta-chip">已确认真实 {boardView.confirmed}</span>
          <span className="inbox-meta-chip">误报 {boardView.falsePositive}</span>
          {boardView.reviewers.map((reviewer) => (
            <span key={reviewer} className="inbox-meta-chip">审查者 {reviewer}</span>
          ))}
          {boardView.humanCanComplete && (
            <span className="inbox-meta-chip">可由人工完成结单</span>
          )}
          {boardView.legacy && <span className="inbox-meta-chip">遗留任务</span>}
        </div>
      )}
      {(it.kind === "gate" || it.kind === "decision" || it.kind === "lesson")
        && it.detail && (
        <p className="inbox-row-detail-text">{it.detail}</p>
      )}
      {it.meta?.invalid_question && (
        <p className="inbox-row-detail-text">
          <span className="inbox-meta-chip">问题块无效</span>{" "}
          {it.meta.invalid_question}
        </p>
      )}
      {it.kind === "runtime_proposal" && (
        <>
          {(it.meta?.related_task_id || it.meta?.related_task_title) && (
            <div className="inbox-lesson-meta">
              <span className="inbox-meta-muted">
                关联任务：
                {it.meta.related_task_title || it.meta.related_task_id}
                {it.meta.related_task_deleted ? "（已删除）" : ""}
              </span>
            </div>
          )}
          {it.meta?.summary && (
            <p className="inbox-row-detail-text">
              {plainMarkdown(it.meta.summary)}
            </p>
          )}
          {it.meta?.proposed_change_md && (
            <div className="inbox-detail-section">
              <strong>建议修改</strong>
              <p className="inbox-row-detail-text">
                {plainMarkdown(it.meta.proposed_change_md)}
              </p>
            </div>
          )}
          <div className="inbox-lesson-meta">
            <span className="inbox-meta-chip">证据 {it.meta?.evidence_count ?? 0}</span>
            {it.actor && <span className="inbox-meta-chip">来源 {it.actor}</span>}
            {it.meta?.component_key && (
              <span className="inbox-meta-chip">
                {it.meta.component_type} · {it.meta.component_key}
              </span>
            )}
          </div>
        </>
      )}
      {it.kind === "delegation" && it.meta?.reason && (
        <div className="inbox-lesson-meta">
          <span className="inbox-meta-muted">说明：{it.meta.reason}</span>
        </div>
      )}
      {it.kind === "poc_job" && (
        <div className="inbox-lesson-meta">
          {it.meta?.profile && (
            <span className="inbox-meta-chip">profile {it.meta.profile}</span>
          )}
          {it.meta?.network && (
            <span className="inbox-meta-chip">network {it.meta.network}</span>
          )}
          {it.meta?.finding_id && (
            <span className="inbox-meta-chip">finding {it.meta.finding_id}</span>
          )}
        </div>
      )}
      {it.kind === "governance_block" && (
        <div className="inbox-lesson-meta">
          {it.meta?.parent_step_id && (
            <span className="inbox-meta-chip">父步骤 {it.meta.parent_step_id}</span>
          )}
          {it.meta?.reason && (
            <span className="inbox-meta-muted">{it.meta.reason}</span>
          )}
        </div>
      )}
      {it.kind === "blocker" && (
        <>
          {isForbiddenContextBlocker(it) && (
            <p className="inbox-row-detail-text" data-context-forbidden>
              {forbiddenContextBlockerText(it)}
            </p>
          )}
          {!isForbiddenContextBlocker(it) && isAutoRemediationBlocker(it) && !blockerView?.readOnlyAutoRemediation && (
            <p className="inbox-row-detail-text" data-auto-remediation>
              {autoRemediationBlockerText(it)}
            </p>
          )}
          <div className="inbox-lesson-meta">
            {blockerView?.readOnlyAutoRemediation && (
              <span data-auto-remediation>
                <span className="inbox-meta-chip">
                  {blockerView.autoRemediationText}
                </span>
                {blockerView.autoRemediationTargets.length > 0 && (
                  <span className="inbox-meta-chip">
                    目标 Slice {blockerView.autoRemediationTargets.join("、")}
                  </span>
                )}
                {blockerView.autoRemediationNextAt && (
                  <span className="inbox-meta-chip">
                    下次自动重试 {blockerView.autoRemediationNextAt}
                  </span>
                )}
              </span>
            )}
            {it.meta?.failure_class && (
              <span className="inbox-meta-chip">{it.meta.failure_class}</span>
            )}
            {(it.meta?.contributors?.length ?? 0) > 0 && (
              <span className="inbox-meta-chip">
                贡献者{" "}
                {it.meta!.contributors!
                  .map((contributor) => contributor.sender || "unknown")
                  .join("、")}
              </span>
            )}
            <span className="inbox-meta-chip">
              证据 {it.evidence_refs?.length ?? 0}
            </span>
          </div>
          {it.meta?.reason && (
            <p className="inbox-row-detail-text">{it.meta.reason}</p>
          )}
          {(it.history?.length ?? 0) > 1 && (
            <div className="inbox-detail-section">
              <strong>阻塞历史</strong>
              {it.history!.slice(-5).map((h, i) => (
                <p className="inbox-row-detail-text" key={i}>
                  <span className="inbox-meta-muted">
                    {String(h.at ?? "")}
                  </span>{" "}
                  {String(h.reason ?? "")}
                </p>
              ))}
            </div>
          )}
        </>
      )}
      {it.kind === "delegation_request" && (
        <div className="inbox-lesson-meta">
          <span className="inbox-meta-chip">状态 {it.meta?.status ?? "pending"}</span>
          {it.meta?.lineage && (
            <>
              <span className="inbox-meta-sep">·</span>
              <span className="inbox-meta-muted">{it.meta.lineage}</span>
            </>
          )}
          {it.meta?.reason && (
            <>
              <span className="inbox-meta-sep">·</span>
              <span className="inbox-meta-muted" title={it.meta.reason}>
                {it.meta.reason}
              </span>
            </>
          )}
        </div>
      )}
      {(it.meta?.role_suggestion_blockers?.length ?? 0) > 0 && (
        <div className="inbox-blocker">
          {roleBlockerText(it.meta?.role_suggestion_blockers)}
        </div>
      )}
      {it.kind === "lesson" && (
        <div className="inbox-lesson-meta">
          {it.meta?.tags?.length ? (
            it.meta.tags.map((tag) => (
              <span className="inbox-meta-chip" key={tag}>#{tag}</span>
            ))
          ) : (
            <span className="inbox-meta-muted">无标签</span>
          )}
          <span className="inbox-meta-sep">·</span>
          <span className="inbox-meta-muted">repo={it.meta?.repo || "shared"}</span>
          {it.meta?.source_role && (
            <>
              <span className="inbox-meta-sep">·</span>
              <span className="inbox-meta-muted">提供者 {it.meta.source_role}</span>
            </>
          )}
        </div>
      )}
      {it.meta?.draft_kind === "role_suggestion" && (it.meta.suggested_roles?.length ?? 0) > 0 && (
        <div className="muted" style={{ marginBottom: 8 }}>
          {it.meta.apply_mode === "authorize" ? "请求角色：" : "建议角色："}
          {it.meta.suggested_roles!.map((role) => {
            const state = role.exists === false ? "待创建" : role.bound ? "已绑定" : "已存在待绑定";
            return `${role.display_name || role.slug}（${role.slug} · ${state}）`;
          }).join("、")}
          {it.meta.assessment ? ` · ${it.meta.assessment}` : ""}
        </div>
      )}
      {it.meta?.draft_kind === "workflow" && it.meta.template_mode && (
        <div className="muted" style={{ marginBottom: 8 }} data-testid="inbox-meeple-binding">
          Meeple→Role 绑定：
          {(it.meta.meeple_slots || []).map((slot) => {
            const role = it.meta?.meeple_role_binding?.[slot.meeple_key];
            return `${slot.label || slot.meeple_key}（${slot.meeple_key} → ${role || "未绑定"}）`;
          }).join("、") || "（无 Meeple）"}
        </div>
      )}
      {(it.kind === "gate" || it.kind === "decision") && (
        <div className="repo-draft-meta gate-inbox-meta">
          <span className={`gate-authority is-${it.meta?.authority || "human"}`}>
            {it.meta?.authority === "joint" ? "联合决策"
              : it.meta?.authority === "ai" ? "AI 决策" : "人工决策"}
          </span>
          <span className="muted">证据 {it.meta?.evidence_count ?? 0}</span>
          {(it.meta?.waiting_seconds ?? 0) > 0 && (
            <span className="muted">已等待 {Math.floor((it.meta?.waiting_seconds ?? 0) / 60)} 分钟</span>
          )}
          {it.meta?.recommendation?.decision && (
            <span className="muted">
              AI 建议：{it.meta.recommendation.decision === "approve" ? "通过" : it.meta.recommendation.decision}
            </span>
          )}
        </div>
      )}
      {it.kind === "draft" && it.meta?.draft_kind !== "role_suggestion" && (
        <div className="repo-draft-meta">
          {(it.meta?.tags?.length ?? 0) > 0 && (
            <span className="muted">标签：{it.meta!.tags!.join("、")}</span>
          )}
          {(it.meta?.knowledge_repos?.length ?? 0) > 0 && (
            <span className="repo-chips">
              {it.meta!.knowledge_repos!.map((repo) => (
                <span key={repo.repo} className="repo-chip repo-applied"
                  title={repo.reason ?? undefined}>
                  <span className="repo-chip-name">{repo.repo}</span>
                  <span className="repo-chip-meta">Cindy</span>
                </span>
              ))}
            </span>
          )}
          {it.meta?.binding_locked && <span className="repo-lock">已人工固定</span>}
        </div>
      )}
      {it.meta?.workflow_revision?.impact && (
        <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
          <strong>{it.meta.workflow_revision.impact.classification}</strong>
          {" · "}{it.meta.workflow_revision.impact.summary}
          {(it.meta.workflow_revision.impact.blocked_by?.length ?? 0) > 0 && (
            <> · 阻塞：{it.meta.workflow_revision.impact.blocked_by!
              .map((blocked) => `${blocked.step_id || "?"}(${blocked.status || "?"})`).join("、")}</>
          )}
        </div>
      )}
    </div>
  );
}
