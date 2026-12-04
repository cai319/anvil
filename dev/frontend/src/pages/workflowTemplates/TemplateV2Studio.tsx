/**
 * Template v2 编辑器（#228）：Meeple 面板 + Logical Step 编辑器。
 *
 * v2 模板只展示 Meeple/Logical Step 与 entry/acceptance；不出现具体 Role，
 * 也没有 cycle 实例/循环阶段 UI。旧的 schema_version=1 模板仍走原画布编辑器。
 */
import { useEffect, useState } from "react";
import type {
  TemplateDecisionFields,
  TemplateDecisionOption,
  TemplateLogicalStep,
  TemplateLogicalStepKind,
  TemplateStepKind,
  TemplateStepV2,
  TemplateValidationIssue,
  WorkflowTemplateDefinition,
  WorkflowTemplateDefinitionV2,
} from "../../api/client";
import { Icon } from "../../components/Icon";
import {
  DECISION_AUTHORITIES,
  DECISION_OPTION_DECISIONS,
  LOGICAL_STEP_KINDS,
  LOOP_KINDS,
  RISK_LEVELS,
  STEP_KINDS,
  addLogicalStep,
  addMeeple,
  addStep,
  forbiddenV2Fields,
  issueScope,
  itemsToLines,
  linesToItems,
  meepleUsage,
  nextMeepleKey,
  producerCandidates,
  removeLogicalStep,
  removeMeeple,
  removeStep,
  setStepKind,
  updateLogicalStep,
  updateStep,
} from "../../templates/v2EditorModel";
import type { WorkflowTemplatesWorkspace } from "./useWorkflowTemplatesWorkspace";

const STEP_KIND_LABEL: Record<TemplateStepKind, string> = {
  flat: "普通步骤",
  loop: "循环步骤",
  split_plan: "切片计划",
  decision: "决策",
};

const LOGICAL_KIND_LABEL: Record<TemplateLogicalStepKind, string> = {
  task: "任务",
  decision: "决策",
};

const DECISION_AUTHORITY_LABEL: Record<string, string> = {
  "": "按步骤派生",
  ai: "AI",
  human: "人工",
  joint: "AI + 人工",
};

function asDefinition(ws: WorkflowTemplatesWorkspace): WorkflowTemplateDefinitionV2 {
  return ws.definition as unknown as WorkflowTemplateDefinitionV2;
}

/** 结构变更（增删）进入撤销栈；纯文本输入只标脏，避免逐字压栈。 */
function applyStructural(ws: WorkflowTemplatesWorkspace, next: WorkflowTemplateDefinitionV2) {
  ws.commit(next as unknown as WorkflowTemplateDefinition, ws.layout);
}

function applyEdit(ws: WorkflowTemplatesWorkspace, next: WorkflowTemplateDefinitionV2) {
  ws.changeDefinition(next as unknown as WorkflowTemplateDefinition);
}

function meepleLabel(definition: WorkflowTemplateDefinitionV2, key?: string | null): string {
  const slot = definition.meeple_slots.find((item) => item.meeple_key === key);
  return slot ? `${slot.label} · ${slot.meeple_key}` : "未选择 Meeple";
}

type ReviewFieldsValue = TemplateDecisionFields & {
  reviewer_meeple?: string | null;
  verifier_meeple?: string | null;
};

