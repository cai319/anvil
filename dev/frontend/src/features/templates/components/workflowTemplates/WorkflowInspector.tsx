import { useState } from "react";
import type { Edge } from "@xyflow/react";
import {
  type TemplateLoopPhase,
  type TemplateStep,
  type TemplateStepLogical,
  type TemplateStepLoop,
  type WorkflowTemplateDefinition,
} from "../../../../app/api";
import { Icon } from "../../../../shared/ui/Icon";
import { confirmDialog } from "../../../../shared/ui/dialogs";
import { ancestorsOf, cloneDefinition, meepleKey, ROLE_NAME_RE, usedSlots } from "../../model/editorModel";
import { meepleDisplayKey, meepleDisplayLabel } from "../../model/meepleDisplay";
import { PHASES, PHASE_LABEL, phaseSpec } from "../../model/workflowView";
import type { WorkflowTemplatesWorkspace } from "../../hooks/useWorkflowTemplatesWorkspace";
import {
  DRAFT_MAPPING_NOTE,
  INVALID_MEEPLE_IDENTIFIER,
  LOOP_MEEPLE_LABEL,
  MEEPLE_SCOPE_NOTE,
  STEP_MEEPLE_LABEL,
  duplicateMeepleKeyMessage,
} from "../../model/templateWording";

function EdgeDetails({ definition, edge }: {
  definition: WorkflowTemplateDefinition;
  edge: Edge;
}) {
  const data = edge.data as { kind?: string; source?: string; target?: string } | undefined;
  const source = definition.steps.find((step) => step.id === data?.source);
  const target = definition.steps.find((step) => step.id === data?.target);
  const isReject = data?.kind === "reject";
  return (
    <div className="wft-edge-details">
      <span className={`wft-edge-kind ${isReject ? "reject" : ""}`}>
        {isReject ? "决策打回" : "依赖"}
      </span>
      <div>{data?.source} · {source?.title || "未知节点"}</div>
      <div className="muted">→ {data?.target} · {target?.title || "未知节点"}</div>
    </div>
  );
}

