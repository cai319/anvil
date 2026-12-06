import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../../api/client";
import type {
  CycleSliceRow,
  CycleSplitPlanRow,
} from "../../api/workflows";
import { Icon } from "../../components/Icon";
import { formatDateTime } from "../../time";
import {
  parseSplitPlanDraft,
  splitPlanView,
  type CycleCard,
  type SplitPlanPhase,
} from "../../splitPlan";
import { loopItemIdOf } from "../../workflowView";
import type { TaskDetailModel } from "./useTaskDetailData";

const STORAGE_PREFIX = "anvil.split-plan.";

const PLAN_TEMPLATE = JSON.stringify({
  cycles: [
    {
      cycle_key: "C1",
      title: "第一个迭代",
      delivers: ["交付物"],
      acceptance: ["验收标准"],
      entry: ["brief.md"],
      materials: [
        { kind: "file", ref: "docs/brief.md", digest: "sha256:…", must_read: true },
      ],
      slice_order: ["impl", "verify"],
    },
  ],
}, null, 2);

function readStoredPlanId(workflowId: string): string {
  try {
    return window.localStorage.getItem(STORAGE_PREFIX + workflowId) || "";
  } catch {
    return "";
  }
}

function storePlanId(workflowId: string, planId: string): void {
  try {
    window.localStorage.setItem(STORAGE_PREFIX + workflowId, planId);
  } catch {
    // 本地存储不可用不影响当前会话内的计划操作。
  }
}

function shortId(value: string): string {
  return value.length > 18 ? `${value.slice(0, 18)}…` : value;
}

function cycleTone(status: string): string {
  return status === "published" || status === "completed"
    ? "tone-green"
    : "tone-gray";
}

function phaseTone(phase: SplitPlanPhase): string {
  return phase === "published" ? "tone-green"
    : phase === "error" ? "tone-red"
      : phase === "planned" ? "tone-yellow"
        : "tone-gray";
}

function CycleCardView({
  card,
  preview = false,
}: {
  card: CycleCard;
  preview?: boolean;
}) {
  return (
    <article
      className={`split-cycle-card${preview ? " is-preview" : ""}`}
      data-testid="split-cycle-card"
      data-cycle-key={card.key}
    >
      <header className="split-cycle-head">
        <span className="split-cycle-key mono">{card.key}</span>
        <strong>{card.title}</strong>
        <span className={`status ${cycleTone(card.status)}`}>
          {preview ? "计划" : card.status}
        </span>
        {card.blockedBy.length > 0 && (
          <span className="badge gate-stale" title="阻塞依赖">
            阻塞：{card.blockedBy.join("、")}
          </span>
        )}
      </header>
      <div className="split-cycle-grid">
        <section>
          <h5>交付物</h5>
          {card.delivers.length > 0 ? (
            <ul>{card.delivers.map((item) => <li key={item}>{item}</li>)}</ul>
          ) : <p className="muted">—</p>}
        </section>
        <section>
          <h5>验收</h5>
          {card.acceptance.length > 0 ? (
            <ul>{card.acceptance.map((item) => <li key={item}>{item}</li>)}</ul>
          ) : <p className="muted">—</p>}
        </section>
        <section>
          <h5>入口物料</h5>
          {card.entryMaterials.length === 0 ? (
            <p className="muted">—</p>
          ) : (
            <ul className="split-material-list">
              {card.entryMaterials.map((material, index) => (
                <li key={`${material.ref}:${index}`}>
                  <span className="badge">{material.kind}</span>
                  <span className="mono">{material.ref || "（无 ref）"}</span>
                  {material.mustRead && <span className="badge gate-risk">必读</span>}
                  {material.digest && (
                    <span className="muted" title={material.digest}>
                      sha {material.digest.slice(0, 8)}
                    </span>
                  )}
                  {!preview && material.mustRead
                    && !(material.digest || material.archivedPath) && (
                    <span className="error">未归档</span>
                  )}
                </li>
              ))}
            </ul>
          )}
          {card.entryRefs.length > 0 && (
            <div className="muted">入口引用：{card.entryRefs.join("、")}</div>
          )}
        </section>
        <section>
          <h5>入口切片</h5>
          {card.entrySlice ? (
            <span className="mono" title={card.entrySliceId ?? undefined}>
              {card.entrySlice}
              {card.entrySliceId ? ` · ${card.entrySliceId}` : ""}
            </span>
          ) : <span className="muted">—</span>}
        </section>
      </div>
      {card.sliceOrder.length > 0 && (
        <div className="muted split-cycle-order">
          切片顺序：{card.sliceOrder.join(" → ")}
        </div>
      )}
      {!preview && !card.materialsArchived && (
        <div className="error">存在未归档的必读物料，发布前需先归档。</div>
      )}
    </article>
  );
}