/** Reviewer/verifier + gate controls shared by Steps and Logical Steps. */
function ReviewFields({ value, disabled, slots, showGate, onChange }: {
  value: ReviewFieldsValue;
  disabled: boolean;
  slots: WorkflowTemplateDefinitionV2["meeple_slots"];
  showGate: boolean;
  onChange: (patch: Partial<ReviewFieldsValue>) => void;
}) {
  // verifier_meeple maps to workflow_steps.reviewer; reviewer_meeple maps to
  // the task-level board reviewer set. They are separate fields.
  return (
    <>
      <div className="wft-field-row">
        <div className="field"><span>步骤验证 Meeple（verifier_meeple）</span>
          <select value={value.verifier_meeple || ""} disabled={disabled}
            onChange={(e) => onChange({ verifier_meeple: e.target.value || null })}>
            <option value="">不设置</option>
            {slots.map((slot) => (
              <option key={slot.meeple_key} value={slot.meeple_key}>
                {slot.label} · {slot.meeple_key}
              </option>
            ))}
          </select>
        </div>
        <div className="field"><span>问题板审查 Meeple（reviewer_meeple）</span>
          <select value={value.reviewer_meeple || ""} disabled={disabled}
            onChange={(e) => onChange({ reviewer_meeple: e.target.value || null })}>
            <option value="">不设置</option>
            {slots.map((slot) => (
              <option key={slot.meeple_key} value={slot.meeple_key}>
                {slot.label} · {slot.meeple_key}
              </option>
            ))}
          </select>
        </div>
      </div>
      <p className="muted wft-panel-note">
        verifier_meeple 是步骤验证者（编译为 workflow_steps.reviewer）；
        reviewer_meeple 是任务级问题板审查者（写入任务的问题板审查者集合），
        两者可以不同，也可都留空。
      </p>
      <div className="field"><span>证据</span>
        <label className="wft-check">
          <input type="checkbox" checked={Boolean(value.evidence_required)}
            disabled={disabled}
            onChange={(e) => onChange({ evidence_required: e.target.checked })} />
          需要证据
        </label>
      </div>
      {showGate && (
        <label className="wft-check">
          <input type="checkbox" checked={Boolean(value.gate)} disabled={disabled}
            onChange={(e) => onChange({ gate: e.target.checked })} />
          人工审核门（gate）
        </label>
      )}
    </>
  );
}

/** Decision metadata shared by decision Steps and decision Logical Steps. */
function DecisionFields({ value, disabled, targets, onChange }: {
  value: TemplateDecisionFields;
  disabled: boolean;
  targets: { id: string; title: string; gate?: boolean }[];
  onChange: (patch: Partial<TemplateDecisionFields>) => void;
}) {
  const targetsById = new Map(targets.map((target) => [target.id, target]));
  const options: TemplateDecisionOption[] = value.decision_options || [];
  const setOptions = (next: TemplateDecisionOption[]) =>
    onChange({ decision_options: next });
  return (
    <section className="wft-v2-loop">
      <h3>决策配置</h3>
      <div className="field"><span>打回目标（on_reject，必须是上游）</span>
        <div className="wft-chips">
          {(value.on_reject || []).length === 0 && <span className="muted">未设置</span>}
          {(value.on_reject || []).map((target) => (
            <span className="wft-chip" key={target}>
              {targetsById.get(target)?.title || target}
              <button className="wft-chip-x" title={`移除打回目标 ${target}`}
                disabled={disabled}
                onClick={() => onChange({
                  on_reject: (value.on_reject || []).filter((item) => item !== target),
                })}>
                <Icon name="x" size={10} />
              </button>
            </span>
          ))}
        </div>
        <select value="" disabled={disabled} onChange={(e) => {
          if (!e.target.value) return;
          onChange({
            on_reject: [...new Set([...(value.on_reject || []), e.target.value])],
          });
        }}>
          <option value="">+ 添加打回目标…</option>
          {targets.filter((target) => !target.gate
            && !(value.on_reject || []).includes(target.id))
            .map((target) => (
              <option key={target.id} value={target.id}>
                {target.id} · {target.title}
              </option>
            ))}
        </select>
      </div>
      <div className="wft-field-row">
        <div className="field"><span>决策权限</span>
          <select value={value.decision_authority || ""} disabled={disabled}
            onChange={(e) => onChange({
              decision_authority: e.target.value as TemplateDecisionFields["decision_authority"],
            })}>
            {DECISION_AUTHORITIES.map((authority) => (
              <option key={authority || "derived"} value={authority}>
                {DECISION_AUTHORITY_LABEL[authority]}
              </option>
            ))}
          </select>
        </div>
        <div className="field"><span>风险等级</span>
          <select value={value.risk_level || "normal"} disabled={disabled}
            onChange={(e) => onChange({
              risk_level: e.target.value as TemplateDecisionFields["risk_level"],
            })}>
            {RISK_LEVELS.map((risk) => <option key={risk} value={risk}>{risk}</option>)}
          </select>
        </div>
        <div className="field"><span>最大返工</span>
          <input type="number" min={0} value={value.max_rework ?? 2} disabled={disabled}
            onChange={(e) => onChange({ max_rework: Number(e.target.value) })} />
        </div>
      </div>
      <label className="wft-check">
        <input type="checkbox" checked={value.reversible !== false} disabled={disabled}
          onChange={(e) => onChange({ reversible: e.target.checked })} />
        可逆（reversible）
      </label>
      <div className="field"><span>决策问题</span>
        <textarea rows={2} value={value.decision_question || ""} disabled={disabled}
          onChange={(e) => onChange({ decision_question: e.target.value })} />
      </div>
      <div className="field"><span>决策选项</span>
        {options.map((option, index) => (
          <div className="wft-field-row" key={`${option.decision}-${index}`}>
            <select value={option.decision} disabled={disabled}
              onChange={(e) => setOptions(options.map((item, itemIndex) => itemIndex === index
                ? { ...item, decision: e.target.value as TemplateDecisionOption["decision"] }
                : item))}>
              {DECISION_OPTION_DECISIONS.map((decision) => (
                <option key={decision} value={decision}>{decision}</option>
              ))}
            </select>
            <input value={option.label || ""} placeholder="选项说明" disabled={disabled}
              onChange={(e) => setOptions(options.map((item, itemIndex) => itemIndex === index
                ? { ...item, label: e.target.value }
                : item))} />
            <label className="wft-check">
              <input type="checkbox" checked={Boolean(option.requires_note)}
                disabled={disabled}
                onChange={(e) => setOptions(options.map((item, itemIndex) => itemIndex === index
                  ? { ...item, requires_note: e.target.checked }
                  : item))} />
              需备注
            </label>
            <button className="small danger" disabled={disabled}
              onClick={() => setOptions(options.filter((_, itemIndex) => itemIndex !== index))}>
              删除
            </button>
          </div>
        ))}
        <button className="small" disabled={disabled}
          onClick={() => setOptions([...options, { decision: "approve", label: "" }])}>
          + 决策选项
        </button>
      </div>
      <div className="field"><span>升级触发（escalate，每行一条）</span>
        <textarea rows={2} value={itemsToLines(value.escalate)} disabled={disabled}
          onChange={(e) => onChange({ escalate: linesToItems(e.target.value) })} />
      </div>
    </section>
  );
}

