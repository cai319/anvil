import { useEffect, useRef, useState } from "react";
import type { Schemas } from "../shared/api/http";
import { callOperation } from "../shared/api/generatedClient";
import { createRequestScope } from "../shared/data/requestScope";
import { formatDateTime } from "../shared/ui/time";
import { PageHeader } from "../shared/ui/ui";

type Entry = Schemas["DiagnosticEventOut"];
type Snapshot = Schemas["DiagnosticsOut"];
const sources = { system: "系统", scheduler: "调度器", task: "任务", runtime: "运行时与角色", frontend: "前端" };
const labels: Record<string, string> = {
  started: "服务启动", stopping: "服务停止", http: "接口请求", tick: "调度周期",
  scheduler_stalled: "调度器长时间未推进", scheduler_recovered: "调度器已恢复推进",
  tick_failed: "调度失败", phase_slow: "调度阶段耗时超限", phase_failed: "调度阶段失败",
  wake_result: "唤醒处理", advance_failed: "工作流推进失败", recovery_failed: "恢复扫描失败",
  transition: "任务状态变更", transition_skipped: "跳过状态变更", wake_queued: "唤醒入队",
  run_created: "创建运行", run_state: "运行状态变化", delivery_failed: "消息投递失败",
  circuit_open: "运行时熔断", render_failed: "页面渲染失败", script_error: "脚本错误",
  unhandled_rejection: "异步操作失败", network_error: "网络连接失败", http_error: "服务端请求失败",
  http_rejected: "请求被拒绝", request_ok: "请求成功", stream_connected: "实时连接建立",
  stream_disconnected: "实时连接中断",
};

export function groupEvents(items: Entry[]) {
  const groups = new Map<string, Entry[]>();
  for (const item of items) {
    const c = item.context;
    const key = JSON.stringify([item.level, item.source, item.event, c.task_id, c.workflow_id, c.role,
      c.phase, c.operation, c.status, c.step, c.reason, c.state, c.runtime]);
    const group = groups.get(key);
    if (group) group.push(item);
    else groups.set(key, [item]);
  }
  return [...groups.values()];
}

function Summary() {
  const [metrics, setMetrics] = useState<Schemas["SystemMetricsOut"]>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const scope = useRef(createRequestScope());
  const load = async () => {
    const request = scope.current.begin();
    setBusy(true);
    try {
      const result = await callOperation("get_metrics_api_v1_system_metrics_get", { signal: request.signal });
      if (request.isCurrent()) { setMetrics(result); setError(""); }
    } catch (e) {
      if (request.isCurrent()) setError(String(e));
    } finally {
      if (request.isCurrent()) setBusy(false);
    }
  };
  useEffect(() => {
    void load();
    return () => scope.current.cancel();
  }, []);
  const scheduler = metrics?.scheduler;
  const queue = metrics?.delivery_queue;
  return <section className="ops-summary" aria-label="系统快照">
    <header><h2>系统快照</h2>
      {metrics && <time>{formatDateTime(metrics.captured_at)}</time>}
      <button className="small" disabled={busy} onClick={load}>{busy ? "读取中…" : "刷新快照"}</button>
    </header>
    {error && <p role="alert" className="error">{error}</p>}
    {metrics && scheduler && queue && <dl>
      <div><dt>调度器</dt><dd>{!scheduler.enabled ? "未启用" : scheduler.stalled_phase ? "推进停滞" : scheduler.running ? "运行中" : "已停止"}</dd></div>
      <div><dt>最近调度耗时</dt><dd>{scheduler.last_tick_at ? Math.round(scheduler.last_tick_ms) + " ms" : "—"}</dd></div>
      <div><dt>队列饱和角色</dt><dd>{queue.totals?.saturated_roles ?? "—"}</dd></div>
      <div><dt>累计投递重试</dt><dd>{queue.retries_total}</dd></div>
      <div><dt>进程内存</dt><dd>{Math.round(metrics.rss_mib)} MiB</dd></div>
      <div><dt>当前阈值告警</dt><dd>{metrics.slo?.alerts?.length ?? "—"}</dd></div>
    </dl>}
    {scheduler?.stalled_phase && <p className="error">
      {scheduler.stalled_phase} 已连续 {Math.floor(scheduler.stall_seconds ?? 0)} 秒无进展。上方耗时为最近完成的一轮。
    </p>}
    {!!metrics?.slo?.alerts?.length && <details>
      <summary>查看触发的阈值</summary>
      {metrics.slo.alerts.map((item) => <p key={item.code}>{item.message || item.metric} · {item.value} / {item.threshold}</p>)}
    </details>}
  </section>;
}

