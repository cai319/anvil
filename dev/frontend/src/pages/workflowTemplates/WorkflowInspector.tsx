import { useEffect, useState } from "react";
import type { Edge } from "@xyflow/react";
import {
  type TemplateLoopPhase,
  type TemplateRoleSlot,
  type TemplateStep,
  type WorkflowTemplateDefinition,
} from "../../api/client";
import { Icon } from "../../components/Icon";
import { confirmDialog } from "../../components/dialogs";
import { ancestorsOf, cloneDefinition, meepleKey, renameMeepleKey, roleNameOf, ROLE_NAME_RE, usedSlots } from "../../templates/editorModel";
import { PHASES, PHASE_LABEL, phaseSpec } from "./workflowView";
import type { WorkflowTemplatesWorkspace } from "./useWorkflowTemplatesWorkspace";
import {
  DRAFT_MAPPING_NOTE,
  DUPLICATE_MEEPLE_IDENTIFIER,
  INVALID_MEEPLE_IDENTIFIER,
  LEGACY_TEMPLATE_NOTE,
  LOOP_MEEPLE_LABEL,
  MEEPLE_IDENTIFIER_LABEL,
  MEEPLE_IDENTIFIER_PLACEHOLDER,
  MEEPLE_SCOPE_NOTE,
  STEP_MEEPLE_LABEL,
  duplicateMeepleKeyMessage,
  legacySlotKeyTitle,
} from "./templateWording";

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

function MeepleRoleInput({ definition, slot, onDefinition }: {
  definition: WorkflowTemplateDefinition;
  slot: TemplateRoleSlot;
  onDefinition: (next: WorkflowTemplateDefinition) => void;
}) {
  const current = roleNameOf(slot);
  const [value, setValue] = useState(current);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setValue(current);
    setError(null);
  }, [slot.key, current]);

  const commit = () => {
    const role = value.trim().toLowerCase();
    if (!ROLE_NAME_RE.test(role)) {
      setError(INVALID_MEEPLE_IDENTIFIER);
      return;
    }
    const nextKey = meepleKey(role);
    if (nextKey !== slot.key && definition.role_slots.some((item) => item.key === nextKey)) {
      setError(DUPLICATE_MEEPLE_IDENTIFIER);
      return;
    }
    if (nextKey === slot.key && role === current) {
      setError(null);
      return;
    }
    let next = definition;
    if (nextKey !== slot.key) next = renameMeepleKey(next, slot.key, nextKey);
    const target = next.role_slots.find((item) => item.key === nextKey);
    if (target) target.role = role;
    onDefinition(next);
    setError(null);
  };

  return (
    <label className="wft-slot-field">
      <input value={value} aria-label={MEEPLE_IDENTIFIER_LABEL} maxLength={32}
        placeholder={MEEPLE_IDENTIFIER_PLACEHOLDER}
        onChange={(e) => setValue(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); }} />
      {error && <span className="wft-inline-warning">{error}</span>}
    </label>
  );
}

