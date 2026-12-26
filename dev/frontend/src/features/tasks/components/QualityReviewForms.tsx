import { useState } from "react";
import { api, type Finding, type QualityReview, type ReviewMode } from "../../../app/api";

export interface ReviewContext {
  taskId: string;
  roles: string[];
  reviewers: string[];
  name: (slug: string) => string;
  busy: boolean;
  save: (mutation: () => Promise<QualityReview>) => Promise<void>;
}

const modeLabels = {
  delegated: ["管理决策", "负责人在授权范围内直接决定，例如交付排期。"],
  specialist: ["专业核实", "请专业角色根据证据核实事实，例如验证报告是否覆盖本次构建。"],
  independent: ["独立复核", "先由负责人提交判断，再交给另一名合格角色复核。"],
};

export const actionLabels: Record<string, string> = {
  activate: "开始核对", edit: "修改依据", create: "创建事项", propose: "提出事项", authorize: "批准授权", respond: "提交判断",
  endorse: "支持本版结论", return: "退回补充", reopen: "提出异议", assign: "重新指派",
  transfer: "更换提交人", cancel: "撤销事项", withdraw: "撤回问题并结束复核",
};

function roleOptions(context: ReviewContext, choices = [...context.roles, "human"]) {
  return [...new Set(choices)].map(role => {
    const display = context.name(role);
    return <option key={role} value={role}>
      {display}{role !== display && role !== "human" ? " · " + role : ""}
    </option>;
  });
}