function EventGroup({ rows }: { rows: Entry[] }) {
  const entry = rows[0];
  const c = entry.context;
  const detail = [c.phase, c.role, c.runtime, c.step, c.operation, c.status, c.state, c.reason].filter(Boolean).join(" · ");
  return <details className="ops-event">
    <summary>
      <time>{formatDateTime(entry.at)}</time>
      <b data-level={entry.level}>{entry.level}</b>
      <span>{sources[entry.source]}</span>
      <strong>{labels[entry.event] ?? entry.event}</strong>
      <span>{detail || c.task_id || "—"}</span>
      <span>× {rows.length}</span>
    </summary>
    {rows.map(({ id, at, context }) => <div className="ops-trace" key={id}>
      <time>{formatDateTime(at)}</time>
      {context.task_id && <a href={"/tasks/" + encodeURIComponent(context.task_id)}>任务 {context.task_id}</a>}
      {context.run_id && <a href={"/runs/" + encodeURIComponent(context.run_id)}>运行 {context.run_id}</a>}
      {context.workflow_id && <code>工作流 {context.workflow_id}</code>}
      {context.request_id && <code>请求 {context.request_id}</code>}
      {context.duration_ms && <span>{context.duration_ms} ms</span>}
    </div>)}
  </details>;
}

export function Diagnostics({ onAudit }: { onAudit: () => void }) {
  const [minimum, setMinimum] = useState<Entry["level"]>("WARNING");
  const [source, setSource] = useState<Entry["source"] | "">("");
  const [q, setQ] = useState("");
  const [data, setData] = useState<Snapshot>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const request = useRef(createRequestScope());
  useEffect(() => () => request.current.cancel(), []);
  const search = async () => {
    const ticket = request.current.begin();
    setBusy(true);
    setError("");
    setData(undefined);
    try {
      const result = await callOperation("get_diagnostics_api_v1_system_diagnostics_get", {
        query: { minimum, source: source || undefined, q: q.trim() || undefined, limit: 200 },
        signal: ticket.signal,
      });
      if (ticket.isCurrent()) setData(result);
    } catch (e) {
      if (ticket.isCurrent()) setError(String(e));
    } finally {
      if (ticket.isCurrent()) setBusy(false);
    }
  };
  const groups = data && groupEvents(data.items);
  return <div className="ops-page">
    <PageHeader kicker="OPERATIONS" title="运行日志"
      subtitle="按需检查调度、运行时与角色异常。快照和查询结果不会自动刷新。"
      actions={<button onClick={onAudit}>查看操作审计</button>} />
    <Summary />
    <form className="ops-search" onSubmit={(e) => { e.preventDefault(); void search(); }}>
      <h2>排查异常</h2>
      <fieldset disabled={busy} onChange={() => setData(undefined)}>
        <select aria-label="最低级别" value={minimum} onChange={(e) => setMinimum(e.target.value as Entry["level"])}>
          <option value="WARNING">警告及以上</option><option value="ERROR">错误及以上</option>
          <option value="CRITICAL">严重错误</option><option value="INFO">信息及以上</option>
          <option value="DEBUG">全部含调试</option>
        </select>
        <select aria-label="日志来源" value={source} onChange={(e) => setSource(e.target.value as typeof source)}>
          <option value="">全部来源</option>
          {Object.entries(sources).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
        <input type="search" aria-label="定位标识" placeholder="任务、运行、角色、步骤或请求 ID" value={q}
          maxLength={128} onChange={(e) => setQ(e.target.value)} />
        <button className="primary" type="submit">{busy ? "查询中…" : "查询记录"}</button>
      </fieldset>
    </form>
    {error && <p role="alert" className="error">{error}</p>}
    {data && groups && <>
      <p className="muted" role="status">
        {groups.length ? groups.length + " 组 · " + data.items.length + " 条" : "当前窗口没有匹配记录"}
        {" · 采集级别 " + data.level + " · 本进程最近 " + data.capacity + " 条中最多返回 200 条"}
        {data.archiving ? " · 已启用文件归档" : " · 仅内存"}
        {data.dropped > 0 && " · 文件写入丢失 " + data.dropped + " 条"}
      </p>
      {groups.map((rows) => <EventGroup key={rows[0].id} rows={rows} />)}
    </>}
    <details className="ops-help">
      <summary>调试级别与历史文件</summary>
      <p>查询只筛选已采集的记录。需要更细的调度轨迹时，在服务端将 ANVIL_LOG_LEVEL 设为 DEBUG 并重启，复现后恢复原级别。</p>
      <p>启用文件日志后，历史记录在服务端日志目录的 diagnostics.jsonl 及轮转副本中。可用请求 ID 对照 anvil.log。前端事件按批次送达，时间为服务端接收时间。</p>
    </details>
  </div>;
}
