import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  api,
  type ClarificationPlanShape,
  type ClarificationState,
  type IntentBrief,
  type WorkflowWeight,
} from "../../../app/api";
import { confirmDialog } from "../../../shared/ui/dialogs";
import { Icon } from "../../../shared/ui/Icon";
import {
  actionHintText,
  briefContentOnly,
  briefQuestions,
  clarificationStatusLabel,
  confirmAcceptIntent,
  effectiveBriefState,
  expectedVersionOf,
  gateCanConfirm,
  isJsonObject,
  visibleGateReasons,
} from "../model/clarifyBrief";
import {
  dimensionLabel,
  questionStatusLabel,
  resolveCoverage,
  type ClarificationBriefDelta,
  type ClarificationLedgerDeltas,
} from "../model/clarifyLedger";
import { CoverageWarningNotice } from "./ClarificationScopeControls";
import { isAbortError } from "../../../shared/api/requestControl";
import { createRequestScope } from "../../../shared/data/requestScope";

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

/** 从简报字段 diff 里取出本轮真正新增/变化的条目，用于简报内高亮。 */
function changedBriefItems(
  deltas: ClarificationBriefDelta[],
  field: "assumptions" | "risks",
): Set<string> {
  const changed = new Set<string>();
  for (const delta of deltas) {
    if (delta.field !== field) continue;
    const previous = Array.isArray(delta.old_value)
      ? delta.old_value.map(String) : [];
    const next = Array.isArray(delta.new_value)
      ? delta.new_value.map(String) : [];
    for (const item of next) {
      if (!previous.includes(item)) changed.add(item);
    }
  }
  return changed;
}

function BriefList({
  items, changed,
}: {
  items?: string[] | null;
  changed: Set<string>;
}) {
  const values = (items ?? []).filter(Boolean);
  if (values.length === 0) return <>—</>;
  return (
    <ul className="ibc-brief-list">
      {values.map((item, index) => {
        const isChanged = changed.has(item);
        return (
          <li
            key={`${item}-${index}`}
            className={isChanged ? "ibc-brief-changed" : undefined}
          >
            {isChanged ? <strong>{item}</strong> : item}
            {isChanged && <span className="ibc-brief-changed-tag">刚更新</span>}
          </li>
        );
      })}
    </ul>
  );
}

/** 问题维度 + 阻塞/待接受/已接受状态标签（#461）。 */
export function QuestionMeta({
  dimension, status, blocking,
}: {
  dimension?: string | null;
  status?: string | null;
  blocking?: boolean | null;
}) {
  const dim = dimension ? dimensionLabel(dimension) : null;
  const statusText = questionStatusLabel(status, blocking);
  if (!dim && !statusText) return null;
  const statusKey = status || (blocking ? "blocking" : "open");
  return (
    <span className="ibc-q-meta">
      {dim && <span className="ibc-q-dim">{dim}</span>}
      {statusText && (
        <span className={`ibc-q-status is-${statusKey}`}>{statusText}</span>
      )}
    </span>
  );
}