/** 左侧/中间：工具栏 + 步骤列表 + 选中步骤/Logical Step 编辑器。 */
export function TemplateV2Editor({ ws }: { ws: WorkflowTemplatesWorkspace }) {
  const definition = asDefinition(ws);
  const steps = definition.steps;
  const selected = steps.find((step) => step.step_id === ws.v2SelectedStepId) || null;
  const selectedLogical = selected?.loop?.body.find(
    (logical) => logical.logical_step_id === ws.v2SelectedLogicalStepId,
  ) || null;

  useEffect(() => {
    if (steps.length && !steps.some((step) => step.step_id === ws.v2SelectedStepId)) {
      ws.setV2SelectedStepId(steps[0].step_id);
    }
    if (!steps.length && ws.v2SelectedStepId) ws.setV2SelectedStepId(null);
  }, [steps, ws.v2SelectedStepId, ws.setV2SelectedStepId]);

  const addNew = (kind: TemplateStepKind) => {
    const next = addStep(definition, kind);
    applyStructural(ws, next);
    ws.setV2SelectedStepId(next.steps[next.steps.length - 1]?.step_id || null);
    ws.setV2SelectedLogicalStepId(null);
  };

  const removeSelected = () => {
    if (!selected) return;
    applyStructural(ws, removeStep(definition, selected.step_id));
    ws.setV2SelectedStepId(null);
    ws.setV2SelectedLogicalStepId(null);
  };

  const editStep = (patch: Partial<TemplateStepV2>) => {
    if (!selected) return;
    applyEdit(ws, updateStep(definition, selected.step_id, patch));
  };

  const editLogical = (patch: Partial<TemplateLogicalStep>) => {
    if (!selected || !selectedLogical) return;
    applyEdit(ws, updateLogicalStep(
      definition, selected.step_id, selectedLogical.logical_step_id, patch));
  };

  return (
    <section className="wft-canvas-wrap">
      <div className="wft-toolbar">
        <div className="wft-toolbar-row wft-toolbar-main">
          <input className="wft-name" value={ws.meta.name} disabled={!ws.editable}
            title={ws.meta.name || "模板名称"}
            onChange={(e) => ws.changeMeta({ name: e.target.value })}
            placeholder="模板名称" />
          <span className="wft-dirty">
            {ws.archived
              ? "已归档 · 只读"
              : ws.dirty ? "未保存" : ws.template?.published_version
                ? `已发布 v${ws.template.published_version}` : "草稿"}
          </span>
          <span className="wft-generation-badge v2"
            title="v2 模板：Meeple / Logical Step">v2</span>
          <span className="wft-toolbar-spacer" />
          <button className="small" onClick={ws.onSave} disabled={!ws.editable || ws.busy}>保存草稿</button>
          <button className="primary small" onClick={ws.onPublish} disabled={!ws.editable || ws.busy}>发布</button>
          {ws.template && (
            <button className="small danger" onClick={ws.onDeleteTemplate}
              disabled={ws.busy || ws.inUse}
              title={ws.inUse ? "仍有运行中 workflow 或未完成任务使用此模板" : "永久删除模板及全部版本"}>
              删除模板
            </button>
          )}
        </div>
        <div className="wft-toolbar-row wft-toolbar-tools">
          <button className="small" onClick={ws.undo} disabled={!ws.editable || !ws.past.length}>
            <Icon name="refresh" size={12} />撤销
          </button>
          <button className="small" onClick={ws.redo} disabled={!ws.editable || !ws.future.length}>
            <Icon name="refresh" size={12} />重做
          </button>
          <button className="small" onClick={() => addNew("flat")} disabled={!ws.editable}>+ 步骤</button>
          <button className="small" onClick={() => addNew("loop")} disabled={!ws.editable}>+ 循环步骤</button>
          <button className="small" onClick={() => addNew("split_plan")} disabled={!ws.editable}>+ 切片计划</button>
          <button className="small" onClick={() => addNew("decision")} disabled={!ws.editable}>+ 决策</button>
          <button className="small" onClick={ws.onValidate} disabled={!ws.template || ws.busy}>校验</button>
          <button className="small" onClick={() => ws.setShowVersions(true)} disabled={!ws.template}>版本</button>
        </div>
      </div>
      {ws.notice && <p className="muted wft-notice">{ws.notice}</p>}
      <p className="muted wft-canvas-hint">
        模板 v2 只描述 Meeple 与 Logical Step。此处不显示 Role、循环阶段或 cycle；
        角色绑定在实际 workflow 中完成。
      </p>

      <div className="wft-v2-studio">
        <div className="wft-v2-steps">
          <h3>步骤 · {steps.length}</h3>
          {steps.length === 0 && <p className="muted">还没有步骤。用上方按钮新增。</p>}
          {steps.map((step) => {
            const kind = (step.kind || "flat") as TemplateStepKind;
            const active = step.step_id === ws.v2SelectedStepId;
            return (
              <button type="button" key={step.step_id}
                className={`wft-v2-step ${active ? "active" : ""}`}
                onClick={() => {
                  ws.setV2SelectedStepId(step.step_id);
                  ws.setV2SelectedLogicalStepId(null);
                }}>
                <span className="mono">{step.step_id}</span>
                <span className="wft-v2-step-kind">{STEP_KIND_LABEL[kind]}</span>
                <strong>{step.title || "未命名步骤"}</strong>
                <span className="muted">
                  {kind === "loop"
                    ? `${step.loop?.body.length || 0} 个 Logical Step`
                    : meepleLabel(definition, step.meeple_slot)}
                </span>
              </button>
            );
          })}
        </div>

        <div className="wft-v2-detail">
          {!selected ? (
            <p className="muted">选择一个步骤编辑。</p>
          ) : (
            <>
              <div className="wft-panel-title">
                <h3>步骤 {selected.step_id}</h3>
                <button className="small danger" onClick={removeSelected} disabled={!ws.editable}>
                  删除步骤
                </button>
              </div>
              <div className="wft-field-row">
                <div className="field"><span>标题</span>
                  <input value={selected.title || ""} disabled={!ws.editable}
                    onChange={(e) => editStep({ title: e.target.value })} />
                </div>
                <div className="field"><span>类型</span>
                  <select value={(selected.kind || "flat")} disabled={!ws.editable}
                    onChange={(e) => applyStructural(ws, setStepKind(
                      definition, selected.step_id, e.target.value as TemplateStepKind))}>
                    {STEP_KINDS.map((kind) => (
                      <option key={kind} value={kind}>{STEP_KIND_LABEL[kind]}</option>
                    ))}
                  </select>
                </div>
              </div>
              <div className="field"><span>指令</span>
                <textarea rows={3} value={selected.instructions || ""} disabled={!ws.editable}
                  onChange={(e) => editStep({ instructions: e.target.value })} />
              </div>
              {(selected.kind || "flat") !== "loop" && (
                <>
                  <div className="field"><span>Meeple（模板槽位，不是具体 Role）</span>
                    <select value={selected.meeple_slot || ""} disabled={!ws.editable}
                      onChange={(e) => editStep({ meeple_slot: e.target.value })}>
                      <option value="">选择 Meeple…</option>
                      {definition.meeple_slots.map((slot) => (
                        <option key={slot.meeple_key} value={slot.meeple_key}>
                          {slot.label} · {slot.meeple_key}
                        </option>
                      ))}
                    </select>
                  </div>
                  <label className="wft-check"><input type="checkbox"
                    checked={Boolean(selected.subagent_hint)} disabled={!ws.editable}
                    onChange={(e) => editStep({ subagent_hint: e.target.checked })} />
                    {" "}允许运行时只读子代理（hint；运行时不支持时自动降级）</label>
                  <ReviewFields value={selected} disabled={!ws.editable}
                    slots={definition.meeple_slots}
                    showGate={(selected.kind || "flat") !== "decision"}
                    onChange={editStep} />
                  {(selected.kind || "flat") === "decision" && (
                    <DecisionFields value={selected} disabled={!ws.editable}
                      targets={steps.filter((step) => step.step_id !== selected.step_id
                        && (step.kind || "flat") !== "loop")
                        .map((step) => ({
                          id: step.step_id,
                          title: step.title || "未命名",
                          gate: Boolean(step.gate),
                        }))}
                      onChange={editStep} />
                  )}
                </>
              )}
              <div className="field"><span>入口准则（每行一条）</span>
                <textarea rows={2} value={itemsToLines(selected.entry)} disabled={!ws.editable}
                  onChange={(e) => editStep({ entry: linesToItems(e.target.value) })} />
              </div>
              <div className="field"><span>验收（出口准则，每行一条）</span>
                <textarea rows={3} value={itemsToLines(selected.acceptance)} disabled={!ws.editable}
                  onChange={(e) => editStep({ acceptance: linesToItems(e.target.value) })} />
              </div>
              <div className="field"><span>上游依赖</span>
                <div className="wft-chips">
                  {(selected.depends_on || []).length === 0 && <span className="muted">无</span>}
                  {(selected.depends_on || []).map((dep) => (
                    <span className="wft-chip" key={dep}>
                      {dep}
                      <button className="wft-chip-x" title={`移除依赖 ${dep}`} disabled={!ws.editable}
                        onClick={() => editStep({
                          depends_on: (selected.depends_on || []).filter((item) => item !== dep),
                        })}>
                        <Icon name="x" size={10} />
                      </button>
                    </span>
                  ))}
                </div>
                <select value="" disabled={!ws.editable} onChange={(e) => {
                  if (!e.target.value) return;
                  editStep({ depends_on: [...new Set([...(selected.depends_on || []), e.target.value])] });
                }}>
                  <option value="">+ 添加上游依赖…</option>
                  {steps.filter((step) => step.step_id !== selected.step_id
                    && !(selected.depends_on || []).includes(step.step_id))
                    .map((step) => (
                      <option key={step.step_id} value={step.step_id}>
                        {step.step_id} · {step.title || "未命名"}
                      </option>
                    ))}
                </select>
              </div>

              {(selected.kind || "flat") === "loop" && selected.loop && (
                <section className="wft-v2-loop">
                  <h3>循环步骤 · Logical Step</h3>
                  <div className="wft-field-row">
                    <div className="field"><span>loop_key</span>
                      <input value={selected.loop.loop_key} disabled={!ws.editable}
                        onChange={(e) => editStep({
                          loop: { ...selected.loop!, loop_key: e.target.value },
                        })} />
                    </div>
                    <div className="field"><span>loop_kind</span>
                      <select value={selected.loop.loop_kind} disabled={!ws.editable}
                        onChange={(e) => editStep({
                          loop: { ...selected.loop!, loop_kind: e.target.value as typeof LOOP_KINDS[number] },
                        })}>
                        {LOOP_KINDS.map((kind) => <option key={kind} value={kind}>{kind}</option>)}
                      </select>
                    </div>
                  </div>
                  <div className="field"><span>切片计划 producer（必须是普通/切片计划步骤）</span>
                    <select value={selected.split_plan_producer_step_id || ""} disabled={!ws.editable}
                      onChange={(e) => editStep({ split_plan_producer_step_id: e.target.value })}>
                      <option value="">选择 producer…</option>
                      {producerCandidates(definition).map((step) => (
                        <option key={step.step_id} value={step.step_id}>
                          {step.step_id} · {step.title || "未命名"}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div className="field"><span>Logical Step 列表（2–6 个）</span>
                    <div className="wft-v2-logicals">
                      {selected.loop.body.length === 0 && <span className="muted">还没有 Logical Step。</span>}
                      {selected.loop.body.map((logical) => (
                        <button type="button" key={logical.logical_step_id}
                          className={`wft-v2-logical ${logical.logical_step_id === ws.v2SelectedLogicalStepId ? "active" : ""}`}
                          onClick={() => ws.setV2SelectedLogicalStepId(logical.logical_step_id)}>
                          <span className="mono">{logical.logical_step_id}</span>
                          <strong>{logical.title || "未命名"}</strong>
                          <span className="muted">{meepleLabel(definition, logical.meeple_slot)}</span>
                        </button>
                      ))}
                    </div>
                    <button className="small" disabled={!ws.editable || selected.loop.body.length >= 6}
                      onClick={() => {
                        const next = addLogicalStep(definition, selected.step_id);
                        applyStructural(ws, next);
                      }}>
                      + Logical Step
                    </button>
                  </div>
                  {selectedLogical ? (
                    <div className="wft-v2-logical-editor">
                      <div className="wft-panel-title">
                        <strong>Logical Step {selectedLogical.logical_step_id}</strong>
                        <button className="small danger" disabled={!ws.editable}
                          onClick={() => {
                            applyStructural(ws, removeLogicalStep(
                              definition, selected.step_id, selectedLogical.logical_step_id));
                            ws.setV2SelectedLogicalStepId(null);
                          }}>删除</button>
                      </div>
                      <div className="wft-field-row">
                        <div className="field"><span>标题</span>
                          <input value={selectedLogical.title || ""} disabled={!ws.editable}
                            onChange={(e) => editLogical({ title: e.target.value })} />
                        </div>
                        <div className="field"><span>类型</span>
                          <select value={selectedLogical.kind || "task"} disabled={!ws.editable}
                            onChange={(e) => applyEdit(ws, updateLogicalStep(
                              definition, selected.step_id, selectedLogical.logical_step_id,
                              { kind: e.target.value as TemplateLogicalStepKind }))}>
                            {LOGICAL_STEP_KINDS.map((kind) => (
                              <option key={kind} value={kind}>{LOGICAL_KIND_LABEL[kind]}</option>
                            ))}
                          </select>
                        </div>
                        <div className="field"><span>Meeple</span>
                          <select value={selectedLogical.meeple_slot || ""} disabled={!ws.editable}
                            onChange={(e) => editLogical({ meeple_slot: e.target.value })}>
                            <option value="">选择 Meeple…</option>
                            {definition.meeple_slots.map((slot) => (
                              <option key={slot.meeple_key} value={slot.meeple_key}>
                                {slot.label} · {slot.meeple_key}
                              </option>
                            ))}
                          </select>
                        </div>
                      </div>
                      <label className="wft-check"><input type="checkbox"
                        checked={Boolean(selectedLogical.subagent_hint)}
                        disabled={!ws.editable}
                        onChange={(e) => editLogical({
                          subagent_hint: e.target.checked,
                        })} />
                        {" "}允许运行时只读子代理（hint；运行时不支持时自动降级）</label>
                      <ReviewFields value={selectedLogical} disabled={!ws.editable}
                        slots={definition.meeple_slots}
                        showGate={(selectedLogical.kind || "task") !== "decision"}
                        onChange={editLogical} />
                      {(selectedLogical.kind || "task") === "decision" && (
                        <DecisionFields value={selectedLogical} disabled={!ws.editable}
                          targets={selected.loop!.body
                            .filter((logical) => logical.logical_step_id
                              !== selectedLogical.logical_step_id)
                            .map((logical) => ({
                              id: logical.logical_step_id,
                              title: logical.title || "未命名",
                              gate: Boolean(logical.gate),
                            }))}
                          onChange={editLogical} />
                      )}
                      <div className="field"><span>入口准则（每行一条）</span>
                        <textarea rows={2} value={itemsToLines(selectedLogical.entry)} disabled={!ws.editable}
                          onChange={(e) => applyEdit(ws, updateLogicalStep(
                            definition, selected.step_id, selectedLogical.logical_step_id,
                            { entry: linesToItems(e.target.value) }))} />
                      </div>
                      <div className="field"><span>验收（出口准则，每行一条）</span>
                        <textarea rows={3} value={itemsToLines(selectedLogical.acceptance)} disabled={!ws.editable}
                          onChange={(e) => applyEdit(ws, updateLogicalStep(
                            definition, selected.step_id, selectedLogical.logical_step_id,
                            { acceptance: linesToItems(e.target.value) }))} />
                      </div>
                      <div className="field"><span>上游 Logical Step</span>
                        <div className="wft-chips">
                          {(selectedLogical.depends_on || []).length === 0 && <span className="muted">无</span>}
                          {(selectedLogical.depends_on || []).map((dep) => (
                            <span className="wft-chip" key={dep}>
                              {dep}
                              <button className="wft-chip-x" title={`移除依赖 ${dep}`} disabled={!ws.editable}
                                onClick={() => applyEdit(ws, updateLogicalStep(
                                  definition, selected.step_id, selectedLogical.logical_step_id,
                                  { depends_on: (selectedLogical.depends_on || []).filter((item) => item !== dep) }))}>
                                <Icon name="x" size={10} />
                              </button>
                            </span>
                          ))}
                        </div>
                        <select value="" disabled={!ws.editable} onChange={(e) => {
                          if (!e.target.value) return;
                          applyEdit(ws, updateLogicalStep(
                            definition, selected.step_id, selectedLogical.logical_step_id,
                            { depends_on: [...new Set([
                              ...(selectedLogical.depends_on || []), e.target.value,
                            ])] }));
                        }}>
                          <option value="">+ 添加上游 Logical Step…</option>
                          {selected.loop!.body.filter((logical) => (
                            logical.logical_step_id !== selectedLogical.logical_step_id
                            && !(selectedLogical.depends_on || []).includes(logical.logical_step_id)
                          )).map((logical) => (
                            <option key={logical.logical_step_id} value={logical.logical_step_id}>
                              {logical.logical_step_id} · {logical.title || "未命名"}
                            </option>
                          ))}
                        </select>
                      </div>
                    </div>
                  ) : (
                    <p className="muted">选择一个 Logical Step 编辑 entry/acceptance。</p>
                  )}
                </section>
              )}
            </>
          )}
        </div>
      </div>
    </section>
  );
}

function mergedIssues(ws: WorkflowTemplatesWorkspace): TemplateValidationIssue[] {
  const seen = new Set<string>();
  const out: TemplateValidationIssue[] = [];
  for (const item of [...ws.v2Issues, ...ws.issues]) {
    const key = `${item.severity}:${item.code}:${item.message}`;
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(item);
  }
  return out;
}

/** 右侧：模板信息 + Meeple 面板 + 校验问题（可点击定位 Step/Logical Step）。 */
export function TemplateV2Inspector({ ws }: { ws: WorkflowTemplatesWorkspace }) {
  const definition = asDefinition(ws);
  const usage = meepleUsage(definition);
  const issues = mergedIssues(ws);
  const forbidden = forbiddenV2Fields(definition);

  const focusIssue = (item: TemplateValidationIssue) => {
    const scope = issueScope(item);
    if (scope.stepId) ws.setV2SelectedStepId(scope.stepId);
    ws.setV2SelectedLogicalStepId(scope.logicalStepId || null);
  };

  const add = (label: string, key: string) => {
    const next = addMeeple(definition, label, key);
    applyStructural(ws, next);
  };

  return (
    <div className="wft-inspector-body">
      <section className="wft-panel wft-template-panel">
        <h3>模板信息</h3>
        <p className="muted wft-panel-note">
          Template v2 · Meeple / Logical Step（无 Role、无 cycle）
        </p>
        <div className="field">
          <span>使用方式</span>
          <select value={ws.meta.use_mode}
            onChange={(e) => ws.changeMeta({ use_mode: e.target.value as typeof ws.meta.use_mode })}>
            <option value="both">Cindy 种子 + 人工套用</option>
            <option value="seed">仅 Cindy 规划种子</option>
            <option value="manual">仅人工套用</option>
          </select>
        </div>
        <div className="field">
          <span>描述</span>
          <textarea rows={2} value={ws.meta.description}
            onChange={(e) => ws.changeMeta({ description: e.target.value })}
            placeholder="这个模板适用于什么任务…" />
        </div>
        <div className="muted wft-panel-note">
          {ws.template?.published_version ? `已发布 v${ws.template.published_version}` : "尚未发布"}
          {ws.template?.draft ? ` · 草稿 rev ${ws.template.draft.revision}` : ""}
        </div>
      </section>

      <section className="wft-panel wft-meeple-panel">
        <h3>Meeple · {definition.meeple_slots.length}</h3>
        <div className="wft-slots">
          {definition.meeple_slots.map((slot) => {
            const refs = usage[slot.meeple_key] || [];
            return (
              <div className="wft-slot" key={slot.meeple_key}>
                <div className="wft-slot-head">
                  <strong>{slot.label}</strong>
                  <code>{slot.meeple_key}</code>
                  <span className={refs.length ? "wft-slot-used" : "muted"}>
                    {refs.length ? `被 ${refs.join("、")} 使用` : "未使用"}
                  </span>
                  <button className="icon-btn wft-slot-delete" title="删除 Meeple"
                    disabled={!ws.editable}
                    onClick={() => applyStructural(ws, removeMeeple(definition, slot.meeple_key))}>
                    <Icon name="x" size={11} />
                  </button>
                </div>
                <div className="wft-slot-fields">
                  <label className="wft-slot-field">
                    <span>Meeple 名称</span>
                    <input value={slot.label} aria-label="Meeple 名称" placeholder="Meeple 名称"
                      disabled={!ws.editable}
                      onChange={(e) => {
                        const next = JSON.parse(JSON.stringify(definition)) as WorkflowTemplateDefinitionV2;
                        const target = next.meeple_slots.find((item) => item.meeple_key === slot.meeple_key);
                        if (target) target.label = e.target.value;
                        applyEdit(ws, next);
                      }} />
                  </label>
                </div>
              </div>
            );
          })}
        </div>
        <MeepleAddForm disabled={!ws.editable} defaultKey={nextMeepleKey(definition)} onAdd={add} />
        <p className="muted wft-panel-note">
          Meeple 是角色槽位；具体 Role 在 workflow 层映射，模板本身不绑定 Role/cycle。
        </p>
      </section>

      <section className="wft-panel">
        <h3>校验 · {issues.filter((item) => item.severity === "error").length} 错误</h3>
        {forbidden.length > 0 && (
          <p className="error">模板包含禁用字段：{forbidden.join("、")}</p>
        )}
        {issues.length === 0 && <p className="muted">暂无问题。</p>}
        <ul className="wft-issues">
          {issues.map((item, index) => {
            const scope = issueScope(item);
            return (
              <li key={`${item.code}-${index}`} className={`wft-issue ${item.severity}`}
                onClick={() => focusIssue(item)}>
                <span>{item.severity === "error" ? "错误" : "提示"}</span>
                <span className="wft-issue-scope">{scope.label}</span>
                {item.message}
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}

function MeepleAddForm({ disabled, defaultKey, onAdd }: {
  disabled: boolean;
  defaultKey: string;
  onAdd: (label: string, key: string) => void;
}) {
  const [label, setLabel] = useState("");
  const [key, setKey] = useState(defaultKey);
  useEffect(() => setKey(defaultKey), [defaultKey]);
  return (
    <div className="wft-add-meeple">
      <label className="wft-slot-field">
        <span>显示名称</span>
        <input value={label} placeholder="如 实现者" disabled={disabled}
          onChange={(e) => setLabel(e.target.value)} />
      </label>
      <label className="wft-slot-field">
        <span>Meeple key</span>
        <input value={key} placeholder="meeple_key" maxLength={40} disabled={disabled}
          onChange={(e) => setKey(e.target.value)} />
      </label>
      <button className="small" disabled={disabled || !label.trim()}
        onClick={() => {
          onAdd(label, key.trim() || defaultKey);
          setLabel("");
        }}>添加</button>
    </div>
  );
}
