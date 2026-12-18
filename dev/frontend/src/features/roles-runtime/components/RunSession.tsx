import { useEffect, useState } from "react";
import { api, type Run, type RunSandbox, type TimelineEvent } from "../../../app/api";
import { useLiveRefresh } from "../../../shared/live/useLiveRefresh";
import { formatClock, formatDateTime, parseTime, useNow } from "../../../shared/ui/time";
import { Icon } from "../../../shared/ui/Icon";
import { ErrorNotice } from "../../../shared/ui/ErrorNotice";
import { confirmDialog } from "../../../shared/ui/dialogs";
import { HEADER_ONLY_RUN_LOG_HINT, isHeaderOnlyRunLog } from "../model/runLog";
import { runStatusLabel } from "../../../shared/domain/statusPresentation";

function fmtDuration(start: string | null, end: string | null, now = Date.now()): string {
  const a = parseTime(start);
  if (!a) return "—";
  const b = parseTime(end)?.getTime() ?? now;
  const s = Math.max(0, Math.round((b - a.getTime()) / 1000));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

function sandboxBackendLabel(backend: string | null): string {
  const labels: Record<string, string> = {
    seatbelt: "Seatbelt",
    windows_job: "Windows Job",
    host: "Host（无隔离）",
    docker: "Docker",
    wsl_direct: "WSL2 直跑",
    wsl_bwrap: "WSL + bwrap",
  };
  return backend ? labels[backend] || backend : "未绑定";
}

export function RunSession({ id }: { id: string }) {
  const [run, setRun] = useState<Run | null>(null);
  const [timeline, setTimeline] = useState<TimelineEvent[]>([]);
  const [snapshot, setSnapshot] = useState<Record<string, unknown> | null>(null);
  const [log, setLog] = useState<{ exists: boolean; content: string } | null>(null);
  const [sandbox, setSandbox] = useState<RunSandbox | null>(null);
  const [error, setError] = useState<string | null>(null);
  const now = useNow(30_000); // 运行时长按系统当前时间刷新

  const refresh = () =>
    Promise.all([
      api.getRun(id), api.getRunTimeline(id), api.getRunSnapshot(id),
      api.getRunLog(id), api.getRunSandbox(id),
    ])
      .then(([r, tl, snap, lg, sb]) => {
        setRun(r);
        setTimeline(tl);
        setSnapshot(snap);
        setLog(lg);
        setSandbox(sb);
        // 成功加载后清除旧的瞬时错误，页面可自愈。
        setError(null);
      })
      .catch((e) => setError(String(e)));

  useEffect(() => {
    refresh();
  }, [id]);

  useLiveRefresh(refresh, {
    topics: ["task", "tick"],
    tickMinGapMs: 10_000,
    pollMs: 30_000,
    initial: false,
  });

  // 首次加载失败也保留外壳并给出重试，而不是整页错误/永久加载中。
  if (!run) {
    return (
      <div className="session">
        <p className="session-back"><a href="/"><Icon name="chevron-left" /> 任务大厅</a></p>
        {error
          ? <ErrorNotice message={error} onRetry={() => { setError(null); void refresh(); }} />
          : <p className="muted">加载中…</p>}
      </div>
    );
  }

  return (
    <div className="session">
      {error && (
        <ErrorNotice message={error} onRetry={() => { setError(null); void refresh(); }} />
      )}
      <p className="session-back">
        <a href={`/agents/${run.role_slug}`}><Icon name="chevron-left" /> {run.role_slug}</a>
      </p>

      <div className="session-head">
        <div className="session-title">
          <h1 className="mono">run {run.id.slice(0, 8)}</h1>
          <span
            className={`status status-${run.status}`}
            title={run.status === "projecting"
              ? "正在把角色说明、任务上下文、知识库和工具配置写入工作区"
              : undefined}
          >{runStatusLabel(run.status)}</span>
          {run.failure_class && (
            <span className="badge badge-in_progress"
              title={run.failure_message || "失败分类（P0-4）"}>
              {run.failure_class === "runtime_env_error"
                ? "运行时环境错误（修复后可重试）" : run.failure_class}
            </span>
          )}
          {run.status === "suspended" && run.suspend_kind && (
            <span className="badge badge-in_progress" title="挂起分类">
              {run.suspend_kind === "waiting_human"
                ? "等待人工回复（不自动恢复）"
                : run.suspend_kind === "environment"
                  ? "环境异常（修复后可恢复）"
                  : run.suspend_kind === "system_restart"
                    ? "后端重启（自动恢复）"
                    : "系统挂起（可恢复）"}
            </span>
          )}
        </div>
        <div className="session-meta">
          <span>角色 <a href={`/agents/${run.role_slug}`}>{run.role_slug}</a></span>
          {run.task_id && <span>任务 <a href={`/tasks/${run.task_id}`}>{run.task_id}</a></span>}
          <span className="mono muted">{formatDateTime(run.started_at)}</span>
          <span className="muted">{fmtDuration(run.started_at, run.ended_at, now)}</span>
        </div>
        <div className="session-meta">
          <span className="muted mono">session {run.native_session_id ?? "—"}</span>
          <span className="muted mono">worktree {run.worktree_path ?? "—"}</span>
        </div>
      </div>

      {sandbox && sandbox.instance && (
        <div className="sandbox-card">
          <div className="sandbox-card-head">
            <span className="sandbox-badge">{sandboxBackendLabel(sandbox.backend)}</span>
            <span className="muted">
              profile {sandbox.profile ?? "standard"} · 网络 {sandbox.network === "host" ? "宿主" : sandbox.network}
            </span>
            {sandbox.exit_reason && (
              <span className="muted mono">退出 {sandbox.exit_reason}</span>
            )}
            <span className="muted mono">{sandbox.instance.id.slice(0, 12)}</span>
          </div>
          <div className="sandbox-card-meta">
            <span>峰值 RSS {sandbox.peak.rss_mib ?? "—"} MiB</span>
            <span>进程 {sandbox.peak.pids ?? "—"}</span>
            {sandbox.peak.disk_mib != null && <span>磁盘 {sandbox.peak.disk_mib} MiB</span>}
            <span>状态 {sandbox.instance.status}</span>
          </div>
          {!sandbox.capabilities.write_scope && (
            <p className="sandbox-warning">
              当前后端未强制工作区写范围；能力缺口与残余风险见治理页。
            </p>
          )}
        </div>
      )}

      {run.status === "projecting" && (
        <p className="muted">
          准备中：正在把角色说明、任务上下文、知识库和工具配置写入工作区，完成后会自动启动角色进程。
        </p>
      )}

      <div className="toolbar">
        <button onClick={() => api.restartRun(id).then(refresh).catch((e) => setError(String(e)))}>重启进程（保留上下文）</button>
        <button onClick={() => {
          void confirmDialog({
            title: "重置会话？",
            message: "会丢弃当前对话上下文，保留 MEMORY.md 与 notes。",
            confirmLabel: "重置会话",
            danger: true,
          }).then((ok) => {
            if (ok) void api.sessionResetRun(id).then(refresh)
              .catch((e) => setError(String(e)));
          });
        }}>重置会话（新上下文）</button>
        <button
          className="danger"
          onClick={() => {
            void confirmDialog({
              title: "全量重置？",
              message: "会清空该角色的 MEMORY.md 与 notes（自动先备份 home），不可撤销。",
              confirmLabel: "全量重置",
              danger: true,
            }).then((ok) => {
              if (ok) void api.fullResetRun(id).then(refresh)
                .catch((e) => setError(String(e)));
            });
          }}
        >全量重置（清记忆）</button>
        <button className="danger" onClick={() => {
          void confirmDialog({
            title: "释放进程？",
            message: "会中止当前运行，任务可在会话保留后重新唤醒。",
            confirmLabel: "释放进程",
            danger: true,
          }).then((ok) => {
            if (ok) void api.releaseRun(id).then(refresh)
              .catch((e) => setError(String(e)));
          });
        }}>释放进程</button>
      </div>
      <p className="muted">
        失败后如果怀疑上下文污染，用「重置会话」；只想重启进程但保留上下文，用「重启进程」。
      </p>

      <section>
        <h2 className="pane-title">生命周期</h2>
        {timeline.length === 0 && <p className="muted">无迁移事件。</p>}
        <ul className="run-timeline">
          {timeline.map((e) => (
            <li key={e.key}>
              <span className={`status status-${String(e.payload.status)}`}>{runStatusLabel(String(e.payload.status))}</span>
              <span className="mono muted">{formatClock(e.ts)}</span>
              {e.payload.prev ? <span className="muted">由 {runStatusLabel(String(e.payload.prev))}</span> : null}
            </li>
          ))}
        </ul>
      </section>

      <section>
        <h2 className="pane-title">输出日志（stdout/stderr）</h2>
        {!log?.exists ? (
          <p className="muted">无日志内容。</p>
        ) : isHeaderOnlyRunLog(log.content) ? (
          <>
            <p className="muted">{HEADER_ONLY_RUN_LOG_HINT}</p>
            <pre className="run-log">{log.content}</pre>
          </>
        ) : (
          <pre className="run-log">{log.content}</pre>
        )}
      </section>

      <details className="session-details">
        <summary>配置快照（profile snapshot）</summary>
        <pre className="run-log">{JSON.stringify(snapshot ?? {}, null, 2)}</pre>
      </details>
    </div>
  );
}