function ErrorList({ errors }: { errors: string[] }) {
  if (errors.length === 0) return null;
  return (
    <ul className="split-plan-errors" data-testid="split-plan-error">
      {errors.map((error, index) => <li key={`${error}:${index}`}>{error}</li>)}
    </ul>
  );
}

/**
 * Cycle Split Plan 面板：生产者提交计划、人工发布、发布后展示 cycle 卡。
 *
 * 不替换工作流看板：它只消费 split plan 端点，未发布前不渲染执行迭代。
 */
export function SplitPlanPanel({ model }: { model: TaskDetailModel }) {
  const {
    displayWorkflow, isViewingHistory, refreshWorkflow, workflowView,
  } = model;
  const wid = displayWorkflow?.id ?? "";
  // loop 标识来自 slices 读模型时已经是 canonical loop_item_id；旧回退则是
  // loop step id，后端同样会归一化，二者都不需要用户手填原始 id。
  const loopOptions = workflowView?.loops ?? [];
  const defaultLoopId = loopOptions[0] ? loopItemIdOf(loopOptions[0]) : "";

  const [plan, setPlan] = useState<CycleSplitPlanRow | null>(null);
  const [slicesByCycle, setSlicesByCycle] = useState<Record<string, CycleSliceRow[]>>({});
  const [loading, setLoading] = useState(false);
  const [planError, setPlanError] = useState<string | null>(null);
  const [formErrors, setFormErrors] = useState<string[]>([]);
  const [loopItemId, setLoopItemId] = useState("");
  const [producerSliceId, setProducerSliceId] = useState("");
  const [planText, setPlanText] = useState(PLAN_TEMPLATE);
  const [busy, setBusy] = useState<"submit" | "publish" | null>(null);
  const [loadId, setLoadId] = useState("");

  const loadPlan = useCallback(async (planId: string): Promise<void> => {
    const id = planId.trim();
    if (!id) return;
    setLoading(true);
    setPlanError(null);
    try {
      const row = await api.getCycleSplitPlan(id);
      setPlan(row);
      setLoadId("");
      storePlanId(wid, row.plan_id);
      if (row.loop_item_id) setLoopItemId(row.loop_item_id);
      if (row.producer_slice_id) setProducerSliceId(row.producer_slice_id);
    } catch (error) {
      setPlanError(`加载计划失败：${String(error)}`);
    } finally {
      setLoading(false);
    }
  }, [wid]);

  useEffect(() => {
    setPlan(null);
    setSlicesByCycle({});
    setPlanError(null);
    setFormErrors([]);
    setLoopItemId("");
    if (!wid) return;
    const stored = readStoredPlanId(wid);
    if (stored) void loadPlan(stored);
  }, [wid, loadPlan]);

  // 默认选中第一个 loop，避免要求用户输入一个与后端 hash 不一致的原始 id。
  useEffect(() => {
    if (!loopItemId && defaultLoopId) setLoopItemId(defaultLoopId);
  }, [loopItemId, defaultLoopId]);

  // 发布后补拉每个 cycle 的切片，用于解析入口切片 id。
  useEffect(() => {
    if (!plan || plan.state !== "published") {
      setSlicesByCycle({});
      return;
    }
    const cycles = plan.cycles ?? [];
    if (cycles.length === 0) return;
    let alive = true;
    Promise.all(cycles.map(async (cycle) => {
      try {
        const response = await api.getCycleSlices(plan.workflow_id, cycle.cycle_id);
        return [cycle.cycle_id, response.slices ?? []] as const;
      } catch {
        return [cycle.cycle_id, [] as CycleSliceRow[]] as const;
      }
    })).then((entries) => {
      if (alive) setSlicesByCycle(Object.fromEntries(entries));
    });
    return () => { alive = false; };
  }, [plan]);

  const view = useMemo(
    () => splitPlanView(plan, slicesByCycle),
    [plan, slicesByCycle],
  );

  const producerOptions = (displayWorkflow?.steps ?? []).filter(
    (step) => step.kind === "plan_slices" || String(step.slice_kind) === "split_plan",
  );

  const submitPlan = async () => {
    setPlanError(null);
    const parsed = parseSplitPlanDraft(planText);
    const errors = [...parsed.errors];
    if (!loopItemId.trim()) errors.push("请选择 loop");
    if (!producerSliceId.trim()) errors.push("请填写 producer_slice_id");
    setFormErrors(errors);
    if (errors.length > 0 || !parsed.draft) return;
    setBusy("submit");
    try {
      const row = await api.submitCycleSplitPlan(wid, {
        loop_item_id: loopItemId.trim(),
        producer_slice_id: producerSliceId.trim(),
        plan: JSON.parse(planText),
      });
      setPlan(row);
      setFormErrors([]);
      storePlanId(wid, row.plan_id);
      void refreshWorkflow();
    } catch (error) {
      setPlanError(`提交失败：${String(error)}`);
    } finally {
      setBusy(null);
    }
  };

  const publishPlan = async () => {
    if (!plan) return;
    setBusy("publish");
    setPlanError(null);
    try {
      const row = await api.publishCycleSplitPlan(plan.plan_id);
      setPlan(row);
      storePlanId(wid, row.plan_id);
      void refreshWorkflow();
    } catch (error) {
      setPlanError(`发布失败：${String(error)}`);
    } finally {
      setBusy(null);
    }
  };

  if (!displayWorkflow) return null;
  const readOnly = isViewingHistory;

  return (
    <details
      className="wf-split-plan"
      data-testid="split-plan-panel"
      open={view.phase !== "empty"}
    >
      <summary>
        <span className="wf-loop-mark">
          <Icon name="git-branch" size={12} /> 迭代拆分计划
        </span>
        <span className={`status ${phaseTone(view.phase)}`}>{view.label}</span>
        {view.planId && (
          <span className="muted mono" title={view.planId}>
            计划 {shortId(view.planId)}
          </span>
        )}
        {view.summary.cycleCount > 0 && (
          <span className="muted">
            {view.summary.cycleCount} 个迭代 · {view.summary.sliceCount} 个切片
          </span>
        )}
      </summary>

      <div className="split-plan-body">
        {planError && (
          <p className="error" data-testid="split-plan-api-error">{planError}</p>
        )}

        {view.phase === "empty" && (
          <p className="muted" data-testid="split-plan-empty">
            还没有提交迭代拆分计划。正常流程由 loop 的生产者角色自动提交；
            human 在这里审核并发布。发布前不会出现执行迭代。
          </p>
        )}

        {plan && (
          <div className="split-plan-meta">
            <span className="mono" title={plan.plan_id}>{plan.plan_id}</span>
            <span className="muted">loop {plan.loop_item_id || "—"}</span>
            <span className="muted">producer {plan.producer_slice_id || "—"}</span>
            <span className={`status ${phaseTone(view.phase)}`}>{view.label}</span>
            {view.publishedAt && (
              <span className="muted">发布于 {formatDateTime(view.publishedAt)}</span>
            )}
          </div>
        )}

        {view.phase === "error" && <ErrorList errors={view.errors} />}

        {(view.phase === "planned" || view.phase === "rejected")
          && view.preview.length > 0 && (
          <section className="split-plan-preview">
            <h4>
              计划预览
              <span className="muted">（未发布，不产生执行迭代）</span>
            </h4>
            <div className="split-cycle-list">
              {view.preview.map((card) => (
                <CycleCardView key={`preview-${card.key}`} card={card} preview />
              ))}
            </div>
            {view.phase === "planned" && !readOnly && (
              <div className="split-plan-actions">
                <button className="small primary" disabled={busy !== null}
                  onClick={() => void publishPlan()}>
                  {busy === "publish" ? "发布中…" : "审核并发布计划"}
                </button>
                <span className="muted">
                  请先核对迭代、范围、验收与物料；发布会激活迭代并创建切片，
                  物料需先完成不可变归档。
                </span>
              </div>
            )}
          </section>
        )}

        {view.phase === "published" && (
          <section className="split-plan-published" data-testid="split-plan-published">
            <h4>执行迭代 <span className="muted">{view.cycles.length}</span></h4>
            {view.cycles.length === 0 && (
              <p className="muted">计划已发布，但还没有可显示的迭代。</p>
            )}
            <div className="split-cycle-list">
              {view.cycles.map((card) => (
                <CycleCardView key={card.cycleId ?? card.key} card={card} />
              ))}
            </div>
          </section>
        )}

        {!readOnly && (
          <details className="split-plan-form">
            <summary>高级：手动提交/恢复计划</summary>
            <div className="split-plan-form-body">
              <p className="muted">
                正常流程由生产者角色自动提交；仅在生产者失败、迁移或需要人工
                恢复时使用。
              </p>
              <div className="split-plan-form-row">
                <label>
                  loop
                  <select value={loopItemId} disabled={busy !== null}
                    data-testid="split-plan-loop"
                    onChange={(event) => setLoopItemId(event.target.value)}>
                    <option value="">选择 loop</option>
                    {loopOptions.map((loop) => {
                      const loopId = loopItemIdOf(loop);
                      return (
                        <option key={loopId} value={loopId} title={loopId}>
                          {shortId(loopId)} · {loop.slice_count} 切片
                        </option>
                      );
                    })}
                    {loopItemId
                      && !loopOptions.some(
                        (loop) => loopItemIdOf(loop) === loopItemId) && (
                      <option key={loopItemId} value={loopItemId}
                        title={loopItemId}>
                        当前计划 {shortId(loopItemId)}
                      </option>
                    )}
                  </select>
                </label>
                <label>
                  producer_slice_id
                  <input value={producerSliceId} disabled={busy !== null}
                    list="split-plan-producers"
                    placeholder="前置 Split Plan 切片"
                    onChange={(event) => setProducerSliceId(event.target.value)} />
                </label>
                <datalist id="split-plan-producers">
                  {producerOptions.map((step) => (
                    <option key={step.step_id} value={step.step_id}>
                      {step.title || step.step_id}
                    </option>
                  ))}
                </datalist>
              </div>
              <label className="split-plan-form-plan">
                计划 JSON
                <textarea value={planText} disabled={busy !== null}
                  rows={14} spellCheck={false}
                  onChange={(event) => setPlanText(event.target.value)} />
              </label>
              <ErrorList errors={formErrors} />
              <div className="split-plan-actions">
                <button className="small primary" disabled={busy !== null}
                  onClick={() => void submitPlan()}>
                  {busy === "submit" ? "提交中…" : "校验并提交"}
                </button>
                <span className="muted">
                  提交只做整份计划校验，不会激活迭代；通过后由人工发布。
                </span>
              </div>
            </div>
          </details>
        )}

        <div className="split-plan-load">
          <input value={loadId} disabled={loading || busy !== null}
            placeholder="已有计划 id（plan_…）"
            onChange={(event) => setLoadId(event.target.value)} />
          <button className="small" disabled={!loadId.trim() || loading || busy !== null}
            onClick={() => void loadPlan(loadId)}>
            加载
          </button>
          {loading && <span className="muted">加载中…</span>}
        </div>
      </div>
    </details>
  );
}