/** 检查器：模板信息、草案映射、Meeple、选中连线/步骤、Loop 与校验问题。 */
export function WorkflowInspector({ ws }: { ws: WorkflowTemplatesWorkspace }) {
  const {
    definition, selectedStep, selectedEdge, selectedLoop, issues, meta, template,
    roles, draftSource, draftMapping,
  } = ws;
  const [meepleLabelInput, setMeepleLabelInput] = useState("");
  const [meepleRoleInput, setMeepleRoleInput] = useState("");
  const [meepleError, setMeepleError] = useState<string | null>(null);
  const slots = definition.role_slots || [];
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
      ? { kind, max_rework: selectedStep.max_rework ?? 2 }
      : { kind, on_reject: [] });
  };
  const updateLoopPhase = (phase: string, patch: Partial<TemplateLoopPhase>) => {
    if (!selectedLoop) return;
    const next = cloneDefinition(definition);
    if (!next.loop) return;
    const spec = (next.loop as unknown as Record<string, TemplateLoopPhase | string>)[phase] as TemplateLoopPhase | undefined;
    if (!spec) return;
    Object.assign(spec, patch);
    ws.changeDefinition(next);
  };

  return (
    <div className={`wft-inspector-body ${selectedStep || selectedEdge ? "has-context" : ""}`}>
      <section className="wft-panel wft-template-panel">
        <h3>模板信息</h3>
        <p className="muted wft-panel-note">{LEGACY_TEMPLATE_NOTE}</p>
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
                <span>{slot?.label || key} · {key}</span>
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
        <h3>Meeple · {slots.length} <span className="muted">legacy v1</span></h3>
        <div className="wft-slots">
          {slots.map((slot) => (
            <div className="wft-slot" key={slot.key}>
              <div className="wft-slot-head">
                <strong>{slot.label}</strong>
                <code title={legacySlotKeyTitle()}>{slot.key}</code>
                <span className={used.includes(slot.key) ? "wft-slot-used" : "muted"}>
                  {used.includes(slot.key) ? "使用中" : "未使用"}
                </span>
                <button className="icon-btn wft-slot-delete" title="删除 Meeple"
                  onClick={() => ws.deleteSlot(slot.key)}><Icon name="x" size={11} /></button>
              </div>
              <div className="wft-slot-fields">
                <label className="wft-slot-field">
                  <input value={slot.label} aria-label="Meeple 名称" placeholder="Meeple 名称"
                    onChange={(e) => {
                      const next = cloneDefinition(definition);
                      const target = next.role_slots.find((item) => item.key === slot.key);
                      if (target) target.label = e.target.value;
                      ws.changeDefinition(next);
                    }} />
                </label>
                <MeepleRoleInput definition={definition} slot={slot}
                  onDefinition={ws.changeDefinition} />
                <label className="wft-slot-field">
                  <select value={slot.bound_role || ""}
                    title="legacy bound_role：模板默认建议（等同 v2 default_role），有建议时 Cindy 优先使用；最终绑定由工作流层 meeple_role_binding 决定"
                    onChange={(e) => {
                      const next = cloneDefinition(definition);
                      const target = next.role_slots.find((item) => item.key === slot.key);
                      if (target) target.bound_role = e.target.value || null;
                      ws.changeDefinition(next);
                    }}>
                    <option value="">不绑定（由 Cindy 匹配）</option>
                    {slot.bound_role && !roles.some(
                      (role) => role.enabled && role.slug === slot.bound_role,
                    ) && (
                      <option value={slot.bound_role}>{slot.bound_role}（不可用）</option>
                    )}
                    {roles.filter((role) => role.enabled).map((role) => (
                      <option key={role.slug} value={role.slug}>
                        {role.display_name} · {role.slug}
                      </option>
                    ))}
                  </select>

                </label>
              </div>
            </div>
          ))}
        </div>
        <p className="muted wft-panel-note">{MEEPLE_SCOPE_NOTE}</p>
        <div className="wft-add-meeple">
          <input value={meepleLabelInput} placeholder="中文名，如 测试工程师"
            onChange={(e) => setMeepleLabelInput(e.target.value)} />
          <input value={meepleRoleInput} placeholder={MEEPLE_IDENTIFIER_PLACEHOLDER} maxLength={32}
            onChange={(e) => setMeepleRoleInput(e.target.value)} />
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

      {selectedStep ? (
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
              <select value={selectedStep.kind || "task"} onChange={(e) => {
                void changeStepKind(e.target.value as TemplateStep["kind"]);
              }}>
                <option value="task">普通步骤</option>
                <option value="decision">决策（可配置打回边）</option>
                <option value="plan_slices">循环计划</option>
              </select>
            </div>
            <div className="field"><span>{STEP_MEEPLE_LABEL}</span>
              <select value={selectedStep.role_slot} onChange={(e) => updateStep({ role_slot: e.target.value })}>
                {slots.map((slot) => <option key={slot.key} value={slot.key}>{slot.label} · {slot.key}</option>)}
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
              <select value={selectedStep.reviewer_slot || ""} onChange={(e) => updateStep({ reviewer_slot: e.target.value || null })}>
                <option value="">未指定</option>
                {slots.map((slot) => <option key={slot.key} value={slot.key}>{slot.label} · {slot.key}</option>)}
              </select>
            </div>
          )}
          <div className="field"><span>指令</span>
            <textarea rows={4} value={selectedStep.instructions || ""}
              onChange={(e) => updateStep({ instructions: e.target.value })} />
          </div>
          <div className="field"><span>入口准则（每行一条，开始前必须满足）</span>
            <textarea rows={2} value={(selectedStep.entry || []).join("\n")}
              onChange={(e) => updateStep({ entry: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean) })} />
          </div>
          <div className="field"><span>验收（出口准则，每行一条）</span>
            <textarea rows={3} value={(selectedStep.acceptance || []).join("\n")}
              onChange={(e) => updateStep({ acceptance: e.target.value.split("\n").map((x) => x.trim()).filter(Boolean) })} />
          </div>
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
                  <input type="number" min={0} value={selectedStep.max_rework ?? 2}
                    onChange={(e) => updateStep({ max_rework: Number(e.target.value) })} />
                </div>
              </>
            );
          })()}
          {selectedStep.kind === "plan_slices" && !selectedLoop && (
            <p className="wft-inline-warning">循环计划还没有 loop 模板；请用顶部「+ 循环」添加。</p>
          )}
        </section>
      ) : (
        <section className="wft-panel"><p className="muted">选择画布节点编辑属性。</p></section>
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
                  <select value={spec.role_slot} onChange={(e) => updateLoopPhase(phase, { role_slot: e.target.value })}>
                    {slots.map((slot) => <option key={slot.key} value={slot.key}>{slot.label} · {slot.key}</option>)}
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
                  <div className="field"><span>最大重做次数</span>
                    <input type="number" min={0} value={spec.max_rework ?? 2}
                      onChange={(e) => updateLoopPhase(phase, { max_rework: Number(e.target.value) })} />
                  </div>
                )}
              </details>
            );
          })}
        </section>
      )}

      <section className="wft-panel">
        <h3>校验 · {issues.filter((i) => i.severity === "error").length} 错误</h3>
        {issues.length === 0 && <p className="muted">暂无问题。</p>}
        <ul className="wft-issues">
          {issues.map((issue, index) => (
            <li key={`${issue.code}-${index}`} className={`wft-issue ${issue.severity}`}
              onClick={() => issue.node_id && ws.setSelectedNodeId(issue.node_id)}>
              <span>{issue.severity === "error" ? "错误" : "提示"}</span>
              {issue.message}
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
