import { useCallback, useEffect, useState } from "react";
import { useLiveRefresh } from "../../../../shared/live/useLiveRefresh";
import { api, type KnowledgeStats } from "../../../../app/api";
import { EmptyState } from "../../../../shared/ui/ui";
import { formatDateTime } from "../../../../shared/ui/time";

function pct(value: number): string {
  return `${Math.round(value * 100)}%`;
}

export function KnowledgeStatsTab() {
  const [stats, setStats] = useState<KnowledgeStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setStats(await api.getKnowledgeStats());
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  useLiveRefresh(load, {
    topics: ["task", "proposal"],
    tickMinGapMs: 15_000,
    pollMs: 60_000,
    initial: false,
  });

  if (loading && !stats) return <p className="muted">加载中…</p>;
  if (!stats) {
    return (
      <div>
        {error && <p className="error">{error}</p>}
        <EmptyState icon="dashboard" title="暂无评估数据" hint="重启服务或稍后重试。" />
      </div>
    );
  }

  const totals = stats.totals;
  return (
    <div className="knowledge-stats">
      <div className="knowledge-scope-toolbar">
        <span className="muted">
          统计时间 {formatDateTime(stats.generated_at)}
        </span>
        <button type="button" className="small" onClick={() => void load()} disabled={loading}>
          {loading ? "刷新中…" : "刷新"}
        </button>
        {error && <span className="error">{error}</span>}
      </div>

      <div className="knowledge-stats-grid">
        <div className="knowledge-stat">
          <span>已批准频道知识</span>
          <strong>{totals.approved}</strong>
          <small>{totals.proposed} 条待批准</small>
        </div>
        <div className="knowledge-stat">
          <span>知识利用率（命中覆盖）</span>
          <strong>{pct(totals.hit_rate)}</strong>
          <small>{totals.used}/{totals.approved} 张卡被命中过</small>
        </div>
        <div className="knowledge-stat">
          <span>累计命中次数</span>
          <strong>{totals.hits}</strong>
          <small>平均每卡 {totals.avg_hits_per_card.toFixed(2)} 次</small>
        </div>
        <div className="knowledge-stat">
          <span>零命中</span>
          <strong>{totals.zero_hit}</strong>
          <small>尚未被任何任务命中</small>
        </div>
        <div className="knowledge-stat">
          <span>治理待处理</span>
          <strong>{totals.expired + totals.review_due + totals.conflicts}</strong>
          <small>
            过期 {totals.expired} · 复核 {totals.review_due} · 冲突 {totals.conflicts}
          </small>
        </div>
        <div className="knowledge-stat">
          <span>任务知识覆盖</span>
          <strong>{pct(stats.task_knowledge.coverage)}</strong>
          <small>
            {stats.task_knowledge.tasks_with_knowledge}/{stats.task_knowledge.tasks_total} 个任务
            · {stats.task_knowledge.active} 条知识
          </small>
        </div>
      </div>

      <h3 className="knowledge-list-title">频道知识命中情况</h3>
      {stats.channels.length === 0 ? (
        <EmptyState icon="book" title="暂无频道" hint="创建频道并写入频道知识后即可评估。" />
      ) : (
        <div className="table-scroll">
          <table className="knowledge-stats-table">
            <thead>
              <tr>
                <th>频道</th>
                <th>已批准</th>
                <th>被命中</th>
                <th>命中率</th>
                <th>命中次数</th>
                <th>任务数</th>
                <th>命中/任务</th>
                <th>零命中</th>
              </tr>
            </thead>
            <tbody>
              {stats.channels.map((row) => (
                <tr key={row.workspace_id}>
                  <td>
                    <a href={`/channels?channel=${encodeURIComponent(row.workspace_id)}&tab=knowledge`}>
                      {row.workspace_name}
                    </a>
                  </td>
                  <td>{row.approved}</td>
                  <td>{row.used}</td>
                  <td>{pct(row.hit_rate)}</td>
                  <td>{row.hits}</td>
                  <td>{row.tasks}</td>
                  <td>{row.hits_per_task.toFixed(2)}</td>
                  <td>{row.zero_hit}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h3 className="knowledge-list-title">其他作用域</h3>
      <div className="knowledge-stats-grid">
        <div className="knowledge-stat">
          <span>任务知识命中率</span>
          <strong>{pct(stats.task_knowledge.hit_rate)}</strong>
          <small>
            {stats.task_knowledge.used}/{stats.task_knowledge.active} 条命中过
            · 累计 {stats.task_knowledge.hits} 次 · 零命中 {stats.task_knowledge.zero_hit}
          </small>
        </div>
        <div className="knowledge-stat">
          <span>共享经验</span>
          <strong>{stats.lessons.approved}</strong>
          <small>
            命中率 {pct(stats.lessons.hit_rate)} · 累计 {stats.lessons.hits} 次
            · 零命中 {stats.lessons.zero_hit} · {stats.lessons.pending} 条待审
          </small>
        </div>
        <div className="knowledge-stat">
          <span>角色知识</span>
          <strong>{stats.role_knowledge.notes_total}</strong>
          <small>
            命中率 {pct(stats.role_knowledge.hit_rate)} · 累计 {stats.role_knowledge.hits} 次
            · 零命中 {stats.role_knowledge.zero_hit} · {stats.role_knowledge.roles_with_notes} 个角色
          </small>
        </div>
      </div>

      <p className="muted knowledge-stats-note">{stats.note}</p>
    </div>
  );
}
