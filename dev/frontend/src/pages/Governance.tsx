import { useEffect, useState } from "react";
import { api, type SandboxSelfCheck, type SandboxStatus } from "../api/client";
import { formatDateTime } from "../time";
import { InlineNotice, LoadingState, PageHeader } from "../components/ui";
import { confirmDialog } from "../components/dialogs";
import { useLiveRefresh } from "../useLiveRefresh";
import { queries } from "../queries";

interface AuditRow {
  created_at: string;
  role_slug: string | null;
  task_id: string | null;
  action: string;
  payload?: Record<string, unknown>;
}

function auditAction(row: AuditRow): string {
  const payload = row.payload || {};
  if (row.action === "feature.toggle") {
    return `功能开关 ${String(payload.key ?? "")} → ${payload.value ? "开启" : "关闭"}`;
  }
  if (row.action === "feature.reset") {
    return `功能开关 ${String(payload.key ?? "")} → 恢复默认${payload.value ? "开启" : "关闭"}`;
  }
  return row.action;
}

interface BudgetInfo {
  role: string | null;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  today_total_tokens: number;
  max_parallel_system?: number;
  max_parallel_runtime?: number;
  daily_token_budget?: number | null;
}

interface TokenRole {
  role: string;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
}

interface TokenSummary {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  today_total_tokens: number;
  by_role: TokenRole[];
}

const fmt = (n: number) => n.toLocaleString();
const pct = (ratio: number) => `${(ratio * 100).toFixed(1)}%`;

interface HitlSnapshot {
  open: {
    total: number;
    blocking: number;
    by_kind: Record<string, number>;
  };
  duplicate: { rate: number; extra_open: number };
  transfer: { rate: number; l3_ops: number; human_actions: number };
  autonomy: { rate: number; resolved: number; autonomous: number };
  orphan: { rate: number; open: number };
  noise: { rate: number; l4_open_notices: number; l4_in_main: number };
  sla: {
    rate: number;
    due: number;
    overdue: number;
    overdue_by_kind: Record<string, number>;
  };
}

interface NoiseProducer {
  producer: string;
  count: number;
  open: number;
  resolved: number;
}

interface HitlOps {
  id: string;
  object_type: string;
  object_id: string;
  action: string;
  title?: string;
  task_id?: string | null;
  created_at?: string | null;
}

interface HitlMetrics {
  metrics: HitlSnapshot;
  noise: { total: number; by_producer: NoiseProducer[] };
  l3_ops: HitlOps[];
}

