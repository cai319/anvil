import { useCallback, useEffect, useRef, useState } from "react";
import {
  api, type Finding, type FindingBoard, type FindingExportResult,
  type FindingSchema, type FindingSummary, type IssueTrackerSettings,
} from "../../../app/api";
import { isPageVisible, useLiveRefresh } from "../../../shared/live/useLiveRefresh";
import { isAbortError } from "../../../shared/api/requestControl";
import { createRequestScope } from "../../../shared/data/requestScope";
import { matchesTaskEvent } from "../../../shared/live/refreshCoordinator";
import { FindingDrawer, FINDING_STATUS_LABEL, riskLabel, severityLabel, sortFindings } from "./FindingDrawer";
import { Icon } from "../../../shared/ui/Icon";
import { confirmDialog, promptDialog } from "../../../shared/ui/dialogs";
import { boardCompletionState, boardDisplayState } from "../model/issueBoard";
import { formatDateTime } from "../../../shared/ui/time";
import {
  DEFAULT_LIST_LIMIT,
  DEFAULT_LIST_STEP,
  growWindowLimit,
  headWindow,
} from "../../../shared/data/listWindow";

const STATUS_FILTERS: { key: string; label: string }[] = [
  { key: "", label: "全部状态" },
  { key: "submitted", label: "待确认" },
  { key: "confirmed", label: "已确认真实" },
  { key: "false_positive", label: "误报" },
  { key: "changes_requested", label: "需重新评估" },
  { key: "draft", label: "草稿" },
  { key: "withdrawn", label: "已撤回" },
];

const SEVERITY_FILTERS: { key: string; label: string }[] = [
  { key: "", label: "全部等级" },
  { key: "critical", label: "严重" },
  { key: "high", label: "高" },
  { key: "medium", label: "中" },
  { key: "low", label: "低" },
  { key: "info", label: "提示" },
];

