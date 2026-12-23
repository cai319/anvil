import { useEffect, useState } from "react";
import { Diagnostics } from "./Diagnostics";
import { api } from "../app/api";
import { formatDateTime } from "../shared/ui/time";
import { EmptyState, LoadingState, PageHeader } from "../shared/ui/ui";
import { stripInternalMarkers } from "../shared/domain/internalMarkers";
import { Icon } from "../shared/ui/Icon";

/** 活动历史：完整审计记录（实时看板只显示最近 30 分钟，历史集中在这里）。 */

interface AuditRow {
  id: number;
  role_slug: string | null;
  task_id: string | null;
  action: string;
  payload: Record<string, unknown>;
  created_at: string;
}

const ACTION_OPTIONS = [
  "", "claim", "unclaim", "submit", "review", "wake", "starvation",
  "cancel", "reopen", "delete", "lease_expired", "plan",
];

const ACTION_LABEL: Record<string, string> = {
  claim: "认领",
  unclaim: "放弃",
  submit: "提交",
  review: "评审",
  wake: "唤醒",
  starvation: "饥饿升级",
  cancel: "人工终止",
  reopen: "重新打开",
  delete: "删除",
  lease_expired: "租约过期",
  plan: "规划",
  "template.create": "新建模板",
  "template.save_draft": "保存模板草稿",
  "template.delete": "删除模板",
  "template.import": "导入模板",
  "template.publish": "发布模板",
  "template.migrate": "迁移模板",
  "template.rollback": "回滚模板",
  "sandbox.instance.spawned": "启动沙箱实例",
  "sandbox.instance.exited": "沙箱实例退出",
  "sandbox.self_check": "沙箱自检",
  reminder: "提醒触发",
  "context.routing": "上下文路由",
  "finding.create": "创建问题",
  "finding.submit": "提交问题",
  "finding_board.enable": "启用问题板",
  "finding_board.complete": "问题板结单",
  "finding_board.reviewers_add": "添加问题板评审人",
  "task.assign_existing": "指派已有角色",
  "task.knowledge_bind": "绑定知识库",
  "task.knowledge_bind_cindy": "绑定知识库（Cindy）",
  "task.tags_cindy": "更新任务标签",
  "board.approve": "草案批准",
  "board.reject": "草案驳回",
  "session.context_digest": "上下文摘要",
  "session.model_switch": "切换会话模型",
  "step_nudge": "步骤催办",
  "queue.delivery_failed": "队列投递失败",
  "queue.dropped": "队列条目丢弃",
};

const ACTION_TONE: Record<string, string> = {
  submit: "yellow",
  review: "green",
  cancel: "red",
  delete: "red",
  lease_expired: "red",
  reopen: "orange",
  claim: "orange",
  wake: "orange",
  starvation: "orange",
  plan: "gray",
  unclaim: "gray",
  "template.create": "gray",
  "template.save_draft": "gray",
  "template.delete": "red",
  "template.import": "gray",
  "template.publish": "green",
  "template.migrate": "gray",
  "template.rollback": "orange",
  "sandbox.instance.spawned": "gray",
  "sandbox.instance.exited": "gray",
  "sandbox.self_check": "gray",
  reminder: "orange",
  "context.routing": "gray",
  "finding.create": "orange",
  "finding.submit": "yellow",
  "finding_board.enable": "green",
  "finding_board.complete": "green",
  "finding_board.reviewers_add": "gray",
  "task.assign_existing": "orange",
  "task.knowledge_bind": "gray",
  "task.knowledge_bind_cindy": "gray",
  "task.tags_cindy": "gray",
  "board.approve": "green",
  "board.reject": "red",
  "session.context_digest": "gray",
  "session.model_switch": "gray",
  "step_nudge": "orange",
  "queue.delivery_failed": "red",
  "queue.dropped": "red",
};

export function ActivityHistory() {
  const [audit, setAudit] = useState(false);
  return audit ? <Audit onBack={() => setAudit(false)} /> : <Diagnostics onAudit={() => setAudit(true)} />;
}

function Audit({ onBack }: { onBack: () => void }) {
  const [rows, setRows] = useState<AuditRow[]>([]);
  const [role, setRole] = useState("");
  const [action, setAction] = useState("");
  const [limit, setLimit] = useState(200);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [loaded, setLoaded] = useState(false);

  const load = () => {
    setLoading(true);
    api.listAudit({ limit, role: role.trim() || undefined, action: action || undefined })
      .then((r) => { setRows(r as AuditRow[]); setError(null); })
      .catch((e) => setError(String(e)))
      .finally(() => { setLoading(false); setLoaded(true); });
  };

  useEffect(load, [limit]);

  const describe = (p: Record<string, unknown>) => {
    if (!p || Object.keys(p).length === 0) return "";
    if (p.summary) return `summary: ${String(p.summary).slice(0, 60)}`;
    if (p.message) return stripInternalMarkers(String(p.message)).slice(0, 60);
    if (p.body) return stripInternalMarkers(String(p.body)).slice(0, 60);
    if (p.approve !== undefined) return p.approve ? "通过" : "驳回";
    if (p.reason) return String(p.reason).slice(0, 60);
    return JSON.stringify(p).slice(0, 60);
  };

  return (
    <div className="session">
      <PageHeader kicker="AUDIT" title="操作审计" actions={<button onClick={onBack}>返回运行日志</button>} />
      <div className="toolbar" style={{ flexWrap: "wrap", gap: 8 }}>
        <input placeholder="角色 slug（可选）" aria-label="角色 slug"
          value={role} onChange={(e) => setRole(e.target.value)}
          style={{ width: 160 }} />
        <select value={action} aria-label="动作筛选" onChange={(e) => setAction(e.target.value)}>
          {ACTION_OPTIONS.map((a) => (
            <option key={a} value={a}>{a ? (ACTION_LABEL[a] ?? a) : "全部动作"}</option>
          ))}
        </select>
        <select value={limit} aria-label="记录条数" onChange={(e) => setLimit(Number(e.target.value))}>
          <option value={200}>200 条</option>
          <option value={500}>500 条</option>
          <option value={1000}>1000 条</option>
        </select>
        <button className="primary" onClick={load} disabled={loading}>{loading ? "加载中…" : "查询"}</button>
        <span className="spacer" />
        <a className="muted" href="/"><Icon name="chevron-left" /> 返回任务大厅</a>
      </div>

      {error && <p className="error">{error}</p>}
      {!loaded && <LoadingState label="正在加载活动记录…" />}
      {loaded && rows.length === 0 && (
        <EmptyState icon="clock" title="没有匹配的活动记录"
          hint="调整角色或动作筛选后再查询。" />
      )}

      <div className="table-scroll">
      <table className="records history-table">
        <thead>
          <tr><th>时间</th><th>角色</th><th>动作</th><th>任务</th><th>详情</th></tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              <td data-label="时间" className="mono">{formatDateTime(r.created_at)}</td>
              <td data-label="角色">{r.role_slug ?? "—"}</td>
              <td data-label="动作">
                <span className={`badge tone-${ACTION_TONE[r.action] ?? "gray"}`}>
                  {ACTION_LABEL[r.action] ?? r.action}
                </span>
              </td>
              <td data-label="任务">{r.task_id ? <a href={`/tasks/${r.task_id}`}>{r.task_id.slice(0, 8)}</a> : "—"}</td>
              <td data-label="详情" className="muted">{describe(r.payload)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
    </div>
  );
}
