import type { WorkflowTemplateDefinition, WorkflowTemplateDefinitionV2 } from "../api/client";
import { isV2Definition } from "./v2EditorModel";

export type TemplateDiffLine = {
  kind: "added" | "removed" | "changed";
  text: string;
  nodeId?: string;
};

const short = (value: unknown, max = 42): string => {
  if (value == null) return "—";
  const text = typeof value === "string" ? value : JSON.stringify(value);
  const chars = Array.from(text);
  return chars.length > max ? `${chars.slice(0, max).join("")}…` : text;
};

function compareField(lines: TemplateDiffLine[], nodeId: string, field: string,
                      before: unknown, after: unknown, label = field) {
  if (JSON.stringify(before) === JSON.stringify(after)) return;
  lines.push({
    kind: "changed",
    nodeId,
    text: `${nodeId} · ${label}: ${short(before)} → ${short(after)}`,
  });
}

/** 粗略的语义 diff：以步骤/Meeple/loop 为主要单位，供人工审阅 AI 原稿与修订。 */
export function diffTemplate(before: WorkflowTemplateDefinition | null | undefined,
                             after: WorkflowTemplateDefinition | null | undefined): TemplateDiffLine[] {
  if (isV2Definition(before) || isV2Definition(after)) {
    return diffTemplateV2(isV2Definition(before) ? before : null,
      isV2Definition(after) ? after : null);
  }
  const lines: TemplateDiffLine[] = [];
  if (!before || !after) {
    return before ? [{ kind: "removed", text: "整个模板被移除" }]
      : after ? [{ kind: "added", text: "整个模板被新增" }] : [];
  }
  const beforeSlots = new Map((before.role_slots || []).map((slot) => [slot.key, slot]));
  const afterSlots = new Map((after.role_slots || []).map((slot) => [slot.key, slot]));
  for (const [key, slot] of afterSlots) {
    const old = beforeSlots.get(key);
    if (!old) lines.push({ kind: "added", text: `Meeple + ${slot.label} (${key})` });
    else compareField(lines, key, "label", old.label, slot.label, `Meeple ${key} 名称`);
  }
  for (const [key, slot] of beforeSlots) {
    if (!afterSlots.has(key)) lines.push({ kind: "removed", text: `Meeple − ${slot.label} (${key})` });
  }
  const beforeSteps = new Map((before.steps || []).map((step) => [step.id, step]));
  const afterSteps = new Map((after.steps || []).map((step) => [step.id, step]));
  for (const [id, step] of afterSteps) {
    const old = beforeSteps.get(id);
    if (!old) {
      lines.push({ kind: "added", nodeId: id, text: `节点 + ${id} ${step.title}` });
      continue;
    }
    for (const field of ["title", "role_slot", "kind", "gate", "reviewer_slot",
      "instructions", "acceptance", "contract", "depends_on", "on_reject", "max_rework"] as const) {
      compareField(lines, id, field, old[field], step[field]);
    }
  }
  for (const [id, step] of beforeSteps) {
    if (!afterSteps.has(id)) lines.push({ kind: "removed", nodeId: id, text: `节点 − ${id} ${step.title}` });
  }
  const beforeLoop = before.loop || null;
  const afterLoop = after.loop || null;
  if (Boolean(beforeLoop) !== Boolean(afterLoop)) {
    lines.push({
      kind: afterLoop ? "added" : "removed",
      text: afterLoop ? "新增 loop 模板" : "移除 loop 模板",
    });
  } else if (beforeLoop && afterLoop) {
    if (beforeLoop.from !== afterLoop.from) {
      lines.push({ kind: "changed", nodeId: afterLoop.from, text: `loop.from: ${beforeLoop.from} → ${afterLoop.from}` });
    }
    for (const phase of ["scope", "execute", "verify", "fix", "verify2", "decide"] as const) {
      const old = beforeLoop[phase];
      const current = afterLoop[phase];
      if (!old && current) lines.push({ kind: "added", text: `loop.${phase} + ${current.title || current.role_slot}` });
      else if (old && !current) lines.push({ kind: "removed", text: `loop.${phase} − ${old.title || old.role_slot}` });
      else if (old && current) {
        compareField(lines, afterLoop.from, phase, old.role_slot, current.role_slot, `loop.${phase}.role_slot`);
        compareField(lines, afterLoop.from, phase, old.title, current.title, `loop.${phase}.title`);
        compareField(lines, afterLoop.from, phase, old.instructions, current.instructions, `loop.${phase}.instructions`);
        compareField(lines, afterLoop.from, phase, old.max_rework, current.max_rework, `loop.${phase}.max_rework`);
      }
    }
  }
  compareField(lines, "template", "feedback_rules", before.feedback_rules, after.feedback_rules);
  compareField(lines, "template", "verification", before.verification, after.verification);
  return lines;
}