/** 任务问题板：展示审查者填写的 finding，并由自然人逐条确认。 */
export function TaskFindingBoard({
  taskId, taskVersion, onChanged, initialFindingId, onSummary, terminal = false,
}: {
  taskId: string;
  taskVersion?: string | null;
  onChanged: () => void;
  initialFindingId?: string | null;
  /** 把 listFindings 返回的 summary 上送父级，避免父级再发一次 getFindingSummary。 */
  onSummary?: (summary: FindingSummary) => void;
  /** 终态任务停止轮询，只保留 finding SSE 事件补拉。 */
  terminal?: boolean;
}) {
  const [items, setItems] = useState<Finding[]>([]);
  const [summary, setSummary] = useState<FindingSummary | null>(null);
  const [schema, setSchema] = useState<FindingSchema | null>(null);
  const [status, setStatus] = useState("");
  const [severity, setSeverity] = useState("");
  const [riskType, setRiskType] = useState("");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<string | null>(initialFindingId || null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [tracker, setTracker] = useState<IssueTrackerSettings | null>(null);
  const [trackerError, setTrackerError] = useState<string | null>(null);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [exportResult, setExportResult] = useState<FindingExportResult | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const [batchBusy, setBatchBusy] = useState(false);
  const [batchMessage, setBatchMessage] = useState<string | null>(null);
  const [batchError, setBatchError] = useState<string | null>(null);
  const [completeBusy, setCompleteBusy] = useState(false);
  const [completeMessage, setCompleteMessage] = useState<string | null>(null);
  const [completeError, setCompleteError] = useState<string | null>(null);
  const [findingLimit, setFindingLimit] = useState(DEFAULT_LIST_LIMIT);

  const schemaRef = useRef<FindingSchema | null>(null);
  schemaRef.current = schema;
  const onSummaryRef = useRef(onSummary);
  onSummaryRef.current = onSummary;
  const loadScope = useRef(createRequestScope());
  const trackerScope = useRef(createRequestScope());

  const load = useCallback((silent = false) => {
    if (!silent) setLoading(true);
    setError(null);
    const request = loadScope.current.begin();
    api.listFindings(taskId, { signal: request.signal })
      .then(async (data) => {
        const s = schemaRef.current
          ?? await api.getFindingSchema(taskId, { signal: request.signal });
        if (!request.isCurrent()) return;
        setItems(data.items || []);
        setSummary(data);
        setSchema(s);
        // 列表响应自带 summary；上送父级后，父级无需再单独拉 getFindingSummary。
        onSummaryRef.current?.(data);
      })
      .catch((error) => {
        if (!request.isCurrent() || isAbortError(error)) return;
        setError(String(error));
      })
      .finally(() => {
        if (request.isCurrent() && !silent) setLoading(false);
      });
  }, [taskId]);

  useEffect(() => {
    setSelected(initialFindingId || null);
  }, [initialFindingId, taskId]);

  useEffect(() => {
    if (isPageVisible()) load();
    // schema 只加载一次；load 内部复用已加载的 schema，避免循环。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [taskId]);

  // CLI/其他角色写入 finding 后，列表与统计要实时刷新，不能等用户切页。
  // 后台页签不拉取；终态任务停止轮询，仅靠 finding 事件补拉。
  useLiveRefresh(() => load(true), {
    scope: `task:${taskId}`,
    resetKey: taskId,
    match: (ev) => ev.topic === "task"
      && ev.payload.kind === "finding"
      && matchesTaskEvent(
        { topic: ev.topic, payload: ev.payload as Record<string, unknown> },
        { taskId, version: taskVersion ?? null },
      ),
    pollMs: terminal ? null : 30_000,
    initial: false,
  });

  useEffect(() => {
    const request = trackerScope.current.begin();
    setTrackerError(null);
    api.getIssueTrackerSettings({ signal: request.signal })
      .then((settings) => {
        if (!request.isCurrent()) return;
        setTracker(settings);
      })
      .catch((error) => {
        if (!request.isCurrent() || isAbortError(error)) return;
        setTracker(null);
        setTrackerError(String(error));
      });
  }, []);

  useEffect(() => () => {
    loadScope.current.cancel();
    trackerScope.current.cancel();
  }, []);

  const notifyChanged = () => {
    load();
    onChanged();
  };

  const filtered = sortFindings(items.filter((f) => {
    if (status && f.status !== status) return false;
    if (severity && f.severity !== severity) return false;
    if (riskType && f.risk_type !== riskType) return false;
    if (query.trim()) {
      const q = query.trim().toLowerCase();
      const haystack = [
        f.title, f.module, f.function_name, f.file_path, f.line_numbers,
        f.risk_description, f.attack_path, f.author_role,
      ].join(" ").toLowerCase();
      if (!haystack.includes(q)) return false;
    }
    return true;
  }));
  // 大问题板只渲染窗口内的条目，其余通过“显示更多”展开。
  const filteredPage = headWindow(filtered, findingLimit);

  const board: FindingBoard | null = summary?.board ?? null;
  const counts = summary?.counts || {};
  const pending = summary?.pending
    ?? ((counts.submitted || 0) + (counts.changes_requested || 0) + (counts.draft || 0));
  const completed = board?.status === "completed";
  const gatingPending = summary?.gating_pending ?? 0;
  const finalSummary = (summary?.final_summary || board?.summary || "").trim();
  const displayState = boardDisplayState(summary);
  const displayLabel = displayState === "completed"
    ? "审查者已完成"
    : displayState === "auto_passed"
      ? "空板自动放行"
      : displayState === "waiting_human"
        ? "待人工结单"
        : "分析进行中";
  const completion = boardCompletionState(summary);
  const autoPassed = completion.autoPassed;
  const reworkPending = (counts.changes_requested || 0) > 0
    || (counts.draft || 0) > 0;
  const eligible = items.filter((f) => (
    f.status === "submitted" || f.status === "confirmed"
    || f.status === "changes_requested"
  ));

  const exportAll = async () => {
    if (!tracker?.configured || eligible.length === 0) return;
    const ok = await confirmDialog({
      title: "提交问题到外部跟踪系统？",
      message: `将向 ${tracker.server_url} 提交 ${eligible.length} 条 finding。`
        + "这是外部操作，会创建草稿记录；重复点击会再次提交。",
      confirmLabel: "提交",
    });
    if (!ok) return;
    setBulkBusy(true);
    setExportResult(null);
    setExportError(null);
    try {
      const result = await api.exportFindings(taskId);
      setExportResult(result);
      notifyChanged();
    } catch (e) {
      setExportError(String(e));
    } finally {
      setBulkBusy(false);
    }
  };

  const batchConfirmLowRisk = async () => {
    setBatchBusy(true);
    setBatchMessage(null);
    setBatchError(null);
    try {
      const preview = await api.previewFindingBatch(taskId, { board: true });
      if (preview.count === 0) {
        setBatchMessage(
          preview.gating_skipped.length > 0
            ? `没有可批量确认的低风险项；另有 ${preview.gating_skipped.length} 条高风险 finding 需逐条确认。`
            : "没有可批量确认的低风险项。");
        return;
      }
      const ok = await confirmDialog({
        title: "批量确认低风险 finding？",
        message: (
          <span>
            <span>
              将确认 {preview.count} 条非阻塞 finding
              {preview.gating_skipped.length > 0
                ? `；另有 ${preview.gating_skipped.length} 条高风险 finding 需逐条确认`
                : ""}。
            </span>
            {preview.sample.length > 0 && (
              <>
                <br /><br />
                {preview.sample.map((item, index) => (
                  <span key={item.finding_id} className="muted">
                    {index > 0 ? <br /> : null}
                    {item.title || item.finding_id}
                  </span>
                ))}
              </>
            )}
          </span>
        ),
        confirmLabel: "批量确认",
      });
      if (!ok) return;
      const result = await api.confirmFindingBatch(taskId, {
        board: true, note: "问题板批量确认低风险",
        preview_id: preview.preview_id ?? undefined,
      });
      setBatchMessage(`已批量确认 ${result.confirmed} 条低风险 finding。`);
      notifyChanged();
    } catch (e) {
      setBatchError(String(e));
    } finally {
      setBatchBusy(false);
    }
  };

  const completeByHuman = async () => {
    if (!summary) return;
    setCompleteError(null);
    setCompleteMessage(null);
    const defaultSummary = boardCompletionState(summary).defaultSummary;
    const input = await promptDialog({
      title: "人工完成问题板",
      message: "当前没有绑定审查者，且全部 finding 都已处置。请填写最终汇总说明（必填，会写入审计与评论）。",
      confirmLabel: "完成结单",
      input: {
        label: "最终汇总说明",
        placeholder: "例如：共 2 条 finding，1 条确认真实，1 条误报。",
        initial: defaultSummary,
        multiline: true,
      },
      inputRequired: true,
    });
    if (input === null) return;
    const text = input.trim();
    if (!text) {
      setCompleteError("完成说明不能为空。");
      return;
    }
    setCompleteBusy(true);
    try {
      await api.completeFindingBoard(taskId, text);
      setCompleteMessage("问题板已由人工完成结单。");
      notifyChanged();
    } catch (e) {
      setCompleteError(String(e));
    } finally {
      setCompleteBusy(false);
    }
  };

  return (
    <div className="finding-board">
      <div className="finding-board-head">
        <div className="finding-board-title">
          <span className="finding-board-kicker">SECURITY ISSUE BOARD</span>
          <h2>
            问题板
            <span className={`finding-board-state is-${displayState === "completed" || displayState === "auto_passed" ? "completed" : "in_progress"}`}>
              {displayLabel}
            </span>
          </h2>
          <p className="muted">
            本任务排查出的安全问题全部在这里展示。高风险（阻断级）finding 必须逐条确认真实/误报后，最终评审才能通过；低风险/提示级可批量确认，不阻断最终评审。未绑定审查者时，全部 finding 确认后可由人工完成结单。
          </p>
        </div>
        <div className="finding-board-head-side">
          {(counts.submitted || 0) > 0 && (
            <div className="finding-board-batch">
              <button type="button" className="small"
                disabled={batchBusy}
                title="只批量确认不阻塞最终评审的低风险/提示级 finding；高风险必须逐条确认"
                onClick={() => { void batchConfirmLowRisk(); }}>
                <Icon name="check" size={14} />
                {batchBusy ? "处理中…" : "批量确认低风险"}
              </button>
            </div>
          )}
          {summary && summary.total !== 0 && (
            <div className="finding-board-submit">
              <button type="button" className="primary"
                disabled={!tracker?.configured || eligible.length === 0 || bulkBusy}
                title={!tracker?.configured ? "未配置问题跟踪服务器" : undefined}
                onClick={() => { void exportAll(); }}>
                <Icon name="send" size={14} />
                {bulkBusy ? "提交中…" : `提交全部可提交问题（${eligible.length}）`}
              </button>
              {tracker?.configured && (
                <span className="muted finding-board-target">
                  目标：{tracker.server_url}
                </span>
              )}
            </div>
          )}
          <div className="finding-board-reviewers">
            <span className="muted">审查者</span>
            {(summary?.board_reviewer_roles ?? summary?.reviewers)?.length ? (
              (summary?.board_reviewer_roles ?? summary?.reviewers ?? []).map(
                (r) => <span key={r} className="chip">{r}</span>)
            ) : (
              <span className="muted">
                {summary
                  ? (summary.auto_passed ? "未绑定审查者（空板自动放行）" : "未绑定审查者")
                  : "尚未指定（Cindy 规划时指定）"}
              </span>
            )}
          </div>
        </div>
      </div>

      {trackerError && (
        <p className="error">问题跟踪设置加载失败：{trackerError}</p>
      )}

      {exportResult && (
        <div
          className={`finding-submit-result ${
            exportResult.failed.length > 0 ? "is-error" : "is-success"
          }`}
          role={exportResult.failed.length > 0 ? "alert" : "status"}
          aria-live="polite">
          <Icon name={exportResult.failed.length > 0 ? "alert" : "check"} size={16} />
          <div className="finding-submit-result-body">
            <strong>
              {exportResult.submitted.length > 0
                ? `已提交 ${exportResult.submitted.length} 条问题`
                : `提交失败：${exportResult.failed.length} 条问题未提交`}
              {exportResult.submitted.length > 0 && exportResult.failed.length > 0
                ? `，${exportResult.failed.length} 条失败`
                : ""}
              {exportResult.submitted.length > 0 && exportResult.failed.length === 0
                ? "，全部成功"
                : ""}
            </strong>
            <span className="muted">
              目标：{tracker?.server_url || "问题跟踪服务器"}
              {" · "}{formatDateTime(exportResult.submitted_at)}
            </span>
            {exportResult.submitted.length > 0 && (
              <span className="muted">
                外部 ID：{exportResult.submitted
                  .map((item) => item.external_id).join("、")}
              </span>
            )}
            {exportResult.failed.length > 0 && (
              <ul className="finding-submit-failures">
                {exportResult.failed.map((item) => (
                  <li key={item.finding_id}>{item.finding_id}：{item.error}</li>
                ))}
              </ul>
            )}
          </div>
          <button type="button" className="finding-submit-dismiss"
            aria-label="关闭提交结果" onClick={() => setExportResult(null)}>
            <Icon name="x" size={14} />
          </button>
        </div>
      )}

      {exportError && (
        <div className="finding-submit-result is-error" role="alert">
          <Icon name="alert" size={16} />
          <div className="finding-submit-result-body">
            <strong>提交失败</strong>
            <span>{exportError}</span>
          </div>
          <button type="button" className="finding-submit-dismiss"
            aria-label="关闭提交错误" onClick={() => setExportError(null)}>
            <Icon name="x" size={14} />
          </button>
        </div>
      )}

      {batchMessage && (
        <div className="finding-submit-result is-success" role="status">
          <Icon name="check" size={16} />
          <div className="finding-submit-result-body">
            <strong>{batchMessage}</strong>
          </div>
          <button type="button" className="finding-submit-dismiss"
            aria-label="关闭批量确认结果" onClick={() => setBatchMessage(null)}>
            <Icon name="x" size={14} />
          </button>
        </div>
      )}

      {batchError && (
        <div className="finding-submit-result is-error" role="alert">
          <Icon name="alert" size={16} />
          <div className="finding-submit-result-body">
            <strong>批量确认失败</strong>
            <span>{batchError}</span>
          </div>
          <button type="button" className="finding-submit-dismiss"
            aria-label="关闭批量确认错误" onClick={() => setBatchError(null)}>
            <Icon name="x" size={14} />
          </button>
        </div>
      )}

      {completeMessage && (
        <div className="finding-submit-result is-success" role="status">
          <Icon name="check" size={16} />
          <div className="finding-submit-result-body">
            <strong>{completeMessage}</strong>
          </div>
          <button type="button" className="finding-submit-dismiss"
            aria-label="关闭人工结单结果" onClick={() => setCompleteMessage(null)}>
            <Icon name="x" size={14} />
          </button>
        </div>
      )}

      {completeError && (
        <div className="finding-submit-result is-error" role="alert">
          <Icon name="alert" size={16} />
          <div className="finding-submit-result-body">
            <strong>人工完成问题板失败</strong>
            <span>{completeError}</span>
          </div>
          <button type="button" className="finding-submit-dismiss"
            aria-label="关闭人工结单错误" onClick={() => setCompleteError(null)}>
            <Icon name="x" size={14} />
          </button>
        </div>
      )}

      <div className="finding-board-stats">
        <div className="finding-stat is-total">
          <span>全部</span><strong>{summary?.total ?? 0}</strong>
        </div>
        <div className="finding-stat is-pending">
          <span>待你确认</span><strong>{counts.submitted || 0}</strong>
        </div>
        <div className="finding-stat is-pending">
          <span>阻断级待决</span><strong>{gatingPending}</strong>
        </div>
        <div className="finding-stat is-confirmed">
          <span>真实问题</span><strong>{counts.confirmed || 0}</strong>
        </div>
        <div className="finding-stat is-fp">
          <span>误报</span><strong>{counts.false_positive || 0}</strong>
        </div>
        <div className="finding-stat is-rework">
          <span>需重评</span><strong>{counts.changes_requested || 0}</strong>
        </div>
        <div className="finding-stat is-draft">
          <span>草稿</span><strong>{counts.draft || 0}</strong>
        </div>
      </div>

      {autoPassed && !completed && (
        <div className="finding-board-banner is-done">
          <Icon name="shield" />
          <span>
            问题板为空且未绑定审查者：最终评审将自动放行，无需审查者或人工显式结单。
          </span>
        </div>
      )}

      {(completed || (!autoPassed && (completion.visible || pending > 0
        || (counts.changes_requested || 0) > 0 || (counts.draft || 0) > 0))) && (
        <div className={`finding-board-banner ${
          (completed && pending === 0) || completion.visible ? "is-done" : "is-wait"
        }`}>
          <Icon name={(completed && pending === 0) || completion.visible ? "shield" : "alert"} />
          <span>
            {completed
              ? (pending > 0
                ? (gatingPending > 0
                  ? `问题板已完成；还有 ${gatingPending} 条阻断级 finding 待你逐条确认`
                  : reworkPending
                    ? "审查者正在补充或重新评估 findings"
                    : `问题板已完成；有 ${pending} 条低风险/提示级 finding 可批量确认（不阻断最终评审）`)
                : "问题板已完成且所有条目均已确认")
              : completion.visible
                ? "全部 finding 已确认；无审查者绑定，可由人工完成结单。"
                : reworkPending
                  ? "审查者正在补充或重新评估 findings"
                  : pending > 0
                    ? (gatingPending > 0
                      ? `有 ${gatingPending} 条阻断级 finding 待你确认（共 ${pending} 条待处理）`
                      : `有 ${pending} 条低风险/提示级 finding 待确认，可批量确认或逐条确认`)
                    : "问题板尚未完成"}
          </span>
          {completion.visible && (
            <button type="button" className="small primary"
              disabled={completeBusy}
              onClick={() => { void completeByHuman(); }}>
              <Icon name="check" size={14} />
              {completeBusy ? "结单中…" : "人工完成问题板"}
            </button>
          )}
          {finalSummary && (
            <span className="muted finding-board-summary">最终汇总：{finalSummary}</span>
          )}
        </div>
      )}

      {!loading && !error && !completed && !autoPassed && items.length === 0 && (
        <div className="finding-empty">
          <Icon name="shield" />
          {summary?.has_reviewers ? (
            <>
              <p>审查者尚未录入 finding。</p>
              <small className="muted">
                审查者可在自己的 agent 会话中执行
                {" "}<code>anvil finding add --task {taskId} --file finding.json</code>{" "}
                填写问题，完成后执行 <code>anvil finding complete --summary "..."</code>；即使没有发现问题，也需由审查者显式完成并写明「未发现安全问题」。
              </small>
            </>
          ) : (
            <>
              <p>问题板尚未录入 finding。</p>
              <small className="muted">等待问题板状态就绪；全部 finding 展示后按阻断级别处理。</small>
            </>
          )}
        </div>
      )}

      {!loading && !error && items.length === 0 && completed && (
        <div className="finding-empty is-done">
          <Icon name="shield" />
          <p>审查者已完成问题板：本任务未发现安全问题。</p>
          {finalSummary && <small className="muted">{finalSummary}</small>}
        </div>
      )}

      {items.length !== 0 && (
        <>
          <div className="finding-board-filters">
            <label className="finding-search">
              <Icon name="search" size={13} />
              <input value={query} onChange={(e) => setQuery(e.target.value)}
                placeholder="搜索标题、模块、函数、文件…" />
            </label>
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              {STATUS_FILTERS.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
            </select>
            <select value={severity} onChange={(e) => setSeverity(e.target.value)}>
              {SEVERITY_FILTERS.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
            </select>
            <select value={riskType} onChange={(e) => setRiskType(e.target.value)}>
              <option value="">全部类型</option>
              {Object.entries(schema?.risk_types || {}).map(([key, label]) => (
                <option key={key} value={key}>{label}</option>
              ))}
            </select>
            <span className="muted finding-board-filter-count">
              {filtered.length}/{items.length}
            </span>
          </div>

          {filtered.length === 0 && (
            <p className="muted finding-board-none">没有符合筛选条件的 finding。</p>
          )}

          <div className="finding-list">
            {filteredPage.visible.map((f) => (
              <button type="button" key={f.id} className={`finding-card is-${f.status}`}
                onClick={() => setSelected(f.id)}>
                <span className={`finding-sev is-${f.severity}`}>
                  {severityLabel(f.severity)}
                </span>
                <span className="finding-card-main">
                  <span className="finding-card-title">
                    {f.title || "（未命名 finding）"}
                  </span>
                  <span className="finding-card-loc muted">
                    {f.module || "未填模块"} · {f.function_name || "未填函数"}
                    {f.file_path ? ` · ${f.file_path}:${f.line_numbers}` : ""}
                  </span>
                  <span className="finding-card-meta">
                    <span className={`finding-status is-${f.status}`}>
                      {FINDING_STATUS_LABEL[f.status] || f.status}
                    </span>
                    <span className="finding-tag">{riskLabel(schema, f.risk_type)}</span>
                    <span className="finding-tag">置信度 {f.confidence}%</span>
                    {f.verification && f.verification.status !== "none" && (
                      <span className={`finding-verification is-${f.verification.status}`}>
                        {f.verification.status === "verified" ? "已验证"
                          : f.verification.status === "pending" ? "PoC 运行中"
                          : f.verification.status === "failed" ? "PoC 失败"
                          : "PoC 阻塞"}
                      </span>
                    )}
                    {f.external_id && (
                      <span className="finding-tag finding-external-badge">外部 #{f.external_id}</span>
                    )}
                    <span className="muted">创建者 {f.author_role} · {formatDateTime(f.updated_at)}</span>
                  </span>
                </span>
                <span className="finding-card-arrow" aria-hidden="true">›</span>
              </button>
            ))}
            {filteredPage.hidden > 0 && (
              <button type="button" className="small finding-list-more"
                onClick={() => setFindingLimit(growWindowLimit(
                  findingLimit, filtered.length, DEFAULT_LIST_STEP))}>
                显示更多 {filteredPage.hidden} 条
              </button>
            )}
          </div>
        </>
      )}

      {loading && <p className="muted">加载问题板…</p>}
      {error && (
        <p className="error">
          {error}{" "}
          <button type="button" className="small"
            onClick={() => { load(); }}>重试</button>
        </p>
      )}

      {selected && (
        <FindingDrawer
          taskId={taskId}
          findingId={selected}
          schema={schema}
          trackerConfigured={Boolean(tracker?.configured)}
          onClose={() => setSelected(null)}
          onChanged={notifyChanged}
        />
      )}
    </div>
  );
}
