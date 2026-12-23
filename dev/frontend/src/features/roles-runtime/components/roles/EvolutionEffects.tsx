import { useEffect, useState } from "react";
import { api } from "../../../../app/api";
import type { RoleVersion, RsiStatus } from "../../api/roles";

type Performance = NonNullable<RsiStatus["performance"]>;

export function EvolutionEffects({ slug, active, latest, versions }: {
  slug: string;
  active?: number;
  latest?: Performance;
  versions: RoleVersion[];
}) {
  const [version, setVersion] = useState(active);
  const [history, setHistory] = useState<Performance | null>(null);
  const [failed, setFailed] = useState(false);
  const current = version === active;
  useEffect(() => {
    if (current || version == null) return;
    const request = new AbortController();
    api.getVersionPerformance(slug, version, request.signal).then(
      data => { if (!request.signal.aborted) setHistory(data); },
      () => { if (!request.signal.aborted) setFailed(true); },
    );
    return () => request.abort();
  }, [slug, version, current]);

  const stats = current ? latest : history;
  const data = stats?.version === version ? stats : undefined;
  const samples = data?.steps;
  return (
    <section className="role-detail-section">
      <div className="role-section-head">
        <h3>演化效果</h3>
        {active != null && <select aria-label="查看版本效果" value={version} onChange={e => {
          setFailed(false);
          setHistory(null);
          setVersion(Number(e.target.value));
        }}>
          <option value={active}>v{active} · 当前演化版本</option>
          {versions.filter(v => v.version !== active && v.kind !== "config" && v.status !== "deleted")
            .map(v => <option key={v.version} value={v.version}>v{v.version} · {v.kind === "published" ? "发布快照" : "演化版本"} · {v.created_at.slice(0, 10)}</option>)}
        </select>}
        {data && <span className="muted">{data.tasks ?? 0} 个任务 · {data.runs ?? 0} 次运行</span>}
      </div>
      {data?.runs ? (
        <div className="role-metrics">
          {[
            ["任务成功率", data.tasks ? data.success_rate : null],
            ["步骤一次通过率", samples?.approved ? data.first_pass_yield : null],
            ["步骤返工率", samples?.total ? data.rework_step_rate : null],
            ["任务驳回率", data.tasks ? data.review_reject_rate : null],
          ].map(([label, rate]) => (
            <div className="role-metric" key={label}>
              <span>{label}</span>
              <strong>{typeof rate === "number" ? Math.round(rate * 100) + "%" : "—"}</strong>
            </div>
          ))}
        </div>
      ) : <p className="muted" role="status">
        {active == null ? "在演化设置中建立基线后，可跟踪版本效果。"
          : failed ? "无法读取该版本的效果，请稍后重试。"
          : !current && !history ? "正在读取版本效果…" : "暂无此版本的运行数据。"}
      </p>}
    </section>
  );
}
