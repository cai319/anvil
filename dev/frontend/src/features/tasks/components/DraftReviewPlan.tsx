import { useState } from "react";
import type { BoardDraft, DraftReviewItem } from "../../../app/api";

const modes = {
  delegated: "管理决策",
  specialist: "专业核实",
  independent: "独立复核",
};
const triggers = { approval: "批准后", completion: "工作流完成后" };

export function DraftReviewPlan({
  draft, value, setValue, name, roles, busy, changed, stale,
}: {
  draft: BoardDraft;
  value: DraftReviewItem[];
  setValue: (next: DraftReviewItem[] | null) => void;
  name: (role: string) => string;
  roles?: string[];
  busy: boolean;
  changed: boolean;
  stale: boolean;
}) {
  const [editing, setEditing] = useState<number | null>(null);
  if (!draft.draft_revision && !value.length) return null;
  const editable = !busy && !stale && !!draft.draft_revision;
  const display = (role: string) => role === "human" ? "人工" : role && (name(role) || role);
  const options = (exclude: string[] = []) =>
    [...new Set([...(roles ?? []), "human"])].filter(role => !exclude.includes(role)).map(role =>
      <option key={role} value={role}>{display(role)}{role !== "human" && display(role) !== role ? " · " + role : ""}</option>);
  const add = () => {
    setEditing(value.length);
    setValue([...value, { mode: "specialist", trigger: "approval", title: "", scope: "", owner_role: "" }]);
  };
  return (
    <div className="draft-plan" role="group" aria-label="决策与复核安排">
      <div className="qr-heading">
        <strong>决策与复核 · {value.length} 项</strong>
        {changed && <span className="qr-state">已修改 · 批准时生效</span>}
        <span className="qr-spacer" />
        {changed && <button type="button" className="small" disabled={busy}
          onClick={() => { setValue(null); setEditing(null); }}>{stale ? "放弃修改并查看新版" : "恢复提案"}</button>}
        {draft.draft_revision && <button type="button" className="small" disabled={!editable || !roles}
          onClick={add}>＋ 新增安排</button>}
      </div>
      {stale && <p className="error" role="alert">草案已更新，请核对新版后再批准。</p>}
      {!draft.draft_revision && <p className="error" role="alert">缺少草案版本，请刷新后再审批。</p>}
      {!!value.length && <span className="muted">随工作流一起授权，未结事项需在交付前处理。复核不增加问题板写权限。</span>}
      {value.some(item => item.recommendation) && (
        <span className="muted">建议供负责人参考，不代替本人签署，也不会自动判定通过。</span>
      )}
      {value.map((item, i) => {
        const patch = (fields: Partial<DraftReviewItem>) => setValue(
          value.map((row, n) => n === i ? { ...row, ...fields } : row));
        const peers = item.peer_roles ?? [];
        const independent = item.mode === "independent";
        const owner = item.mode === "delegated" ? "决策人" : "分析负责人";
        const valid = item.title.trim() && item.scope.trim() && item.owner_role;
        return (
          <div className="draft-plan-item" key={i}>
            <div className="qr-heading">
              <span className="qr-kicker">{modes[item.mode]}</span>
              <strong>{item.title || "待填写事项"}</strong>
              <span className="muted">{triggers[item.trigger ?? "approval"]}</span>
              <span className="qr-spacer" />
              <button className="small" type="button" disabled={!editable || !roles}
                onClick={() => setEditing(editing === i ? null : i)}>{editing === i ? "收起" : "修改"}</button>
              <button className="small danger" type="button" disabled={!editable}
                onClick={() => { setValue(value.filter((_, n) => n !== i)); setEditing(null); }}>移除</button>
            </div>
            {editing !== i ? (
              <>
                <div>{owner} · {display(item.owner_role) || "待选择"}
                  {independent && !!peers.length && <>　复核顺序 · {peers.map(display).join(" → ")}</>}</div>
                <div className="qr-copy muted">{item.scope}</div>
                {item.recommendation && <div className="qr-copy draft-recommendation">
                  <strong>Cindy 建议</strong>　{item.recommendation}
                </div>}
              </>
            ) : (
              <fieldset disabled={!editable} className="qr-form">
                <label>事项标题<input value={item.title} maxLength={180} required
                  onChange={event => patch({ title: event.target.value })} /></label>
                <div className="qr-fields">
                  <label>处理方式<select value={item.mode} onChange={event => patch({
                    mode: event.target.value as DraftReviewItem["mode"], peer_roles: [],
                  })}>
                    {Object.entries(modes).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                  </select></label>
                  <label>{owner}<select value={item.owner_role} required onChange={event => {
                    const role = event.target.value;
                    patch({ owner_role: role, peer_roles: peers.filter(p => p !== role) });
                  }}><option value="">选择工作流角色</option>{options()}</select></label>
                  <label>发起时机<select value={item.trigger ?? "approval"}
                    onChange={event => patch({ trigger: event.target.value as DraftReviewItem["trigger"] })}>
                    {Object.entries(triggers).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
                  </select></label>
                </div>
                {independent && <div className="qr-peers">
                  <label>复核候选（按添加顺序）<select value="" onChange={event => {
                    if (event.target.value) patch({ peer_roles: [...peers, event.target.value] });
                  }}>
                    <option value="">添加候选人</option>{options([item.owner_role, ...peers])}
                  </select></label>
                  {peers.map((peer, n) => <button className="small" key={peer} type="button"
                    aria-label={"移除候选人 " + display(peer)}
                    onClick={() => patch({ peer_roles: peers.filter(r => r !== peer) })}>
                    {n + 1} · {display(peer)} ×
                  </button>)}
                </div>}
                <label>授权范围或核实依据<textarea value={item.scope} rows={2} maxLength={2000} required
                  onChange={event => patch({ scope: event.target.value })} /></label>
                <label>建议方案与理由（可选）<textarea value={item.recommendation ?? ""} rows={2} maxLength={1000}
                  onChange={event => patch({ recommendation: event.target.value })} /></label>
              </fieldset>
            )}
            {independent && !peers.length && <div className="muted">没有复核候选，将请求人工指派复核人。</div>}
            {!valid && <div className="error">请补全标题、负责人和范围后再批准。</div>}
          </div>
        );
      })}
    </div>
  );
}