export function CreateForm({ context, initialFindingId, findings, onCancel }: {
  context: ReviewContext;
  initialFindingId: string | null;
  findings?: Finding[];
  onCancel: () => void;
}) {
  const { taskId, name, save, busy } = context;
  const [mode, setMode] = useState<ReviewMode>(initialFindingId ? "specialist" : "delegated");
  const [title, setTitle] = useState("");
  const [scope, setScope] = useState("");
  const [owner, setOwner] = useState("");
  const [peers, setPeers] = useState<string[]>([]);
  const [findingId, setFindingId] = useState(initialFindingId || "");
  const [publisher, setPublisher] = useState("");
  const linked = findings?.find(item => item.id === findingId);
  const eligible = (item: Finding) => ["draft", "changes_requested"].includes(item.status);
  const blocked = Boolean(findingId && (!linked || !eligible(linked)));
  const publishers = context.reviewers.filter(r => context.roles.includes(r));
  const eligibleOwner = owner === "human" || context.roles.includes(owner);
  const invalidPublisher = linked && !publishers.includes(publisher || linked.author_role);
  const disabled = busy || blocked || invalidPublisher || !title.trim() || !scope.trim() || !eligibleOwner;
  const choices = [...context.roles, "human"].filter(role =>
    role !== owner && role !== publisher && role !== linked?.author_role);
  const validPeers = peers.filter(role => choices.includes(role));
  return (
    <form className="qr-detail qr-form" onSubmit={event => {
      event.preventDefault();
      if (disabled) return;
      void save(() => api.createQualityReview(taskId, {
        title: title.trim(), scope: scope.trim(), mode, owner_role: owner,
        ...(mode === "independent" ? { peer_roles: validPeers } : {}),
        ...(findingId ? { finding_id: findingId } : {}),
        ...(publisher ? { publisher_role: publisher } : {}),
      }));
    }}>
      <h3>新建事项</h3>
      <fieldset className="qr-modes" disabled={busy}>
        <legend>选择处理方式</legend>
        {(Object.keys(modeLabels) as ReviewMode[]).map(key => (
          <label key={key}>
            <input type="radio" name="mode" value={key} checked={mode === key}
              onChange={() => { setMode(key); if (key === "delegated") { setFindingId(""); setPublisher(""); } }} />
            <b>{modeLabels[key][0]}</b>
            <span>{modeLabels[key][1]}</span>
          </label>
        ))}
      </fieldset>
      <label>事项标题<input required maxLength={180} value={title} disabled={busy}
        onChange={e => setTitle(e.target.value)} placeholder="需要决定或核实什么？" /></label>
      <label>授权范围或依据<textarea required maxLength={2000} rows={3} value={scope} disabled={busy}
        onChange={e => setScope(e.target.value)} placeholder="说明适用规则、材料版本与需要答复的具体问题" /></label>
      <div className="qr-fields">
        <label>{mode === "delegated" ? "决策人" : "分析负责人"}
          <select required value={owner} disabled={busy} onChange={e => setOwner(e.target.value)}>
            <option value="">选择负责人</option>
            {roleOptions(context)}
          </select>
        </label>
        {mode !== "delegated" && (findings || findingId) && (
          <label>关联问题（可选）
            <select disabled={busy} value={findingId}
              onChange={e => { setFindingId(e.target.value); setPublisher(""); }}>
              <option value="">不关联问题</option>
              {blocked && <option value={findingId}>{linked?.title ?? findingId}</option>}
              {findings?.filter(eligible).map(item => (
                <option key={item.id} value={item.id}>{item.title} · {item.id.slice(0, 8)}</option>
              ))}
            </select>
          </label>
        )}
        {linked && !blocked && (
          <label>问题提交人
            <select disabled={busy} value={publisher} onChange={e => setPublisher(e.target.value)}>
              <option value="">沿用创建者 · {name(linked.author_role)}</option>
              {roleOptions(context, publishers)}
            </select>
          </label>
        )}
      </div>
      {invalidPublisher && !blocked && <p role="alert" className="error">
        原提交人不在当前有效评审名单中，请选择其他提交人。
      </p>}
      {blocked && findings && <p role="alert" className="error">请先核对关联问题。仅草稿和已退回的问题可关联，已提交的问题需先退回。</p>}
      {mode === "independent" && (
        <div className="qr-peers">
          <label>复核候选人（按选择顺序匹配）
            <select value="" disabled={busy} onChange={e => setPeers([...validPeers, e.target.value])}>
              <option value="">添加候选人…</option>
              {roleOptions(context, choices.filter(role => !validPeers.includes(role)))}
            </select>
          </label>
          {validPeers.map((role, index) => (
            <button key={role} type="button" disabled={busy} aria-label={"移除 " + name(role)}
              onClick={() => setPeers(validPeers.filter(peer => peer !== role))}>
              {index + 1} · {name(role)} ×
            </button>
          ))}
          {!validPeers.length && <span className="muted">不指定候选人时，由人工指派复核角色。</span>}
        </div>
      )}
      <div className="qr-heading">
        <button className="primary" disabled={disabled}>
          创建并授权
        </button>
        <button type="button" disabled={busy} onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

export function ActionForm({ context, item, finding }: { context: ReviewContext; item: QualityReview; finding?: Finding }) {
  const { taskId, save, busy, reviewers } = context;
  const [action, setAction] = useState<QualityReview["actions"][number] | "">("");
  const [note, setNote] = useState("");
  const [role, setRole] = useState("");
  const transfer = action === "transfer";
  const needsRole = transfer || action === "assign";
  const assigningPeer = item.status === "reviewing" || item.status === "unassigned";
  const excluded = new Set([item.owner_role, item.publisher_role, finding?.author_role,
    ...item.history.filter(e => e.action === "respond" || e.action === "edit").map(e => e.actor)]);
  const choices = transfer
    ? reviewers.filter(r => context.roles.includes(r) && r !== item.publisher_role
      && !(item.status === "reviewing" && r === item.assignee))
    : [...context.roles, "human"].filter(r => r !== item.assignee && !(assigningPeer && excluded.has(r)));
  const label = (key: string) => {
    if (key === "respond" && item.mode === "delegated") return "提交决定";
    if (key === "assign" && item.status === "unassigned") return "指定复核角色";
    return actionLabels[key];
  };
  return (
    <form className="qr-action qr-form" onSubmit={event => {
      event.preventDefault();
      if (busy || !action || !item.actions.includes(action) || !note.trim() || (needsRole && !choices.includes(role))) return;
      void save(() => api.actOnQualityReview(taskId, item.id, {
        action, version: item.version, note: note.trim(), ...(needsRole ? { role } : {}),
      }));
    }}>
      <div className="qr-heading">
        {item.actions.filter(key => Object.hasOwn(actionLabels, key)).map(key => (
          <button key={key} type="button" disabled={busy} aria-pressed={action === key}
            onClick={() => { setAction(key); setRole(""); }}>
            {label(key)}
          </button>
        ))}
      </div>
      {action && <>
        {needsRole && <label>{transfer ? "新提交人" : "指派给"}
          <select required value={role} disabled={busy} onChange={e => setRole(e.target.value)}>
            <option value="">选择角色</option>
            {roleOptions(context, choices)}
          </select>
        </label>}
        {needsRole && !choices.length && <p role="status">
          {transfer ? "没有其他可用的提交人，请先核对问题板评审名单。" :
            assigningPeer ? "没有符合独立性要求的复核人，请补充未参与判断的角色。" :
              "当前没有其他可用角色，请先核对任务参与者。"}
        </p>}
        {action === "withdraw" && <p role="alert">关联问题将一并撤回并保留历史，不能重新提交。此操作不代表复核通过。</p>}
        <label>处理意见与依据<textarea required rows={3} maxLength={4000} value={note} disabled={busy}
          onChange={e => setNote(e.target.value)} /></label>
        <div className="qr-heading">
          <button className={action === "cancel" || action === "withdraw" ? "danger" : "primary"}
            disabled={busy || !note.trim() || (needsRole && !choices.includes(role))}>确认{label(action)}</button>
          <button type="button" disabled={busy} onClick={() => setAction("")}>收起</button>
        </div>
      </>}
    </form>
  );
}