function BriefSummary({
  brief, weight, planShape, highlightAssumptions, highlightRisks,
}: {
  brief: IntentBrief | null;
  weight: WorkflowWeight;
  planShape: ClarificationPlanShape;
  highlightAssumptions: Set<string>;
  highlightRisks: Set<string>;
}) {
  if (!brief) {
    return <p className="muted">尚无简报草稿；Cindy 会在澄清轮次中逐步补齐。</p>;
  }
  const rows: [string, ReactNode][] = [
    ["目标", brief.goal || "—"],
    ["真实意图", brief.true_intent || "—"],
    ["非目标", listText(brief.non_goals) || "—"],
    ["约束", listText(brief.constraints) || "—"],
    ["验收标准", listText(brief.acceptance) || "—"],
    ["假设", <BriefList items={brief.assumptions} changed={highlightAssumptions} />],
    ["风险", <BriefList items={brief.risks} changed={highlightRisks} />],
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

function draftInvalidReason(
  draftText: string,
  validationPending: boolean,
  validationError: string | null,
): string | null {
  if (!isJsonObject(draftText)) {
    return "简报 JSON 无法解析，请修正后再点击「确认规划」";
  }
  if (validationError) return `草稿校验失败：${validationError}`;
  if (validationPending) return "正在校验草稿，请稍候";
  return null;
}

export function IntentBriefCard({
  taskId, state, planningActive, draftPending, hasWorkflow, pendingQuestions,
  onChanged, onStateUpdated, initialExpanded = false, initialEditing = false,
}: {
  taskId: string;
  state: ClarificationState | null;
  planningActive: boolean;
  draftPending: boolean;
  hasWorkflow: boolean;
  /** Cindy 已发出问题，但问题消息尚未进入时间线：保持沙漏，避免误以为已轮到我方。 */
  pendingQuestions?: boolean;
  onChanged: () => void;
  /** 命令返回的权威 BriefState：先应用再刷新，避免依赖本地推断。 */
  onStateUpdated?: (state: ClarificationState) => void;
  /** 测试/静态渲染可直接展开；生产交互仍由按钮控制。 */
  initialExpanded?: boolean;
  /** 测试/静态渲染可直接进入编辑态；生产交互仍由按钮控制。 */
  initialEditing?: boolean;
}) {
  const [editing, setEditing] = useState(initialEditing);
  const [draftText, setDraftText] = useState(() => (
    state ? JSON.stringify(state.content ?? state.brief ?? {}, null, 2) : "{}"
  ));
  const [weight, setWeight] = useState<WorkflowWeight>("standard");
  const [planShape, setPlanShape] = useState<ClarificationPlanShape>("auto");
  const [expanded, setExpanded] = useState(initialExpanded);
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
  // 简报展开时才取字段 diff；只用来高亮 assumptions/risks，不展示问答记录。
  const [briefDeltas, setBriefDeltas] = useState<ClarificationBriefDelta[]>([]);
  const [ledgerError, setLedgerError] = useState<string | null>(null);
  const ledgerScope = useRef(createRequestScope());
  const validationScope = useRef(createRequestScope());
  // 编辑时由后端 validate 返回权威门控；前端只做 JSON 语法预检。
  const [draftValidation, setDraftValidation] = useState<{
    key: string;
    state: ClarificationState;
  } | null>(null);
  const [draftValidationError, setDraftValidationError] = useState<{
    key: string;
    message: string;
  } | null>(null);

  useEffect(() => {
    if (!state || !expanded) return;
    const request = ledgerScope.current.begin();
    setLedgerError(null);
    api.getClarificationLedger(state.task_id, { signal: request.signal })
      .then((ledger: ClarificationLedgerDeltas) => {
        if (!request.isCurrent()) return;
        setBriefDeltas([
          ...(ledger.unattached_brief_changes ?? []),
          ...ledger.rounds.flatMap((round) => round.brief_changes ?? []),
        ]);
      })
      .catch((error) => {
        if (!request.isCurrent() || isAbortError(error)) return;
        setLedgerError(String(error));
      });
    return () => { ledgerScope.current.cancel(); };
  }, [expanded, state?.task_id, state?.brief_version]);

  useEffect(() => {
    if (!state) return;
    setDraftText(JSON.stringify(state.content ?? state.brief ?? {}, null, 2));
    setEditing(false);
    setError(null);
    setWorkspacePreview(null);
    setDraftValidation(null);
    setDraftValidationError(null);
  }, [state?.task_id, state?.status, state?.brief_version]);

  const validateWeight = weightTouched.current && weight !== state?.weight;
  const needsValidation = editing || validateWeight;
  const validationText = editing ? draftText : JSON.stringify(state?.content ?? state?.brief ?? {});
  const draftKey = `${validationText}\u0000${weight}\u0000${planShape}`;
  useEffect(() => {
    if (!needsValidation || !state) {
      setDraftValidation(null);
      setDraftValidationError(null);
      return;
    }
    if (!isJsonObject(validationText)) return;
    const request = validationScope.current.begin();
    const timer = setTimeout(() => {
      let parsed: IntentBrief;
      try {
        parsed = JSON.parse(validationText) as IntentBrief;
      } catch {
        return;
      }
      api.validateClarificationDraft(state.task_id, briefContentOnly(parsed), {
        weight,
        plan_shape: planShape,
        signal: request.signal,
      })
        .then((result) => {
          if (!request.isCurrent()) return;
          setDraftValidation({ key: draftKey, state: result });
          setDraftValidationError(null);
        })
        .catch((e) => {
          if (!request.isCurrent() || isAbortError(e)) return;
          setDraftValidation(null);
          setDraftValidationError({ key: draftKey, message: String(e) });
        });
    }, 150);
    return () => {
      clearTimeout(timer);
      validationScope.current.cancel();
    };
  }, [needsValidation, state?.task_id, state?.brief_version, draftKey]);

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
  const label = clarificationStatusLabel(state);
  const questions = briefQuestions(state);
  const blockingQuestions = questions.blocking;
  const openQuestions = questions.open;
  const acceptedQuestions = questions.accepted;
  const currentBrief = state.content ?? state.brief;
  const validatedDraft = needsValidation && draftValidation?.key === draftKey
    ? draftValidation.state : null;
  const validationError = needsValidation && draftValidationError?.key === draftKey
    ? draftValidationError.message : null;
  const validationPending = needsValidation && isJsonObject(validationText)
    && validatedDraft === null && validationError === null;
  // 禁用只看服务端门控；编辑时使用后端 validate 返回的权威投影。
  const gateState = effectiveBriefState(state, Boolean(validatedDraft), validatedDraft);
  const canConfirm = gateCanConfirm(gateState);
  const gateReasons = visibleGateReasons(gateState);
  const actionHint = actionHintText(gateState);
  const acceptsOpenOnConfirm = confirmAcceptIntent(gateState);
  const expectedVersion = expectedVersionOf(state);
  const draftError = needsValidation
    ? draftInvalidReason(validationText, validationPending, validationError)
    : null;
  const draftInvalid = Boolean(draftError);
  const hasBlocking = blockingQuestions.length > 0;

  const parseDraft = (): IntentBrief | null => {
    try {
      const parsed = JSON.parse(draftText);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("简报必须是 JSON 对象");
      }
      // 只提交可编辑内容字段；问题状态由服务端持有，不能被草稿文本改写。
      return briefContentOnly(parsed as IntentBrief);
    } catch (e) {
      setError(`简报 JSON 无法解析：${String(e)}`);
      return null;
    }
  };

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      const result = await fn();
      if (result && typeof result === "object"
          && "task_id" in result && "status" in result) {
        onStateUpdated?.(result as ClarificationState);
      }
      onChanged();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  // human 接受开放问题以后端返回的新状态为准；不再维护本地勾选态。
  const acceptOpenQuestions = (questionIds?: string[]) => {
    void run(async () => api.acceptClarificationQuestions(
      taskId, questionIds, { expected_version: expectedVersion }));
  };

  const start = () => run(() => api.startClarification(taskId));

  const saveDraft = () => {
    const brief = parseDraft();
    if (!brief) return;
    void run(() => api.saveClarificationDraft(
      taskId, brief, { expected_version: expectedVersion }));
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
    // Open-only state: confirm carries explicit accept intent so the backend
    // accepts the non-blocking open questions and confirms atomically.
    const acceptOpen = acceptsOpenOnConfirm;
    void run(() => api.confirmClarification(taskId, {
      brief,
      weight,
      plan_shape: planShape,
      ...(acceptOpen ? { accept_open: true } : {}),
      ...(expectedVersion !== undefined
        ? { expected_version: expectedVersion } : {}),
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
    void run(() => api.skipClarification(
      taskId, undefined, { expected_version: expectedVersion }));
  };

  const saveConfirmed = () => {
    const brief = parseDraft();
    if (!brief) return;
    void run(() => api.updateClarificationBrief(
      taskId, brief, undefined, { expected_version: expectedVersion }));
  };

  return (
    <section className={`intent-brief-card is-${state.status}`}>
      <div className="ibc-bar">
        <div className="ibc-bar-main">
          <span className="ibc-bar-heading">
            <strong>任务简报</strong>
            <span className="badge">{label}</span>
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
          {active && !canConfirm && gateReasons.length > 0 && (
            <span className="ibc-warn-dot" title={gateReasons.join("；")} />
          )}
          {actionHint && (
            <span className="muted ibc-action-hint"
              data-action-hint={state.action_hint?.kind}>
              {actionHint}
            </span>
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
              {openQuestions.length > 0 && (
                <button className="small ibc-control" disabled={busy}
                  title="由后端持久化 human 的接受决定"
                  onClick={() => acceptOpenQuestions()}>
                  接受开放问题
                </button>
              )}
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
              <button className="primary ibc-control"
                disabled={busy || !canConfirm || draftInvalid} onClick={confirm}
                title={draftError
                  ? draftError
                  : !canConfirm
                    ? gateReasons.join("；") || "服务端门控尚未允许确认"
                    : acceptsOpenOnConfirm
                      ? "点击将同时接受待处理的开放问题并确认规划"
                      : undefined}>
                确认规划
              </button>
              <button className="small danger ibc-control" disabled={busy || state.can_skip === false || weight === "strict"} onClick={skip}
                title={weight === "strict" || state.can_skip === false
                  ? "严格任务需要先确认简报" : "停止提问并直接规划，不生成已确认简报"}>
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

      {/* 禁用原因与待接受提示必须直接可见，不只放在 hover title 里。 */}
      {active && (gateReasons.length > 0 || draftError) && (
        <ul className="ibc-gate-reasons" role="status"
          aria-label={canConfirm ? "确认规划提示" : "确认规划禁用原因"}>
          {draftError && <li>{draftError}</li>}
          {gateReasons.map((reason, index) => (
            <li key={`${reason}-${index}`}>{reason}</li>
          ))}
          {canConfirm && acceptsOpenOnConfirm && (
            <li className="ibc-gate-accept-note">
              点击「确认规划」将同时接受以上开放问题
            </li>
          )}
        </ul>
      )}

      {expanded && (
        <div className="ibc-body">
          <BriefSummary
            brief={currentBrief}
            weight={weight}
            planShape={planShape}
            highlightAssumptions={changedBriefItems(briefDeltas, "assumptions")}
            highlightRisks={changedBriefItems(briefDeltas, "risks")}
          />
          {ledgerError && (
            <p className="error small">简报变更记录加载失败：{ledgerError}</p>
          )}

          {/* #462：覆盖缺口只在展开的澄清记录详情中展示，不占顶部与最终稿并排。 */}
          <CoverageWarningNotice
            coverage={resolveCoverage(gateState)}
            warnings={gateState.ledger?.coverage_warnings} />

          {blockingQuestions.length > 0 && (
            <div className="ibc-blocking" role="alert">
              <strong>阻塞性开放问题：确认前必须解决</strong>
              <ul className="ibc-open">
                {blockingQuestions.map((q) => (
                  <li key={q.id} className="ibc-question-item">
                    <QuestionMeta
                      dimension={q.dimension}
                      status="blocking"
                      blocking={q.blocking}
                    />
                    <span>{q.text}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {openQuestions.length > 0 && (
            <div className="ibc-open-group">
              <strong>待接受的开放问题</strong>
              <ul className="ibc-open">
                {openQuestions.map((q) => (
                  <li key={q.id} className="ibc-question-item">
                    <QuestionMeta
                      dimension={q.dimension}
                      status="open"
                      blocking={q.blocking}
                    />
                    <span>{q.text}</span>
                    {active && (
                      <button className="small ibc-control" disabled={busy}
                        onClick={() => acceptOpenQuestions([q.id])}>
                        接受
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {acceptedQuestions.length > 0 && (
            <p className="muted ibc-accepted-questions">
              已接受：{acceptedQuestions.map((q) => q.text).join("；")}
              {acceptedQuestions.map((q) => (
                <QuestionMeta
                  key={q.id}
                  dimension={q.dimension}
                  status="accepted"
                  blocking={q.blocking}
                />
              ))}
            </p>
          )}

          {editing && (active || state.status === "confirmed") && (
            <>
              <p className="muted ibc-editor-hint">
                仅编辑简报内容字段；开放问题状态由系统维护。
              </p>
              <textarea className="ibc-editor mono" value={draftText} disabled={busy}
                onChange={(e) => setDraftText(e.target.value)} rows={12} />
            </>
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