/** 检查器：模板信息、草案映射、Meeple、选中连线/步骤、Loop 与校验问题。 */
export function WorkflowInspector({ ws }: { ws: WorkflowTemplatesWorkspace }) {
  const {
    definition, selectedStep, selectedEdge, selectedLoop, meta, template,
    roles, draftSource, draftMapping,
  } = ws;
  const [meepleLabelInput, setMeepleLabelInput] = useState("");
  const [meepleRoleInput, setMeepleRoleInput] = useState("");
  const [meepleError, setMeepleError] = useState<string | null>(null);
  const slots = definition.slots || [];
  const used = usedSlots(definition);
  const edgeData = selectedEdge?.data as { kind?: string; source?: string; target?: string } | undefined;
  const isRejectEdge = edgeData?.kind === "reject";
  const edgeSource = edgeData?.source || selectedEdge?.source || "";
  const edgeTarget = edgeData?.target || selectedEdge?.target || "";

  const updateStep = (patch: Partial<TemplateStep>) => {
    if (!selectedStep) return;
    const next = cloneDefinition(definition);
    const step = next.steps.find((item) => item.id === selectedStep.id);
    if (step) Object.assign(step, patch);
    ws.changeDefinition(next);
  };
  /** 切换步骤类型：改为普通步骤会删除打回边，先走应用内确认。 */
  const changeStepKind = async (kind: TemplateStep["kind"]) => {
    if (!selectedStep) return;
    if (kind !== "decision" && (selectedStep.on_reject || []).length) {
      const ok = await confirmDialog({
        title: "改为普通步骤？",
        message: "改为普通步骤会删除该决策节点现有的打回边，确定？",
        confirmLabel: "改为普通步骤",
        danger: true,
      });
      if (!ok) return;
    }
    updateStep(kind === "decision"
      ? { kind, max_rework: selectedStep.max_rework ?? -1 }
      : { kind, on_reject: [] });
  };
  const updateLoopPhase = (phase: string, patch: Partial<TemplateLoopPhase>) => {
    if (!selectedLoop) return;
    const next = cloneDefinition(definition);
    if (!next.loop) return;
    const spec = phaseSpec(next.loop, phase);
    if (!spec) return;
    Object.assign(spec, patch);
    ws.changeDefinition(next);
  };
  const updateStepLoop = (patch: Partial<Pick<TemplateStepLoop, "entry" | "acceptance">>) => {
    if (!selectedStep?.loop) return;
    const next = cloneDefinition(definition);
    const step = next.steps.find((item) => item.id === selectedStep.id);
    if (!step?.loop) return;
    step.loop = { ...step.loop, ...patch };
    ws.changeDefinition(next);
  };
  const updateStepLogical = (logicalId: string, patch: Partial<TemplateStepLogical>) => {
    if (!selectedStep?.loop) return;
    const next = cloneDefinition(definition);
    const step = next.steps.find((item) => item.id === selectedStep.id);
    const logical = step?.loop?.body.find((item) => item.id === logicalId);
    if (!logical) return;
    Object.assign(logical, patch);
    ws.changeDefinition(next);
  };
  const addStepLogical = () => {
    if (!selectedStep) return;
    const next = cloneDefinition(definition);
    const step = next.steps.find((item) => item.id === selectedStep.id);
    if (!step) return;
    const body = step.loop?.body || [];
    let n = body.length + 1;
    while (body.some((item) => item.id === `${step.id}-l${n}`)) n += 1;
    const logical: TemplateStepLogical = {
      id: `${step.id}-l${n}`,
      title: "新增 Logical Step",
      meeple_slot: step.meeple_slot || slots[0]?.key || "",
      kind: "task",
    };
    step.loop = { ...(step.loop || {}), body: [...body, logical] };
    ws.changeDefinition(next);
  };
  const removeStepLogical = (logicalId: string) => {
    if (!selectedStep?.loop) return;
    const next = cloneDefinition(definition);
    const step = next.steps.find((item) => item.id === selectedStep.id);
    if (!step?.loop) return;
    step.loop.body = step.loop.body.filter((item) => item.id !== logicalId);
    ws.changeDefinition(next);
  };

  const issues = selectedStep ? ws.issues.filter(i => i.node_id === selectedStep.id) : ws.issues;
  return (
    <>
    <fieldset className="wft-inspector-body" disabled={!ws.editable}>
      {!selectedStep && !selectedEdge && <>
      <section className="wft-panel wft-template-panel">
        <h3>模板信息</h3>
        <div className="field">
          <span>使用方式</span>
          <select value={meta.use_mode} onChange={(e) => ws.changeMeta({ use_mode: e.target.value as typeof meta.use_mode })}>
            <option value="both">Cindy 种子 + 人工套用</option>
            <option value="seed">仅 Cindy 规划种子</option>
            <option value="manual">仅人工套用</option>
          </select>
        </div>
        <div className="field">
          <span>描述</span>
          <textarea rows={2} value={meta.description} onChange={(e) => ws.changeMeta({ description: e.target.value })}
            placeholder="这个模板适用于什么任务…" />
        </div>
        <div className="muted wft-panel-note">
          {template?.published_version ? `已发布 v${template.published_version}` : "尚未发布"}
          {template?.draft ? ` · 草稿 rev ${template.draft.revision}` : ""}
        </div>
      </section>

      {draftSource && (
        <section className="wft-panel">
          <h3>草案角色映射</h3>
          <p className="muted wft-panel-note">{DRAFT_MAPPING_NOTE}</p>
          {used.map((key) => {
            const slot = slots.find((item) => item.key === key);
            return (
              <div className="field" key={key}>
                <span>
                  {slot ? meepleDisplayLabel(slot) : meepleDisplayKey(key)}
                  {" · "}{meepleDisplayKey(key)}
                </span>
                <select value={draftMapping[key] || ""}
                  onChange={(e) => ws.setDraftMapping({ ...draftMapping, [key]: e.target.value })}>
                  <option value="">选择角色…</option>
                  {roles.filter((role) => role.enabled).map((role) => (
                    <option key={role.slug} value={role.slug}>{role.display_name} · {role.slug}</option>
                  ))}
                </select>
              </div>
            );
          })}
        </section>
      )}

      <section className="wft-panel wft-meeple-panel">
        <h3>Meeple · {slots.length}</h3>
        <div className="wft-slots">
          {slots.map((slot) => (
            <div className="wft-slot" key={slot.key}>
              <div className="wft-slot-head">
                <strong>{meepleDisplayLabel(slot)}</strong>
                <code title="内部 key，自动生成，不需要配置">{meepleDisplayKey(slot.key)}</code>
                <span className={used.includes(slot.key) ? "wft-slot-used" : "muted"}>
                  {used.includes(slot.key) ? "使用中" : "未使用"}
                </span>
                <button className="icon-btn wft-slot-delete" title="删除 Meeple"
                  onClick={() => ws.deleteSlot(slot.key)}><Icon name="x" size={11} /></button>
              </div>
              <div className="wft-slot-fields">
                <label className="wft-slot-field">
                  <span>Meeple 名称</span>
                  <input value={meepleDisplayLabel(slot)} aria-label="Meeple 名称"
                    placeholder="Meeple 名称"
                    onChange={(e) => {
                      const next = cloneDefinition(definition);
                      const target = next.slots.find((item) => item.key === slot.key);
                      if (target) target.label = e.target.value;
                      ws.changeDefinition(next);
                    }} />
                </label>
                {!draftSource && (
                  <label className="wft-slot-field">
                    <span>默认角色（套用模板时建议）</span>
                    <select value={slot.defaultRole || ""}
                      title="套用模板时作为 Cindy 的绑定建议；最终绑定由工作流层 meeple_role_binding 决定"
                      onChange={(e) => {
                        const next = cloneDefinition(definition);
                        const target = next.slots.find((item) => item.key === slot.key);
                        if (target) target.defaultRole = e.target.value || null;
                        ws.changeDefinition(next);
                      }}>
                      <option value="">不绑定（由 Cindy 匹配）</option>
                      {slot.defaultRole && !roles.some(
                        (role) => role.enabled && role.slug === slot.defaultRole,
                      ) && (
                        <option value={slot.defaultRole}>{slot.defaultRole}（不可用）</option>
                      )}
                      {roles.filter((role) => role.enabled).map((role) => (
                        <option key={role.slug} value={role.slug}>
                          {role.display_name} · {role.slug}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </div>
              {draftSource && (
                <p className="muted wft-panel-note">
                  实际角色由上方「草案角色映射」决定；默认角色只在套用模板时生效。
                </p>
              )}
            </div>
          ))}
        </div>
        <p className="muted wft-panel-note">{MEEPLE_SCOPE_NOTE}</p>
        <div className="wft-add-meeple">
          <label className="wft-slot-field">
            <span>显示名称</span>
            <input value={meepleLabelInput} placeholder="如 测试工程师"
              aria-label="Meeple 显示名称"
              onChange={(e) => setMeepleLabelInput(e.target.value)} />
          </label>
          <label className="wft-slot-field">
            <span>角色 slug</span>
            <input value={meepleRoleInput} placeholder="如 tester"
              aria-label="角色 slug" maxLength={32}
              onChange={(e) => setMeepleRoleInput(e.target.value)} />
          </label>
          <button className="small" onClick={() => {
            const label = meepleLabelInput.trim();
            const role = meepleRoleInput.trim().toLowerCase();
            if (!label) {
              setMeepleError("请填写 Meeple 中文名");
              return;
            }
            if (!ROLE_NAME_RE.test(role)) {
              setMeepleError(INVALID_MEEPLE_IDENTIFIER);
              return;
            }
            if (slots.some((slot) => slot.key === meepleKey(role))) {
              setMeepleError(duplicateMeepleKeyMessage(role));
              return;
            }
            ws.addSlot(label, role);
            setMeepleLabelInput("");
            setMeepleRoleInput("");
            setMeepleError(null);
          }}>添加</button>
        </div>
        {meepleError && <p className="error">{meepleError}</p>}
      </section>

      </>}
      {selectedEdge && (
        <section className="wft-panel">
          <h3>{isRejectEdge ? "打回边" : "依赖边"}</h3>
          <EdgeDetails definition={definition} edge={selectedEdge} />
          <div className="field">
            <span>{isRejectEdge ? "决策节点（来源）" : "来源节点（上游）"}</span>
            <select value={edgeSource}
              onChange={(e) => ws.changeEdgeEndpoints(selectedEdge, { source: e.target.value })}>
              {definition.steps.filter((step) => step.id !== edgeTarget).map((step) => (
                <option key={step.id} value={step.id}>{step.id} · {step.title}</option>
              ))}
            </select>
          </div>
          <div className="field">
            <span>{isRejectEdge ? "被打回节点（目标）" : "目标节点（下游）"}</span>
            <select value={edgeTarget}
              onChange={(e) => ws.changeEdgeEndpoints(selectedEdge, { target: e.target.value })}>
              {definition.steps.filter((step) => step.id !== edgeSource).map((step) => (
                <option key={step.id} value={step.id}>{step.id} · {step.title}</option>
              ))}
            </select>
          </div>
          <p className="muted wft-panel-note">
            {isRejectEdge
              ? "这是决策打回边；删除后决策节点不再自动重置该目标。"
              : "这是依赖边；删除后目标节点不再等待来源节点。也可以拖动连线端点改接。"}
          </p>
          <div className="wft-edge-actions">
            <button className="small danger" onClick={() => ws.deleteEdge(selectedEdge)}>
              删除这条边
            </button>
            <span className="muted">或按 Delete / Backspace</span>
          </div>
        </section>
      )}

      {selectedStep && (
        <section className="wft-panel">
          <div className="wft-panel-title">
            <h3>步骤 {selectedStep.id}</h3>
            <button className="small danger" onClick={ws.deleteSelected}>删除</button>
          </div>
          <div className="field"><span>标题</span>
            <input value={selectedStep.title} onChange={(e) => updateStep({ title: e.target.value })} />
          </div>
          <div className="wft-field-row">
            <div className="field"><span>类型</span>
              {selectedStep.loop ? (
                <span className="muted">循环步骤（Loop Step，含 loop body）</span>
              ) : (
                <select value={selectedStep.kind || "task"} onChange={(e) => {
                  void changeStepKind(e.target.value as TemplateStep["kind"]);
                }}>
                  <option value="task">普通步骤</option>
                  <option value="decision">决策（可配置打回边）</option>
                  <option value="plan_slices">切片计划（Split Plan 生产者）</option>
                </select>
              )}
            </div>
            <div className="field"><span>{STEP_MEEPLE_LABEL}</span>
              <select value={selectedStep.meeple_slot} onChange={(e) => updateStep({ meeple_slot: e.target.value })}>
                {slots.map((slot) => <option key={slot.key} value={slot.key}>{meepleDisplayLabel(slot)} · {meepleDisplayKey(slot.key)}</option>)}
              </select>
            </div>
          </div>
          {(selectedStep.kind || "task") !== "decision" && (
            <p className="muted wft-panel-note">
              非决策步骤没有打回边；需要返工语义时，把类型改为「决策」并配置打回目标。
            </p>
          )}
          <label className="wft-check"><input type="checkbox" checked={Boolean(selectedStep.gate)}
            onChange={(e) => updateStep({ gate: e.target.checked })} /> 人工审核门</label>
          <label className="wft-check"><input type="checkbox"
            checked={Boolean(selectedStep.subagent_hint)}
            onChange={(e) => updateStep({ subagent_hint: e.target.checked })} />
            {" "}允许运行时只读子代理（hint；运行时不支持时服务端自动降级）</label>
          {selectedStep.gate && (
            <div className="field"><span>审核人 Meeple</span>
              <select value={selectedStep.reviewer_meeple || ""} onChange={(e) => updateStep({ reviewer_meeple: e.target.value || null })}>
                <option value="">未指定</option>
                {slots.map((slot) => <option key={slot.key} value={slot.key}>{meepleDisplayLabel(slot)} · {meepleDisplayKey(slot.key)}</option>)}
              </select>
            </div>
          )}
          <div className="field"><span>指令</span>
            <textarea rows={4} value={selectedStep.instructions || ""}
              onChange={(e) => updateStep({ instructions: e.target.value })} />
          </div>
          {selectedStep.loop ? (
            <>
              <div className="field"><span>本循环整轮迭代的准入（cycle 级，每行一条）</span>
                <textarea rows={2} value={(selectedStep.loop.entry || []).join("\n")}
                  onChange={(e) => updateStepLoop({
                    entry: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean),
                  })} />
              </div>
              <div className="field"><span>本循环整轮迭代的准出（cycle 级，每行一条）</span>
                <textarea rows={3} value={(selectedStep.loop.acceptance || []).join("\n")}
                  onChange={(e) => updateStepLoop({
                    acceptance: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean),
                  })} />
              </div>
              <p className="muted wft-panel-note">
                cycle 级准则会注入本 loop 的每一个 cycle；各 Logical Step 的
                entry/acceptance 只作用于该阶段/slice，两者不同层。
                {(selectedStep.loop.entry || []).length === 0
                  && (selectedStep.loop.acceptance || []).length === 0 && (
                    <> 本次草案未规划 loop 级准则，可在此补充。</>
                  )}
              </p>
            </>
          ) : (
            <>
              <div className="field"><span>入口准则（每行一条，开始前必须满足）</span>
                <textarea rows={2} value={(selectedStep.entry || []).join("\n")}
                  onChange={(e) => updateStep({ entry: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean) })} />
              </div>
              <div className="field"><span>验收（出口准则，每行一条）</span>
                <textarea rows={3} value={(selectedStep.acceptance || []).join("\n")}
                  onChange={(e) => updateStep({ acceptance: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean) })} />
              </div>
            </>
          )}
          <div className="field"><span>上游依赖</span>
            <div className="wft-chips">
              {(selectedStep.depends_on || []).length === 0 && <span className="muted">无</span>}
              {(selectedStep.depends_on || []).map((dep) => (
                <span className="wft-chip" key={dep}>
                  {dep}
                  <button className="wft-chip-x" title={`移除依赖 ${dep}`}
                    onClick={() => ws.removeDependency(dep, selectedStep.id)}>
                    <Icon name="x" size={10} />
                  </button>
                </span>
              ))}
            </div>
            <select value="" onChange={(e) => {
              if (e.target.value) ws.connectNodes(e.target.value, selectedStep.id);
            }}>
              <option value="">+ 添加上游依赖…</option>
              {definition.steps
                .filter((step) => step.id !== selectedStep.id
                  && !(selectedStep.depends_on || []).includes(step.id))
                .map((step) => <option key={step.id} value={step.id}>{step.id} · {step.title}</option>)}
            </select>
            <span className="muted wft-panel-note">
              也可以从画布节点右侧锚点拖到另一个节点左侧锚点；成环会被拒绝。
            </span>
          </div>
          {selectedStep.kind === "decision" && (() => {
            const ancestors = ancestorsOf(definition, selectedStep.id);
            const candidates = definition.steps
              .filter((step) => step.id !== selectedStep.id)
              .map((step) => {
                const checked = (selectedStep.on_reject || []).includes(step.id);
                const reason = step.gate ? "审核门不可打回"
                  : !ancestors.has(step.id) ? "不是上游节点" : "";
                return { step, checked, reason, disabled: Boolean(reason) && !checked };
              })
              .sort((a, b) => Number(Boolean(a.reason)) - Number(Boolean(b.reason))
                || Number(b.checked) - Number(a.checked));
            return (
              <>
                <div className="field"><span>打回目标（仅上游节点）</span>
                  <div className="wft-check-list">
                    {candidates.map(({ step, checked, reason, disabled }) => (
                      <label key={step.id} className={`wft-check ${disabled ? "is-disabled" : ""}`}
                        title={reason || "打回时重做该节点"}>
                        <input type="checkbox" checked={checked} disabled={disabled}
                          onChange={(e) => {
                            const current = new Set(selectedStep.on_reject || []);
                            if (e.target.checked) current.add(step.id); else current.delete(step.id);
                            updateStep({ on_reject: [...current] });
                          }} />
                        <span>{step.id} · {step.title}</span>
                        {reason && <span className="wft-check-reason">{reason}</span>}
                      </label>
                    ))}
                  </div>
                  <span className="muted wft-panel-note">
                    只有决策节点有打回边。打回目标必须是当前节点的直接/间接上游；运行时还会把目标到本决策之间需要一起重做的中间步骤重置。
                  </span>
                  {!candidates.some((item) => !item.reason) && (
                    <p className="wft-inline-warning">
                      当前节点没有可打回的上游节点；请先从画布把上游节点连到它。
                    </p>
                  )}
                  {(selectedStep.on_reject || []).length === 0 && (
                    <p className="wft-inline-warning">
                      决策节点至少需要一个打回目标，否则无法通过校验。
                    </p>
                  )}
                </div>
                <div className="field"><span>最大重做次数</span>
                  <input type="number" min={-1} value={selectedStep.max_rework ?? -1}
                    onChange={(e) => updateStep({ max_rework: Number(e.target.value) })} />
                </div>
                <p className="muted wft-panel-note">-1 表示不限次数：决策打回后自动返工，不升级人工。</p>
              </>
            );
          })()}
          {selectedStep.kind === "plan_slices" && !selectedLoop && !selectedStep.loop && (
            <p className="wft-inline-warning">循环计划还没有 loop 模板；请用顶部「+ 循环」添加。</p>
          )}
        </section>
      )}

      {selectedStep?.loop && (
        <section className="wft-panel">
          <h3>循环 Logical Step · {selectedStep.loop.body.length}</h3>
          <p className="muted wft-panel-note">
            cycles 是运行期 Split Plan 的产物，模板只规划循环体步骤。
          </p>
          {selectedStep.loop.body.length === 0 && (
            <p className="muted">还没有 Logical Step。</p>
          )}
          {selectedStep.loop.body.map((logical) => (
            <details className="wft-loop-phase" key={logical.id} open>
              <summary>{logical.title || logical.id}
                <span className="muted"> · {logical.id}</span></summary>
              <div className="field"><span>标题</span>
                <input value={logical.title || ""}
                  onChange={(e) => updateStepLogical(logical.id, { title: e.target.value })} />
              </div>
              <div className="field"><span>Meeple</span>
                <select value={logical.meeple_slot}
                  onChange={(e) => updateStepLogical(logical.id, { meeple_slot: e.target.value })}>
                  {slots.map((slot) => (
                    <option key={slot.key} value={slot.key}>{meepleDisplayLabel(slot)} · {meepleDisplayKey(slot.key)}</option>
                  ))}
                </select>
              </div>
              <div className="field"><span>阶段入口准则（每行一条）</span>
                <textarea rows={3} value={(logical.entry || []).join("\n")}
                  onChange={(e) => updateStepLogical(logical.id, {
                    entry: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean),
                  })} />
              </div>
              <div className="field"><span>阶段验收（出口准则，每行一条）</span>
                <textarea rows={4} value={(logical.acceptance || []).join("\n")}
                  onChange={(e) => updateStepLogical(logical.id, {
                    acceptance: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean),
                  })} />
              </div>
              <div className="wft-edge-actions">
                <button className="small danger"
                  onClick={() => removeStepLogical(logical.id)}>删除 Logical Step</button>
              </div>
            </details>
          ))}
          <button className="small" onClick={addStepLogical}>+ Logical Step</button>
        </section>
      )}

      {selectedLoop && selectedStep?.kind === "plan_slices" && (
        <section className="wft-panel">
          <h3>Loop 模板</h3>
          {PHASES.map((phase) => {
            const spec = phaseSpec(selectedLoop, phase);
            if (!spec) return null;
            return (
              <details className="wft-loop-phase" key={phase} open={phase === "execute"}>
                <summary>{PHASE_LABEL[phase]} <span className="muted">{spec.title || ""}</span></summary>
                <div className="field"><span>标题</span>
                  <input value={spec.title || ""} onChange={(e) => updateLoopPhase(phase, { title: e.target.value })} />
                </div>
                <div className="field"><span>{LOOP_MEEPLE_LABEL}</span>
                  <select value={spec.meeple_slot} onChange={(e) => updateLoopPhase(phase, { meeple_slot: e.target.value })}>
                    {slots.map((slot) => <option key={slot.key} value={slot.key}>{meepleDisplayLabel(slot)} · {meepleDisplayKey(slot.key)}</option>)}
                  </select>
                </div>
                <div className="field"><span>指令</span>
                  <textarea rows={3} value={spec.instructions || ""}
                    onChange={(e) => updateLoopPhase(phase, { instructions: e.target.value })} />
                </div>
                <div className="field"><span>入口准则（每行一条，合并进每个切片）</span>
                  <textarea rows={2} value={(spec.entry || []).join("\n")}
                    onChange={(e) => updateLoopPhase(phase, { entry: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean) })} />
                </div>
                <div className="field"><span>验收（出口准则，每行一条，合并进每个切片）</span>
                  <textarea rows={3} value={(spec.acceptance || []).join("\n")}
                    onChange={(e) => updateLoopPhase(phase, { acceptance: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean) })} />
                </div>
                <label className="wft-check"><input type="checkbox"
                  checked={Boolean(spec.subagent_hint)}
                  onChange={(e) => updateLoopPhase(phase, { subagent_hint: e.target.checked })} />
                  {" "}允许运行时只读子代理（运行时不支持时服务端自动降级）</label>
                {phase === "decide" && (
                  <>
                    <div className="field"><span>最大重做次数</span>
                      <input type="number" min={-1} value={spec.max_rework ?? -1}
                        onChange={(e) => updateLoopPhase(phase, { max_rework: Number(e.target.value) })} />
                    </div>
                    <p className="muted wft-panel-note">-1 表示不限次数：决策打回后自动返工，不升级人工。</p>
                  </>
                )}
              </details>
            );
          })}
        </section>
      )}

    </fieldset>
    {!selectedEdge && issues.length > 0 && (
      <section className="wft-panel">
        <h3>校验 · {issues.filter((i) => i.severity === "error").length} 错误</h3>
        <ul className="wft-issues">
          {issues.map((issue, index) => (
            <li key={`${issue.code}-${index}`} className={`wft-issue ${issue.severity}`}
            >
              <span>{issue.severity === "error" ? "错误" : "提示"}</span>
              {issue.node_id && !selectedStep && definition.steps.some(step => step.id === issue.node_id)
                ? <button className="small" onClick={() => ws.setSelectedNodeId(issue.node_id!)}>{issue.message}</button>
                : issue.message}
            </li>
          ))}
        </ul>
      </section>
    )}
    </>
  );
}
