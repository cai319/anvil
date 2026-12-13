import { useEffect, useRef, useState } from "react";
import {
  api,
  type ClarificationPlanShape,
  type ClarificationState,
  type IntentBrief,
  type WorkflowWeight,
} from "../api/client";
import { confirmDialog } from "./dialogs";
import { Icon } from "./Icon";
import { draftQuestionGate, splitOpenQuestions } from "../clarifyBrief";
import {
  clarifyLedgerUiEnabled,
  confirmBlockedByScopeAck,
  scopeAckRequired,
  visibleCoverageWarnings,
  type ClarificationLedger,
} from "../clarifyLedger";
import {
  ClarificationLedgerPanel,
  CoverageWarningNotice,
  ScopeImpactAck,
} from "./ClarificationLedgerSummary";

const STATUS_LABEL: Record<string, string> = {
  none: "待澄清",
  in_progress: "澄清中",
  confirmed: "简报已确认",
  skipped: "已直接规划",
  stale: "简报已过期",
};

const WEIGHT_LABEL: Record<WorkflowWeight, string> = {
  light: "轻量",
  standard: "标准",
  strict: "严格",
};

const SHAPE_LABEL: Record<ClarificationPlanShape, string> = {
  flat: "扁平静态步骤",
  loop: "循环迭代",
  auto: "自动判断",
};

const SHAPE_OPTIONS: {
  value: ClarificationPlanShape;
  label: string;
  hint: string;
}[] = [
  { value: "auto", label: "自动判断", hint: "由 Cindy 按任务范围与审计要求判断" },
  { value: "flat", label: "扁平静态步骤", hint: "纯静态步骤，不允许任何 loop" },
  { value: "loop", label: "循环迭代", hint: "至少包含一个 step-level loop" },
];

/** 旧后端可能仍返回只读的 slices；读侧映射为 loop。 */
function normalizeShape(shape?: string | null): ClarificationPlanShape {
  if (shape === "flat" || shape === "loop" || shape === "auto") return shape;
  return "auto";
}

function listText(values?: string[]): string {
  return (values ?? []).filter(Boolean).join("；");
}

