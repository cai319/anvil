import { useEffect, useState } from "react";
import { api, type Role, type RoleRuntimeStatus, type RunSummary, type Task } from "../api/client";
import { queries } from "../queries";
import { useLiveRefresh } from "../useLiveRefresh";
import { formatClock, parseTime, useNow } from "../time";
import { RoleAvatar } from "../components/RoleAvatar";
import { Icon } from "../components/Icon";
import { ErrorNotice } from "../components/ErrorNotice";
import { globalRoleState } from "../roleStatus";
import { runStatusLabel } from "../statusPresentation";

function fmtDuration(start: string | null, end: string | null, now = Date.now()): string {
  const a = parseTime(start);
  if (!a) return "—";
  const b = parseTime(end)?.getTime() ?? now;
  const s = Math.max(0, Math.round((b - a.getTime()) / 1000));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

export function AgentSessions({ slug }: { slug: string }) {
  const [role, setRole] = useState<Role | null>(null);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [tasks, setTasks] = useState<Map<string, Task>>(new Map());
  const [runtime, setRuntime] = useState<RoleRuntimeStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const now = useNow(30_000); // 运行时长按系统当前时间刷新

  const refresh = () =>
    Promise.all([api.getRole(slug), api.listRoleRuns(slug), queries.tasks()])
      .then(([r, rns, ts]) => {
        setRole(r);
        setRuns(rns);
        setTasks(new Map(ts.map((t) => [t.id, t])));
        // 成功加载后清除旧的瞬时错误，页面可自愈。
        setError(null);
      })
      .catch((e) => setError(String(e)))
      .finally(() => {
        api.getRoleRuntime(slug).then(setRuntime).catch(() => {});
      });

  useEffect(() => {
    refresh();
  }, [slug]);

  useLiveRefresh(refresh, {
    topics: ["task", "tick"],
    tickMinGapMs: 10_000,
    pollMs: 30_000,
    initial: false,
  });

  // 首次加载失败也保留外壳并给出重试，而不是整页错误/永久加载中。
  if (!role) {
    return (
      <div className="session">
        <p className="session-back"><a href="/"><Icon name="chevron-left" /> 任务大厅</a></p>
        {error
          ? <ErrorNotice message={error} onRetry={() => { setError(null); void refresh(); }} />
          : <p className="muted">加载中…</p>}
      </div>
    );
  }

  // 全局角色状态：只看角色整体是否在工作，历史 run 不单独染色。
  const latestRun = [...runs]
    .sort((a, b) => String(b.started_at ?? "").localeCompare(String(a.started_at ?? "")))[0];
  const header = runtime
    ? globalRoleState({ runtime, latestRunStatus: latestRun?.status ?? null })
    : {
      key: "loading", label: "加载中", tone: "gray" as const,
      detail: "状态加载中…", title: "加载中 · 状态加载中…",
      queued: 0, workingHere: false, busyElsewhere: false,
    };

  return (
    <div className="session">
      {error && (
        <ErrorNotice message={error} onRetry={() => { setError(null); void refresh(); }} />
      )}
      <p className="session-back"><a href="/"><Icon name="chevron-left" /> 任务大厅</a></p>

      <div className="session-head">
        <div className="session-title">
          <RoleAvatar
            slug={slug}
            name={role.display_name}
            avatar={role.avatar}
            color={role.avatar_color}
            size={34}
            tone={header.tone}
            label={`${role.display_name} · ${header.label}`}
          />
          <h1>{role.display_name}</h1>
          <span className={`status-light ${header.tone}`} title={`${header.label} · ${header.detail}`} />
        </div>
        <div className="session-meta">
          <span className="mono">{slug}</span>
          <span className="muted">home {role.home_path}</span>
          <span>执行会话 {runs.length} 次</span>
          {runtime && typeof runtime.rss_mib === "number" && runtime.rss_mib > 0 && (
            <span title="角色进程树当前常驻内存（仅人类可见）">
              RSS {runtime.rss_mib.toFixed(1)} MiB
            </span>
          )}
          {runtime && typeof runtime.consecutive_turns === "number"
            && runtime.consecutive_turns > 0 && (
            <span title="当前角色进程连续完成的轮次">
              连续轮次 {runtime.consecutive_turns}
              {typeof runtime.max_consecutive_turns === "number"
                && runtime.max_consecutive_turns > 0
                ? ` / ${runtime.max_consecutive_turns}` : ""}
            </span>
          )}
          {runtime && typeof runtime.queue_len === "number" && runtime.queue_len > 0 && (
            <span title="角色待处理队列深度">队列 {runtime.queue_len}</span>
          )}
        </div>
      </div>

      <section>
        <h2 className="pane-title">执行历史（session）</h2>
        {runs.length === 0 && <p className="muted empty">该角色还没有任何执行会话 —— 有任务被派发/认领后这里会显示它的每次运行。</p>}
        {runs.map((r) => {
          const t = r.task_id ? tasks.get(r.task_id) : null;
          return (
            <a className="run-row" href={`/runs/${r.id}`} key={r.id}>
              <span className={`status status-${r.status}`}>{runStatusLabel(r.status)}</span>
              <span className="run-row-task">{t ? t.title : (r.task_id ?? "无任务")}</span>
              <span className="muted mono">{r.id.slice(0, 8)}</span>
              <span className="muted mono">{formatClock(r.started_at)}</span>
              <span className="muted">{fmtDuration(r.started_at, r.ended_at, now)}</span>
            </a>
          );
        })}
      </section>
    </div>
  );
}
