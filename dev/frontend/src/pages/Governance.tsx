import { Hint } from "../shared/ui/Hint";
import { useEffect, useRef, useState } from "react";
import { api, type SandboxSelfCheck, type SandboxStatus } from "../app/api";
import { parseHitlMetrics, type HitlMetrics } from "../shared/api/governance";
import { formatDateTime } from "../shared/ui/time";
import { InlineNotice, LoadingState, PageHeader } from "../shared/ui/ui";
import { confirmDialog } from "../shared/ui/dialogs";
import { useLiveRefresh } from "../shared/live/useLiveRefresh";
import { queries } from "../app/queries";

const repairs = [
  ["expired_role_tokens", "expired_tokens", "过期角色令牌", "清理过期令牌", "删除已过期的角色登录凭据。不会退出人工账号，也不影响有效会话。"],
  ["stale_runs", "stale_runs", "陈旧运行", "放弃陈旧运行", "将仍未结束的陈旧运行标记为已放弃，不会自动重试。默认跳过等待人工处理的运行。"],
  ["stale_workflows", "stale_workflows", "陈旧工作流", "终止陈旧工作流", "终止仍在运行的陈旧工作流，关联任务可能一并关闭。默认跳过等待人工处理的工作流，请先核实进度。"],
  ["legacy_context_slots", "legacy_context_slots", "旧上下文槽", "清理旧上下文槽", "删除只保留旧步骤标识、没有有效步骤 ID 的角色会话关联。之后无法通过这些关联续接上下文。"],
  ["state_drift", "state_drift", "状态漂移", "修复状态漂移", "重新核对运行结果和调度状态，推进尚未同步的工作流，可能触发后续步骤。"],
  ["missing_or_disabled_runtimes", "", "缺失或停用的运行时", "查看运行时", "此项只报告异常。前往运行时页面检查安装路径和可用状态，修复后再回来核对。"],
] as const;

interface AuditRow {
  created_at: string;
  role_slug: string | null;
  task_id: string | null;
  action: string;
  payload?: Record<string, unknown>;
}