/** v2 差异：以 Meeple / Step / Logical Step 为单位，不出现 Role 或 cycle。 */
function diffTemplateV2(before: WorkflowTemplateDefinitionV2 | null,
                        after: WorkflowTemplateDefinitionV2 | null): TemplateDiffLine[] {
  const lines: TemplateDiffLine[] = [];
  if (!before || !after) {
    return before ? [{ kind: "removed", text: "整个模板被移除" }]
      : after ? [{ kind: "added", text: "整个模板被新增" }] : [];
  }
  const beforeSlots = new Map(before.meeple_slots.map((slot) => [slot.meeple_key, slot]));
  const afterSlots = new Map(after.meeple_slots.map((slot) => [slot.meeple_key, slot]));
  for (const [key, slot] of afterSlots) {
    const old = beforeSlots.get(key);
    if (!old) lines.push({ kind: "added", text: `Meeple + ${slot.label} (${key})` });
    else compareField(lines, key, "label", old.label, slot.label, `Meeple ${key} 名称`);
  }
  for (const [key, slot] of beforeSlots) {
    if (!afterSlots.has(key)) lines.push({ kind: "removed", text: `Meeple − ${slot.label} (${key})` });
  }
  const beforeSteps = new Map(before.steps.map((step) => [step.step_id, step]));
  const afterSteps = new Map(after.steps.map((step) => [step.step_id, step]));
  for (const [id, step] of afterSteps) {
    const old = beforeSteps.get(id);
    if (!old) {
      lines.push({ kind: "added", nodeId: id, text: `步骤 + ${id} ${step.title || ""}` });
      continue;
    }
    for (const field of ["title", "kind", "meeple_slot", "entry", "acceptance",
      "depends_on", "split_plan_producer_step_id", "gate", "reviewer_meeple",
      "verifier_meeple", "on_reject", "max_rework", "decision_authority",
      "risk_level", "reversible", "decision_question", "decision_options",
      "escalate", "evidence_required"] as const) {
      compareField(lines, id, field, old[field], step[field]);
    }
    const beforeLogical = new Map((old.loop?.body || []).map((item) => [item.logical_step_id, item]));
    const afterLogical = new Map((step.loop?.body || []).map((item) => [item.logical_step_id, item]));
    for (const [lid, logical] of afterLogical) {
      const oldItem = beforeLogical.get(lid);
      if (!oldItem) {
        lines.push({ kind: "added", nodeId: id,
          text: `Logical Step + ${id}.${lid} ${logical.title || ""}` });
        continue;
      }
      for (const field of ["title", "kind", "meeple_slot", "entry", "acceptance",
        "depends_on", "gate", "reviewer_meeple", "verifier_meeple",
        "on_reject", "max_rework", "decision_authority", "risk_level",
        "reversible", "decision_question", "decision_options", "escalate",
        "evidence_required"] as const) {
        compareField(lines, `${id}.${lid}`, field, oldItem[field], logical[field]);
      }
    }
    for (const [lid, logical] of beforeLogical) {
      if (!afterLogical.has(lid)) {
        lines.push({ kind: "removed", nodeId: id,
          text: `Logical Step − ${id}.${lid} ${logical.title || ""}` });
      }
    }
  }
  for (const [id, step] of beforeSteps) {
    if (!afterSteps.has(id)) {
      lines.push({ kind: "removed", nodeId: id, text: `步骤 − ${id} ${step.title || ""}` });
    }
  }
  return lines;
}