export function Governance() {
  const [frozen, setFrozen] = useState(false);
  const [audit, setAudit] = useState<AuditRow[]>([]);
  const [tokens, setTokens] = useState<TokenSummary | null>(null);
  const [sandbox, setSandbox] = useState<SandboxStatus | null>(null);
  const [selfCheck, setSelfCheck] = useState<SandboxSelfCheck | null>(null);
  const [hitl, setHitl] = useState<HitlMetrics | null>(null);
  const [reconcile, setReconcile] = useState<
    Awaited<ReturnType<typeof api.getReconcile>> | null>(null);
  const [metrics, setMetrics] = useState<
    Awaited<ReturnType<typeof api.getSystemMetrics>> | null>(null);
  const [repairing, setRepairing] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [limits, setLimits] = useState({
    max_parallel_system: 6,
    max_parallel_runtime: 4,
    daily_token_budget: "",
  });
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);

  const refresh = async () => {
    try {
      const [f, b, a, t, s, r, h, m] = await Promise.all([
        queries.freeze(), api.getBudget(), api.listAudit(), queries.tokens(),
        api.getSandboxStatus(), api.getReconcile(), api.getHitlMetrics(),
        api.getSystemMetrics(),
      ]);
      setFrozen(f.frozen);
      setAudit(a as AuditRow[]);
      setTokens(t as TokenSummary);
      setSandbox(s);
      setReconcile(r);
      setHitl(h as unknown as HitlMetrics);
      setMetrics(m);
      const bb = b as BudgetInfo;
      setLimits({
        max_parallel_system: bb.max_parallel_system ?? 6,
        max_parallel_runtime: bb.max_parallel_runtime ?? 4,
        daily_token_budget: bb.daily_token_budget == null ? "" : String(bb.daily_token_budget),
      });
      setLoaded(true);
    } catch (e) {
      setError(String(e));
    }
  };

  const saveLimits = async () => {
    try {
      await api.updateBudget({
        max_parallel_system: Number(limits.max_parallel_system),
        max_parallel_runtime: Number(limits.max_parallel_runtime),
        daily_token_budget: limits.daily_token_budget,
      });
      setNotice("并行与预算设置已保存。");
      await refresh();
    } catch (e) {
      setError(String(e));
    }
  };

  useEffect(() => {
    refresh();
  }, []);

  useLiveRefresh(refresh, {
    topics: ["task"],
    tickMinGapMs: 15_000,
    pollMs: 60_000,
    initial: false,
  });

  const toggle = async () => {
    try {
      const r = frozen ? await api.resumeAll() : await api.freezeAll();
      setFrozen(r.frozen);
    } catch (e) {
      setError(String(e));
    }
  };

  const repair = async (action: string, label: string) => {
    const ok = await confirmDialog({
      title: `执行对账修复：${label}？`,
      message: "这是人工授权操作，会修改运行态并写入审计。只应清理已确认陈旧/过期的条目。",
      confirmLabel: "执行修复",
    });
    if (!ok) return;
    setRepairing(action);
    try {
      await api.repairReconcile(action);
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setRepairing(null);
    }
  };

  return (
    <div className="governance-page">
      <PageHeader kicker="GOVERNANCE" title="治理" />
      {error && <p className="error">{error}</p>}
      {notice && (
        <InlineNotice tone="success" onDismiss={() => setNotice(null)}>
          {notice}
        </InlineNotice>
      )}
      <div className="toolbar">
        <button onClick={toggle} className={frozen ? "danger" : ""}>
          {frozen ? "解除全场冻结" : "全场冻结"}
        </button>
        {tokens && (
          <span>
            累计 Token {fmt(tokens.total_tokens)}
            <span className="muted">（入 {fmt(tokens.input_tokens)} / 出 {fmt(tokens.output_tokens)}）</span>
          </span>
        )}
        {tokens && (
          <span className="muted">今日 {fmt(tokens.today_total_tokens)} tokens</span>
        )}
      </div>

      <section className="governance-limits hitl-health">
        <div className="governance-panel-head">
          <h2>HITL 健康</h2>
          {hitl && (
            <span className="muted">
              L1 {hitl.metrics.open.by_kind.l1_gate ?? 0} ·
              L2 {hitl.metrics.open.by_kind.l2_request ?? 0} ·
              L3 {hitl.metrics.open.by_kind.l3_ops ?? 0} ·
              L4 {hitl.metrics.open.by_kind.l4_notice ?? 0}
            </span>
          )}
        </div>
        {hitl ? (
          <>
            <p className="muted">
              待办 {hitl.metrics.open.total}（阻塞 {hitl.metrics.open.blocking}）·
              SLA 超时 {hitl.metrics.sla.overdue}/{hitl.metrics.sla.due}
              （{pct(hitl.metrics.sla.rate)}）·
              重复 {pct(hitl.metrics.duplicate.rate)} ·
              孤儿 {pct(hitl.metrics.orphan.rate)} ·
              自治 {pct(hitl.metrics.autonomy.rate)} ·
              噪音 {pct(hitl.metrics.noise.rate)} ·
              L3 转嫁 {pct(hitl.metrics.transfer.rate)}
            </p>
            {hitl.noise.by_producer.length > 0 && (
              <p className="muted">
                噪音来源：
                {hitl.noise.by_producer.slice(0, 3)
                  .map((p) => `${p.producer}×${p.count}`)
                  .join(" · ")}
              </p>
            )}
            <div className="table-scroll governance-table-scroll">
              <table className="board">
                <thead>
                  <tr><th>L3 运维待办</th><th>对象</th><th>任务</th><th>创建</th></tr>
                </thead>
                <tbody>
                  {hitl.l3_ops.length === 0 ? (
                    <tr><td colSpan={4} className="muted">无开放的 L3 运维待办。</td></tr>
                  ) : hitl.l3_ops.map((op) => (
                    <tr key={op.id}>
                      <td>{op.title || op.action}</td>
                      <td className="mono">{op.object_type}:{op.object_id}</td>
                      <td>{op.task_id ?? "—"}</td>
                      <td className="mono">
                        {op.created_at ? formatDateTime(op.created_at) : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        ) : (
          <p className="muted">加载中…</p>
        )}
      </section>

      <section className="governance-limits">
        <h2>系统指标</h2>
        {metrics ? (
          <>
            <p className="muted">
              RSS {metrics.rss_mib.toFixed(1)} MiB ·
              连接池 活跃 {metrics.pool.active}/{metrics.pool.limit}
              （打开 {metrics.pool.open}，空闲 {metrics.pool.idle}，等待 {metrics.pool.waiters}）·
              请求并发 {metrics.requests.active}（峰值 {metrics.requests.peak}，累计 {metrics.requests.total}）·
              页缓存 {metrics.pool.cache_size} KiB · mmap {metrics.pool.mmap_size_bytes} B
            </p>
            <p className="muted">
              {`调度 tick ${(metrics.scheduler?.last_tick_ms ?? 0).toFixed(1)} ms（运行 ${metrics.scheduler?.phases_run ?? 0} / 跳过 ${metrics.scheduler?.phases_skipped ?? 0}，phase ${Object.keys(metrics.scheduler?.phase_timings_ms ?? {}).length}） · SSE 订阅 ${metrics.sse?.subscribers ?? 0}（队列 ${metrics.sse?.queue_depth ?? 0}，丢弃 ${metrics.sse?.dropped ?? 0}，合并 ${metrics.sse?.coalesced ?? 0}） · 投递队列 ${metrics.delivery_queue?.totals?.in_memory ?? 0}（持久 ${metrics.delivery_queue?.totals?.persisted ?? 0}，背压 ${metrics.delivery_queue?.backpressure_total ?? 0}，重试 ${metrics.delivery_queue?.retries_total ?? 0}） · 主库 ${(metrics.database?.size_mib ?? 0).toFixed(1)} MiB（WAL ${(metrics.database?.wal_mib ?? 0).toFixed(1)} MiB） · 检查点库 ${(metrics.graph_database?.size_mib ?? 0).toFixed(1)} MiB（WAL ${(metrics.graph_database?.wal_mib ?? 0).toFixed(1)} MiB）`}
            </p>
            {metrics.pool.wait_count > 0 && (
              <p className="muted">
                连接池累计等待 {metrics.pool.wait_count} 次
                （{metrics.pool.wait_ms.toFixed(1)} ms）
              </p>
            )}
          </>
        ) : (
          <p className="muted">加载中…</p>
        )}
      </section>

      <section className="governance-limits">
        <h2>闸门上限</h2>
        <div className="toolbar">
          <label>系统并发
            <input
              type="number" min={0} value={limits.max_parallel_system}
              onChange={(e) => setLimits({ ...limits, max_parallel_system: Number(e.target.value) })}
            />
          </label>
          <label>运行时并发
            <input
              type="number" min={0} value={limits.max_parallel_runtime}
              onChange={(e) => setLimits({ ...limits, max_parallel_runtime: Number(e.target.value) })}
            />
          </label>
          <label>每日 Token 预算（留空=不限）
            <input
              type="number"
              min={0}
              step={1000}
              value={limits.daily_token_budget}
              onChange={(e) => setLimits({ ...limits, daily_token_budget: e.target.value })}
              placeholder="不限"
            />
          </label>
          <button onClick={saveLimits}>保存</button>
        </div>
      </section>

      <section className="governance-limits sandbox-status-panel">
        <h2>执行沙箱</h2>
        {sandbox ? (
          <>
            <div className="toolbar">
              <span>模式 <strong>{sandbox.mode}</strong></span>
              <span>标准档 <strong>{sandbox.standard.backend}</strong></span>
              <span className={sandbox.standard.capabilities.write_scope ? "muted" : "error"}>
                写范围 {sandbox.standard.capabilities.write_scope ? "已强制" : "未强制"}
              </span>
              <span className="muted">
                读拒绝 {sandbox.standard.capabilities.read_deny ? "开启" : "关闭"}
              </span>
              <button
                disabled={checking}
                onClick={() => {
                  setChecking(true);
                  api.runSandboxSelfCheck()
                    .then(setSelfCheck)
                    .catch((e) => setError(String(e)))
                    .finally(() => setChecking(false));
                }}
              >{checking ? "自检中…" : "重新自检"}</button>
              <button
                disabled={checking}
                title="忽略金丝雀缓存，真实启动目标运行时执行一次 Bash 工具调用"
                onClick={() => {
                  setChecking(true);
                  api.runSandboxSelfCheck(true)
                    .then(setSelfCheck)
                    .catch((e) => setError(String(e)))
                    .finally(() => setChecking(false));
                }}
              >{checking ? "金丝雀中…" : "强制金丝雀"}</button>
            </div>
            {sandbox.runtime_capabilities && (
              <p className={
                sandbox.runtime_capabilities.unavailable.length > 0 ? "error" : "muted"
              }>
                运行时金丝雀（
                {sandbox.runtime_capabilities.os} /{" "}
                {sandbox.runtime_capabilities.sandbox_backend}）：
                {sandbox.runtime_capabilities.runtimes.length === 0
                  ? "尚未注册运行时"
                  : sandbox.runtime_capabilities.runtimes.map((rt) => {
                    const state = rt.available ? "可用"
                      : rt.canary && !rt.canary.ok ? "不可用" : "未检查";
                    const detail = !rt.available && rt.canary?.detail
                      ? `（${rt.canary.detail}）` : "";
                    return `${rt.display_name}：${state}${detail}`;
                  }).join(" · ")}
              </p>
            )}
            <p className="muted">
              严格档（PoC/动态验证，可选）：
              {sandbox.strict.available
                ? sandbox.strict.backend
                : `未启用（${sandbox.strict.detail}）`}
            </p>
            <p className="muted">
              普通任务派发只需标准档运行时金丝雀通过；严格档仅用于 PoC/动态验证，未启用不会阻断普通任务派发。
            </p>
            {sandbox.strict.backend === "wsl_direct" && (
              <p className="muted">
                Windows 严格档使用 WSL2 直跑：/mnt 已隐藏，工具需预装，不做网络隔离。
              </p>
            )}
            {sandbox.warnings.length > 0 && (
              <p className="sandbox-warning">
                能力/模式提示：{sandbox.warnings.join(" · ")}
              </p>
            )}
            {selfCheck && (
              <p className={selfCheck.ok ? "muted" : "error"}>
                自检：{selfCheck.ok ? "通过" : "未通过"}
                {selfCheck.warnings.length > 0 ? ` · ${selfCheck.warnings.join(" · ")}` : ""}
              </p>
            )}
          </>
        ) : (
          <p className="muted">加载中…</p>
        )}
      </section>

      <section className="governance-limits">
        <div className="governance-panel-head">
          <h2>运行态对账</h2>
          <span className={reconcile?.ok ? "muted" : "error"}>
            {reconcile ? (reconcile.ok ? "无异常" : "有待处理项") : "加载中…"}
          </span>
        </div>
        {reconcile && (
          <>
            <p className="muted">
              过期角色 token {reconcile.counts.expired_role_tokens ?? 0} ·
              陈旧 run {reconcile.counts.stale_runs ?? 0} ·
              陈旧 workflow {reconcile.counts.stale_workflows ?? 0} ·
              旧上下文槽 {reconcile.counts.legacy_context_slots ?? 0} ·
              状态漂移 {reconcile.counts.state_drift ?? 0} ·
              缺失/禁用 runtime {reconcile.counts.missing_or_disabled_runtimes ?? 0}
            </p>
            <div className="toolbar">
              <button
                disabled={repairing !== null
                  || (reconcile.counts.expired_role_tokens ?? 0) === 0}
                onClick={() => repair("expired_tokens", "过期角色 token")}
              >
                {repairing === "expired_tokens" ? "处理中…" : "清理过期 token"}
              </button>
              <button
                disabled={repairing !== null
                  || (reconcile.counts.stale_runs ?? 0) === 0}
                onClick={() => repair("stale_runs", "陈旧 run")}
              >
                {repairing === "stale_runs" ? "处理中…" : "放弃陈旧 run"}
              </button>
              <button
                disabled={repairing !== null
                  || (reconcile.counts.stale_workflows ?? 0) === 0}
                onClick={() => repair("stale_workflows", "陈旧 workflow")}
              >
                {repairing === "stale_workflows" ? "处理中…" : "终止陈旧 workflow"}
              </button>
              <button
                disabled={repairing !== null
                  || (reconcile.counts.legacy_context_slots ?? 0) === 0}
                onClick={() => repair("legacy_context_slots", "旧上下文槽")}
              >
                {repairing === "legacy_context_slots" ? "处理中…" : "清理旧上下文槽"}
              </button>
              <button
                disabled={repairing !== null
                  || (reconcile.counts.state_drift ?? 0) === 0}
                onClick={() => repair("state_drift", "状态漂移")}
              >
                {repairing === "state_drift" ? "处理中…" : "修复状态漂移"}
              </button>
            </div>
            {(reconcile.counts.missing_or_disabled_runtimes ?? 0) > 0 && (
              <p className="error">
                缺失/禁用 runtime 只报告：请先补装/启用运行时，再重新对账。
              </p>
            )}
          </>
        )}
      </section>

      <div className="governance-panels">
        <section className="governance-panel">
          <div className="governance-panel-head">
            <h2>Token 消耗分解</h2>
            <span className="muted">总 {fmt(tokens?.total_tokens ?? 0)} tokens</span>
          </div>
          <div className="table-scroll governance-table-scroll">
            <table className="board">
              <thead>
                <tr><th>角色</th><th>输入</th><th>输出</th><th>总量</th></tr>
              </thead>
              <tbody>
                {(tokens?.by_role ?? []).length === 0 && (
                  !loaded ? (
                    <tr><td colSpan={4}><LoadingState label="正在加载 token 记录…" /></td></tr>
                  ) : (
                    <tr><td colSpan={4} className="muted">暂无 token 记录。</td></tr>
                  )
                )}
                {(tokens?.by_role ?? []).map((r) => (
                  <tr key={r.role}>
                    <td>{r.role}</td>
                    <td className="mono">{fmt(r.input_tokens)}</td>
                    <td className="mono">{fmt(r.output_tokens)}</td>
                    <td className="mono">{fmt(r.total_tokens)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        <section className="governance-panel">
          <div className="governance-panel-head">
            <h2>审计日志</h2>
            <span className="muted">{audit.length} 条</span>
          </div>
          <div className="table-scroll governance-table-scroll">
            <table className="board">
              <thead>
                <tr><th>时间</th><th>角色</th><th>任务</th><th>动作</th></tr>
              </thead>
              <tbody>
                {audit.length === 0 && (
                  !loaded ? (
                    <tr><td colSpan={4}><LoadingState label="正在加载审计记录…" /></td></tr>
                  ) : (
                    <tr><td colSpan={4} className="muted">暂无审计记录 —— 有认领/提交/评审等操作后这里会显示。</td></tr>
                  )
                )}
                {audit.map((a, i) => (
                  <tr key={i}>
                    <td className="mono">{formatDateTime(a.created_at)}</td>
                    <td>{a.role_slug ?? "—"}</td>
                    <td>{a.task_id ?? "—"}</td>
                    <td title={JSON.stringify(a.payload || {})}>{auditAction(a)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </div>
  );
}