function auditAction(row: AuditRow): string {
  const payload = row.payload || {};
  if (row.action === "reminder.retired") return "归档已触发的一次性提醒";
  if (row.action === "reminder.daily_review_skipped") return "跳过每日复盘";
  if (row.action === "reminder") {
    const source = payload.source === "manual" ? "手动" : payload.source === "scheduled" ? "自动" : "";
    return source + "触发提醒" + (payload.removed ? " · 已删除一次性计划" : "");
  }
  if (row.action === "feature.toggle") {
    return `功能开关 ${String(payload.key ?? "")} → ${payload.value ? "开启" : "关闭"}`;
  }
  if (row.action === "feature.reset") {
    return `功能开关 ${String(payload.key ?? "")} → 恢复默认${payload.value ? "开启" : "关闭"}`;
  }
  return row.action;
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

function validCount(input: string) {
  const value = Number(input);
  return input !== "" && Number.isSafeInteger(value) && value >= 0;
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
  const [repairing, setRepairing] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [limits, setLimits] = useState({
    max_parallel_system: "6",
    max_parallel_runtime: "4",
    communication_reserve: undefined as string | undefined,
    daily_token_budget: "",
  });
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);

  const areas = [
    ["health", "人工待办"], ["budget", "并发与用量"], ["sandbox", "执行沙箱"],
    ["repair", "运行态对账"], ["audit", "审计日志"],
  ];
  const [area, setArea] = useState(() => {
    const initial = new URLSearchParams(window.location.search).get("tab");
    return areas.find(([key]) => key === initial)?.[0] ?? "health";
  });
  const editing = useRef(false);
  const [auditFilter, setAuditFilter] = useState(() =>
    new URLSearchParams(window.location.search).get("action") === "reminder" ? "reminder" : "");
  const [auditBusy, setAuditBusy] = useState(false);
  const [auditRevision, setAuditRevision] = useState(0);
  useEffect(() => {
    if (area !== "audit") return;
    let active = true;
    setAuditBusy(true);
    api.listAudit(auditFilter ? { action: auditFilter } : undefined).then(rows => { if (active) setAudit(rows as AuditRow[]); })
      .catch(e => { if (active) setError(String(e)); })
      .finally(() => { if (active) setAuditBusy(false); });
    return () => { active = false; };
  }, [area, auditRevision, auditFilter]);

  const refresh = async () => {
    try {
      const [f, b, t, s, r, h] = await Promise.all([
        queries.freeze(), api.getBudget(), queries.tokens(),
        api.getSandboxStatus(), api.getReconcile(), api.getHitlMetrics(),
      ]);
      setFrozen(f.frozen);
      setTokens(t as TokenSummary);
      setSandbox(s);
      setReconcile(r);
      setHitl(parseHitlMetrics(h));
      if (!editing.current) setLimits({
        max_parallel_system: String(b.max_parallel_system ?? 6),
        max_parallel_runtime: String(b.max_parallel_runtime ?? 4),
        communication_reserve: b.communication_reserve?.toString(),
        daily_token_budget: b.daily_token_budget == null ? "" : String(b.daily_token_budget),
      });
      setLoaded(true);
    } catch (e) {
      setError(String(e));
    }
  };

  const system = Number(limits.max_parallel_system);
  const runtime = Number(limits.max_parallel_runtime);
  const supportsReserve = limits.communication_reserve !== undefined;
  const reserve = Number(limits.communication_reserve ?? 0);
  const maxReserve = Math.max(0, Math.min(system, runtime) - 1);
  let limitError: string | null = null;
  if (!validCount(limits.max_parallel_system) || !validCount(limits.max_parallel_runtime)) {
    limitError = "系统并发与运行时并发须为非负整数。";
  } else if (!validCount(limits.communication_reserve ?? "0") || reserve > maxReserve) {
    limitError = maxReserve === 0
      ? "并发上限不超过 1 时，通信预留只能填 0。"
      : `通信预留须为 0 到 ${maxReserve} 的整数。`;
  }

  const editLimits = (patch: Partial<typeof limits>) => {
    editing.current = true;
    setNotice(null);
    setLimits(current => ({ ...current, ...patch }));
  };

  const saveLimits = async () => {
    if (!loaded || limitError) return;
    try {
      await api.updateBudget({
        max_parallel_system: system,
        max_parallel_runtime: runtime,
        ...(supportsReserve ? { communication_reserve: reserve } : {}),
        daily_token_budget: limits.daily_token_budget,
      });
      editing.current = false;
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

  const repair = async (action: string, label: string, help: string) => {
    const ok = await confirmDialog({
      title: `执行对账修复：${label}？`,
      message: help + " 本次操作将写入审计日志。",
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

      <nav className="tabs" aria-label="治理分区">
        {areas.map(([key, title]) => <button key={key} className={key === area ? "active" : ""}
          aria-pressed={key === area} onClick={() => {
            setArea(key);
            const url = new URL(window.location.href);
            url.searchParams.set("tab", key);
            window.history.replaceState(window.history.state, "", url);
          }}>{title}</button>)}
      </nav>

      {area === "health" && (<section className="governance-limits hitl-health">
        <div className="governance-panel-head">
          <h2>人工待办与响应情况</h2>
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
            <dl className="health-strip">
              <div><dt>待处理</dt><dd>{hitl.metrics.open.total}</dd></div>
              <div><dt>阻塞</dt><dd>{hitl.metrics.open.blocking}</dd></div>
              <div><dt>SLA 超时</dt><dd>{hitl.metrics.sla.overdue} / {hitl.metrics.sla.due}</dd></div>
              <div><dt>自治率</dt><dd>{pct(hitl.metrics.autonomy.rate)}</dd></div>
              <div><dt>噪音占比</dt><dd>{pct(hitl.metrics.noise.rate)}</dd></div>
            </dl>
            <details className="health-detail">
              <summary>查看分布与噪音来源</summary>
              <p>超时率 {pct(hitl.metrics.sla.rate)} · 重复 {pct(hitl.metrics.duplicate.rate)} ·
                孤儿 {pct(hitl.metrics.orphan.rate)} · L3 转嫁 {pct(hitl.metrics.transfer.rate)}</p>
            {hitl.noise.by_producer.length > 0 && (
              <p className="muted">
                噪音来源：
                {hitl.noise.by_producer.slice(0, 3)
                  .map((p) => `${p.producer}×${p.count}`)
                  .join(" · ")}
              </p>
            )}
            </details>
            <div className="table-scroll governance-table-scroll">
              <table className="records board">
                <thead>
                  <tr><th>L3 运维待办</th><th>对象</th><th>任务</th><th>创建</th></tr>
                </thead>
                <tbody>
                  {hitl.l3_ops.length === 0 ? (
                    <tr><td colSpan={4} className="muted">无开放的 L3 运维待办。</td></tr>
                  ) : hitl.l3_ops.map((op) => (
                    <tr key={op.id}>
                      <td data-label="L3 运维待办">{op.title || op.action}</td>
                      <td data-label="对象" className="mono">{op.object_type}:{op.object_id}</td>
                      <td data-label="任务">{op.task_id ?? "—"}</td>
                      <td data-label="创建" className="mono">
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
      </section>)}

      {area === "budget" && (<section className="governance-limits">
        <div className="governance-panel-head toolbar">
          <h2>并发上限与每日预算</h2>
          {supportsReserve && (
            <button type="button" onClick={() => editLimits({
              max_parallel_system: "9", max_parallel_runtime: "8", communication_reserve: "2",
            })}>填入预设 · 6 执行 + 2 通信</button>
          )}
        </div>
        <div className="toolbar">
          <label>系统并发
            <input
              type="number" min={0} value={limits.max_parallel_system} disabled={!loaded}
              onChange={e => editLimits({ max_parallel_system: e.target.value })}
            />
          </label>
          <label>运行时并发
            <input
              type="number" min={0} value={limits.max_parallel_runtime} disabled={!loaded}
              onChange={e => editLimits({ max_parallel_runtime: e.target.value })}
            />
          </label>
          {supportsReserve && (
            <label>通信预留
              <input
                type="number" min={0} max={maxReserve} step={1} value={limits.communication_reserve}
                aria-describedby="capacity-preview"
                onChange={e => editLimits({ communication_reserve: e.target.value })}
              />
            </label>
          )}
          <label>每日 Token 预算（留空=不限）
            <input
              type="number"
              min={0}
              step={1000}
              disabled={!loaded}
              value={limits.daily_token_budget}
              onChange={e => editLimits({ daily_token_budget: e.target.value })}
              placeholder="不限"
            />
          </label>
          <button disabled={!loaded || !!limitError} onClick={saveLimits}>保存</button>
        </div>
        {(limitError || supportsReserve) && (
          <p id="capacity-preview" className={limitError ? "error" : "muted"} aria-live="polite">
            {limitError ?? (reserve === 0
              ? "通信预留为 0 时，@ 回复与问题板交接采用弹性调度。"
              : `在各并发上限内为 @ 回复与问题板交接预留 ${reserve} 个槽位。普通工作流每个运行时最多 ${Math.min(system, runtime) - reserve} 个，全系统最多 ${system - reserve} 个。`)}
          </p>
        )}
      </section>)}

      {area === "sandbox" && (<section className="governance-limits sandbox-status-panel">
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
      </section>)}

      {area === "repair" && (<section className="governance-limits">
        <div className="governance-panel-head">
          <h2>运行态对账</h2>
          <span className={reconcile?.ok ? "muted" : "error"}>
            {reconcile ? (reconcile.ok ? "无异常" : "有待处理项") : "加载中…"}
          </span>
        </div>
        {reconcile && (
          <ul className="repair-items">
            {repairs.map(([key, action, label, button, help]) => {
              const count = reconcile.counts[key] ?? 0;
              return (
                <li key={key}>
                  <span>{label} <Hint text={help} /></span>
                  <strong className={count ? "error" : "muted"}>{count}</strong>
                  <span className="repair-action">
                    <span className="repair-help" id={key + "-help"}>{help}</span>
                    {action ? (
                      <button aria-describedby={key + "-help"} disabled={repairing !== null || !count}
                        onClick={() => repair(action, label, help)}>
                        {repairing === action ? "处理中…" : button}
                      </button>
                    ) : <a aria-describedby={key + "-help"} href="/runtimes">{button} ↗</a>}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </section>)}

      <>
        {area === "budget" && (<section className="governance-panel">
          <div className="governance-panel-head">
            <h2>Token 消耗分解</h2>
            <span className="muted">总 {fmt(tokens?.total_tokens ?? 0)} tokens</span>
          </div>
          <div className="table-scroll governance-table-scroll">
            <table className="records board">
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
                    <td data-label="角色">{r.role}</td>
                    <td data-label="输入" className="mono">{fmt(r.input_tokens)}</td>
                    <td data-label="输出" className="mono">{fmt(r.output_tokens)}</td>
                    <td data-label="总量" className="mono">{fmt(r.total_tokens)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>)}

        {area === "audit" && (<section className="governance-panel">
          <div className="governance-panel-head">
            <h2>审计日志</h2>
            <select aria-label="审计动作" value={auditFilter} style={{ width: "auto" }}
              onChange={e => { setAudit([]); setAuditFilter(e.target.value); }}>
              <option value="">全部动作</option>
              <option value="reminder">提醒触发</option>
              <option value="reminder.daily_review_skipped">复盘跳过</option>
              <option value="reminder.retired">历史提醒归档</option>
            </select>
            <span className="muted">{audit.length} 条　<button className="small" disabled={auditBusy} onClick={() => setAuditRevision(v => v + 1)}>刷新</button></span>
          </div>
          <div className="table-scroll governance-table-scroll">
            <table className="records board">
              <thead>
                <tr><th>时间</th><th>角色</th><th>任务</th><th>动作</th></tr>
              </thead>
              <tbody>
                {audit.length === 0 && (
                  auditBusy ? (
                    <tr><td colSpan={4}><LoadingState label="正在加载审计记录…" /></td></tr>
                  ) : (
                    <tr><td colSpan={4} className="muted">暂无审计记录 —— 有认领/提交/评审等操作后这里会显示。</td></tr>
                  )
                )}
                {audit.map((a, i) => (
                  <tr key={i}>
                    <td data-label="时间" className="mono">{formatDateTime(a.created_at)}</td>
                    <td data-label="角色">{a.role_slug ?? "—"}</td>
                    <td data-label="任务">{a.task_id ?? "—"}</td>
                    <td data-label="动作">
                      {a.action.startsWith("reminder") && a.payload?.reminder_id ? (
                        <details>
                          <summary>{auditAction(a)}</summary>
                          提醒 · {String(a.payload.reminder_id)}
                          {a.payload.run_id ? <div>运行 · <a href={"/runs/" + encodeURIComponent(String(a.payload.run_id))}>{String(a.payload.run_id)}</a></div> : null}
                          {a.payload.reason ? <div>原因 · {String(a.payload.reason)}</div> : null}
                        </details>
                      ) : <span title={JSON.stringify(a.payload || {})}>{auditAction(a)}</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>)}
      </>
    </div>
  );
}