function BriefSummary({
  brief, weight, planShape,
}: {
  brief: IntentBrief | null;
  weight: WorkflowWeight;
  planShape: ClarificationPlanShape;
}) {
  if (!brief) {
    return <p className="muted">尚无简报草稿；Cindy 会在澄清轮次中逐步补齐。</p>;
  }
  const rows: [string, string][] = [
    ["目标", brief.goal || "—"],
    ["真实意图", brief.true_intent || "—"],
    ["非目标", listText(brief.non_goals) || "—"],
    ["约束", listText(brief.constraints) || "—"],
    ["验收标准", listText(brief.acceptance) || "—"],
  ];
  return (
    <dl className="ibc-summary">
      {rows.map(([label, value]) => (
        <div key={label} style={{ display: "contents" }}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
      <dt>流程强度</dt>
      <dd>
        {WEIGHT_LABEL[weight]}
        {brief.weight === weight && brief.weight_rationale
          ? `（${brief.weight_rationale}）` : ""}
      </dd>
      <dt>计划形态</dt>
      <dd>
        {SHAPE_LABEL[planShape]}
        {brief.plan_shape === planShape && brief.plan_shape_rationale
          ? `（${brief.plan_shape_rationale}）` : ""}
      </dd>
    </dl>
  );
}

export function IntentBriefCard({
  taskId, state, planningActive, draftPending, hasWorkflow, pendingQuestions,
  onChanged,
}: {
  taskId: string;
  state: ClarificationState | null;
  planningActive: boolean;
  draftPending: boolean;
  hasWorkflow: boolean;
  /** Cindy 已发出问题，但问题消息尚未进入时间线：保持沙漏，避免误以为已轮到我方。 */
  pendingQuestions?: boolean;
  onChanged: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draftText, setDraftText] = useState("{}");
  const [weight, setWeight] = useState<WorkflowWeight>("standard");
  const [planShape, setPlanShape] = useState<ClarificationPlanShape>("auto");
  const [ackOpen, setAckOpen] = useState(false);
  // #351：假设/风险变化时的范围影响勾选（flag 开启且确有变化才显示）。
  const [ackScope, setAckScope] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [workspacePreview, setWorkspacePreview] = useState<{
    exists: boolean;
    relative_path: string | null;
    brief: IntentBrief | null;
    error: string | null;
  } | null>(null);
  const weightTouched = useRef(false);
  const shapeTouched = useRef(false);
  const lastScope = useRef("");
  // #348：记录始终开启；这里只按 flag 决定是否展示摘要。
  const [ledgerFlags, setLedgerFlags] = useState<
    ReadonlyArray<{ key: string; value: boolean }> | null
  >(null);
  const [ledger, setLedger] = useState<ClarificationLedger | null>(null);

  useEffect(() => {
    let cancelled = false;
    api.listFeatureFlags()
      .then((result) => { if (!cancelled) setLedgerFlags(result.flags); })
      .catch(() => { if (!cancelled) setLedgerFlags([]); });
    return () => { cancelled = true; };
  }, []);

  const ledgerEnabled = clarifyLedgerUiEnabled(ledgerFlags);
  useEffect(() => {
    if (!ledgerEnabled || !state) {
      setLedger(null);
      return;
    }
    let cancelled = false;
    api.getClarificationLedger(state.task_id)
      .then((result) => { if (!cancelled) setLedger(result); })
      .catch(() => { if (!cancelled) setLedger(null); });
    return () => { cancelled = true; };
  }, [ledgerEnabled, state?.task_id, state?.status, state?.round,
      // 回答不消耗轮次：waiting_for_human 从 true 翻回 false 时重取一次，
      // 让摘要里的已答/未答计数在提交后即时更新。
      state?.waiting_for_human, state?.brief_version]);

  useEffect(() => {
    if (!state) return;
    setDraftText(JSON.stringify(state.brief ?? {}, null, 2));
    setAckOpen(false);
    setAckScope(false);
    setEditing(false);
    setError(null);
    setWorkspacePreview(null);
  }, [state?.task_id, state?.status, state?.brief_version]);

  // 换任务或状态变化时回到紧凑栏；用户主动展开/编辑才占用会话高度。
  useEffect(() => {
    setExpanded(false);
  }, [state?.task_id, state?.status]);

  // 用户改过的强度/形态不能被 Cindy 的简报更新重置；只有切换任务/状态时才重新同步。
  useEffect(() => {
    if (!state) return;
    const scope = `${state.task_id}:${state.status}`;
    if (lastScope.current !== scope) {
      lastScope.current = scope;
      weightTouched.current = false;
      shapeTouched.current = false;
    }
    if (!weightTouched.current) {
      setWeight((state.weight as WorkflowWeight)
        || state.brief?.weight || "standard");
    }
    if (!shapeTouched.current) {
      setPlanShape(normalizeShape(state.plan_shape ?? state.brief?.plan_shape));
    }
  }, [state?.task_id, state?.status, state?.brief_version,
      state?.weight, state?.plan_shape]);

  if (!state) return null;
  // 无简报时不显示卡片：任务启动按钮就是「Cindy 先澄清再规划」的唯一入口。
  if (state.status === "none") return null;

  const thinking = busy || state.thinking || Boolean(pendingQuestions);
  const thinkingLabel = pendingQuestions ? "Cindy 正在整理澄清问题" : "Cindy 正在思考";
  const active = state.status === "in_progress" || state.status === "stale";
  const splitQuestions = splitOpenQuestions(state.brief);
  const blockingQuestions = state.blocking_open_questions ?? splitQuestions.blocking;
  const acceptableQuestions = [
    ...(state.accepted_open_questions ?? splitQuestions.accepted),
    ...(state.legacy_open_questions ?? splitQuestions.legacy),
  ];
  // 编辑时以 textarea 草稿为准：删掉 [阻塞] 条目应立即允许确认，无需先保存草稿；
  // 草稿 JSON 无效时保持禁用，避免把解析失败的确认请求发给后端。
  const draftGate = editing ? draftQuestionGate(draftText) : null;
  const draftInvalid = draftGate !== null && !draftGate.valid;
  const hasBlocking = draftGate?.valid
    ? draftGate.blocking.length > 0
    : blockingQuestions.length > 0;
  const needsAck = draftGate?.valid
    ? draftGate.acceptable.length > 0
    : acceptableQuestions.length > 0;
  // 服务端按假设/风险字段 diff 计算；客户端 flag+ledger 作为兜底（旧后端/开关读取失败）。
  const needsScopeAck = Boolean(state.scope_ack_required)
    || scopeAckRequired(ledgerFlags, state.ledger);
  const scopeAckBlocked = confirmBlockedByScopeAck(needsScopeAck, ackScope);

  const parseDraft = (): IntentBrief | null => {
    try {
      const parsed = JSON.parse(draftText);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("简报必须是 JSON 对象");
      }
      return parsed as IntentBrief;
    } catch (e) {
      setError(`简报 JSON 无法解析：${String(e)}`);
      return null;
    }
  };

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      onChanged();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const start = () => run(() => api.startClarification(taskId));

  const saveDraft = () => {
    const brief = parseDraft();
    if (!brief) return;
    void run(() => api.saveClarificationDraft(taskId, brief));
  };

  // 工作区 brief.json 只做“查看 → 人工导入为草稿”，绝不会自动进入 DB。
  const previewWorkspaceBrief = () => {
    setBusy(true);
    setError(null);
    void api.previewWorkspaceBrief(taskId)
      .then((preview) => {
        setWorkspacePreview(preview);
        if (preview.error) setError(preview.error);
        setExpanded(true);
      })
      .catch((e) => setError(String(e)))
      .finally(() => setBusy(false));
  };

  const importWorkspaceBrief = () => {
    const brief = workspacePreview?.brief;
    if (!brief) return;
    void run(async () => {
      await api.importWorkspaceBrief(taskId, brief);
      setWorkspacePreview(null);
    });
  };

  const confirm = () => {
    let brief: IntentBrief | undefined;
    if (editing) {
      const parsed = parseDraft();
      if (!parsed) return;
      brief = parsed;
    }
    void run(() => api.confirmClarification(taskId, {
      brief,
      weight,
      plan_shape: planShape,
      acknowledge_open_questions: ackOpen,
      acknowledge_scope_impact: ackScope,
    }));
  };

  const skip = async () => {
    const ok = await confirmDialog({
      title: "直接规划？",
      message: hasBlocking
        ? "当前存在阻塞性未决项。点击「直接规划」不会把它们当作已批准，也不会生成已确认简报；"
          + "Cindy 将只按任务描述规划工作流。"
        : "点击「直接规划」后，Cindy 会停止提问，不生成任务简报，直接按当前任务描述规划工作流。",
      confirmLabel: "直接规划",
      danger: hasBlocking,
    });
    if (!ok) return;
    void run(() => api.skipClarification(taskId));
  };

  const saveConfirmed = () => {
    const brief = parseDraft();
    if (!brief) return;
    void run(() => api.updateClarificationBrief(taskId, brief));
  };

  return (
    <section className={`intent-brief-card is-${state.status}`}>
      <div className="ibc-bar">
        <div className="ibc-bar-main">
          <span className="ibc-bar-heading">
            <strong>任务简报</strong>
            <span className="badge">{STATUS_LABEL[state.status] ?? state.status}</span>
            {state.brief_version > 0 && (
              <span className="muted ibc-version">v{state.brief_version}</span>
            )}
          </span>
          {state.status === "in_progress" && (
            <span className="muted"
              title={`${state.max_rounds} 轮是 Cindy 主动提问的软上限，不是固定议程：`
                + "每轮最多 3 个问题；简报足够完整会提前结束；"
                + "已达上限后只收束、不再开新问题。human 的追问与修正不消耗轮次。"}>
              第 {Math.max(1, state.round)} 轮（上限 {state.max_rounds}）
            </span>
          )}
          {state.status === "stale" && (
            <span className="ibc-warn">{state.stale_reason || "任务定义已变更"}</span>
          )}
          {active && (hasBlocking || (needsAck && !ackOpen) || scopeAckBlocked) && (
            <span className="ibc-warn-dot"
              title={hasBlocking
                ? "存在阻塞性开放问题，解决后才能确认"
                : scopeAckBlocked
                  ? "假设/风险有变化，请先勾选接受范围影响"
                  : "有开放问题需展开简报接受"} />
          )}
          {thinking && (
            <span className="ibc-thinking" title={thinkingLabel}
              aria-label={thinkingLabel}>
              <Icon name="hourglass" size={15} className="ibc-hourglass" />
            </span>
          )}
        </div>

        {(active || state.status === "confirmed") && (
          <div className="ibc-bar-options">
            {active ? (
              <>
                <label className="field-inline" title="流程强度">
                  强度
                  <select className="ibc-control" value={weight} disabled={busy}
                    onChange={(e) => {
                      weightTouched.current = true;
                      setWeight(e.target.value as WorkflowWeight);
                    }}>
                    <option value="light">轻量</option>
                    <option value="standard">标准</option>
                    <option value="strict">严格</option>
                  </select>
                </label>
                <label className="field-inline"
                  title={state.brief?.plan_shape_rationale || "计划形态"}>
                  形态
                  <select className="ibc-control" value={planShape} disabled={busy}
                    onChange={(e) => {
                      shapeTouched.current = true;
                      setPlanShape(e.target.value as ClarificationPlanShape);
                    }}>
                    {SHAPE_OPTIONS.map((option) => (
                      <option key={option.value} value={option.value}
                        title={option.hint}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                </label>
                {state.brief?.plan_shape_rationale && (
                  <span className="muted ibc-rationale"
                    title={state.brief.plan_shape_rationale}>
                    {state.brief.plan_shape_rationale}
                  </span>
                )}
              </>
            ) : (
              <>
                <span className="muted">强度 {WEIGHT_LABEL[weight]}</span>
                <span className="muted">形态 {SHAPE_LABEL[planShape]}</span>
              </>
            )}
          </div>
        )}

        <div className="ibc-bar-actions">
          <button className="small ibc-control" disabled={busy}
            onClick={() => setExpanded((v) => {
              const next = !v;
              if (!next) setEditing(false);
              return next;
            })}>
            {expanded ? "收起" : "展开"}
          </button>

          {active && (
            <>
              <button className="small ibc-control" disabled={busy}
                onClick={() => { setExpanded(true); setEditing((v) => !v); }}>
                {editing ? "完成编辑" : "编辑"}
              </button>
              <button className="small ibc-control" disabled={busy}
                title="只读查看工作区里的 brief.json；导入后仍需结构化确认"
                onClick={previewWorkspaceBrief}>
                查看工作区简报
              </button>
              {state.status === "in_progress" && editing && (
                <button className="small ibc-control" disabled={busy} onClick={saveDraft}>
                  保存草稿
                </button>
              )}
              <button className="primary ibc-control" disabled={busy
                || (!state.ready && !editing)
                || draftInvalid
                || hasBlocking
                || (needsAck && !ackOpen)
                || scopeAckBlocked} onClick={confirm}
                title={draftInvalid
                  ? "简报 JSON 无法解析，请修正后再点击「确认规划」"
                  : hasBlocking
                    ? "存在阻塞性开放问题，请先解决后再点击「确认规划」"
                    : scopeAckBlocked
                      ? "假设/风险有变化，请先勾选已查看并接受范围影响"
                      : needsAck && !ackOpen
                        ? "请展开简报并接受开放问题后再点击「确认规划」"
                        : undefined}>
                确认规划
              </button>
              <button className="small danger ibc-control" disabled={busy} onClick={skip}
                title="点击「直接规划」：停止提问、不生成任务简报，直接启动 planner 规划工作流">
                直接规划
              </button>
            </>
          )}

          {state.status === "confirmed" && (
            state.can_edit ? (
              <>
                <button className="small ibc-control" disabled={busy}
                  onClick={() => { setExpanded(true); setEditing((v) => !v); }}>
                  {editing ? "完成编辑" : "编辑"}
                </button>
                {editing && (
                  <button className="small primary ibc-control" disabled={busy}
                    onClick={saveConfirmed}>保存修改</button>
                )}
              </>
            ) : planningActive ? (
              <span className="muted ibc-note">Cindy 正在规划工作流…</span>
            ) : draftPending ? (
              <span className="muted ibc-note">规划草案已提交，等待审批</span>
            ) : hasWorkflow ? null : (
              <span className="muted ibc-note">简报已确认，等待启动规划</span>
            )
          )}

          {state.status === "skipped" && state.can_start && (
            <button className="small ibc-control" disabled={busy} onClick={start}>
              重新澄清
            </button>
          )}
        </div>
      </div>

      <ClarificationLedgerPanel flags={ledgerFlags} ledger={ledger} />

      {/* #352：strict 未覆盖警告不随摘要开关回退；面板开启时由面板展示。 */}
      {active && !ledgerEnabled && (
        <CoverageWarningNotice
          warnings={visibleCoverageWarnings(state.ledger)} />
      )}

      {active && (
        <ScopeImpactAck required={needsScopeAck} checked={ackScope}
          disabled={busy} onChange={setAckScope} />
      )}

      {expanded && (
        <div className="ibc-body">
          <BriefSummary brief={state.brief} weight={weight} planShape={planShape} />

          {blockingQuestions.length > 0 && (
            <div className="ibc-blocking" role="alert">
              <strong>阻塞性开放问题：确认前必须解决</strong>
              <ul className="ibc-open">
                {blockingQuestions.map((q, i) => <li key={`blocking-${i}`}>{q}</li>)}
              </ul>
            </div>
          )}

          {acceptableQuestions.length > 0 && (
            <ul className="ibc-open">
              {acceptableQuestions.map((q, i) => <li key={`accepted-${i}`}>{q}</li>)}
            </ul>
          )}

          {active && needsAck && (
            <label className="checkline ibc-ack">
              <input type="checkbox" checked={ackOpen} disabled={busy}
                onChange={(e) => setAckOpen(e.target.checked)} />
              我已接受这些开放问题
            </label>
          )}

          {editing && (active || state.status === "confirmed") && (
            <textarea className="ibc-editor mono" value={draftText} disabled={busy}
              onChange={(e) => setDraftText(e.target.value)} rows={12} />
          )}
        </div>
      )}

      {expanded && workspacePreview && (
        <div className="ibc-body">
          <p className="muted">
            工作区简报
            {workspacePreview.relative_path
              ? `（${workspacePreview.relative_path}，只读预览）` : ""}
          </p>
          {workspacePreview.exists && workspacePreview.brief ? (
            <>
              <textarea className="ibc-editor mono" readOnly rows={12}
                value={JSON.stringify(workspacePreview.brief, null, 2)} />
              {state.status === "in_progress" ? (
                <button className="small ibc-control" disabled={busy}
                  onClick={importWorkspaceBrief}>
                  导入为草稿（仍需确认）
                </button>
              ) : (
                <p className="muted">
                  先启动澄清，才能把工作区简报导入为草稿。
                </p>
              )}
            </>
          ) : (
            <p className="muted">
              {workspacePreview.error || "工作区没有 brief.json。"}
            </p>
          )}
        </div>
      )}

      {error && <p className="error">{error}</p>}
    </section>
  );
}
