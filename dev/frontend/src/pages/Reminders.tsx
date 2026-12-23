import { useEffect, useState } from "react";
import { api, type Reminder, type Role } from "../app/api";
import { queries } from "../app/queries";
import { formatDateTime } from "../shared/ui/time";
import { EmptyState, InlineNotice, LoadingState, PageHeader } from "../shared/ui/ui";
import { confirmDialog } from "../shared/ui/dialogs";
import { useLiveRefresh } from "../shared/live/useLiveRefresh";

const KIND_LABEL: Record<string, string> = { cron: "定时", at: "延时", when: "条件" };
const STATUS_LABEL: Record<string, string> = {
  pending: "待触发",
  error: "异常",
};

function Trigger({ reminder: r }: { reminder: Reminder }) {
  if (r.status === "error") return <>触发异常</>;
  if (r.kind === "when") {
    const condition = r.when_condition ?? "";
    const [, id, state] = condition.startsWith("task:") ? condition.split(":") : ["", condition];
    return <span title={condition}>等待任务 {id?.slice(0, 8)}<br />{!state || state === "done" ? "完成后触发" : "状态变为 " + state}</span>;
  }
  return r.next_fire_at ? <>{r.kind === "cron" ? "下次检查" : "计划触发"}<br />{formatDateTime(r.next_fire_at)}</> : <>暂无触发时间</>;
}

export function Reminders() {
  const [roles, setRoles] = useState<Role[]>([]);
  const [items, setItems] = useState<Reminder[]>([]);
  const [roleSlug, setRoleSlug] = useState("");
  const [kind, setKind] = useState<Reminder["kind"]>("cron");
  const [cron, setCron] = useState("0 9 * * *");
  const [at, setAt] = useState("");
  const [when, setWhen] = useState("");
  const [prompt, setPrompt] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);

  const [creating, setCreating] = useState(false);
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [cycle, setCycle] = useState("");
  const names = new Map(roles.map(role => [role.slug, role.display_name]));
  const matches = items.filter(r => r.status !== "fired" &&
    [r.role_slug, names.get(r.role_slug), r.prompt, r.when_condition, r.cron_expr, r.fire_at]
      .join(" ").toLowerCase().includes(query.trim().toLowerCase()));

  const visible = matches.filter(r => (!status || r.status === status) &&
    (!cycle || (r.kind === "cron" ? "repeat" : "once") === cycle));

  const refresh = () =>
    Promise.all([queries.roles(), api.listReminders()])
      .then(([r, rem]) => {
        setRoles(r);
        setItems(rem);
        setLoaded(true);
        if (!roleSlug && r.length) setRoleSlug(r[0].slug);
      })
      .catch((e) => setError(String(e)));

  useEffect(() => {
    refresh();
  }, []);

  // 提醒触发由后端定时器驱动，没有 SSE 事件；低频轮询保证状态不过期。
  useLiveRefresh(refresh, {
    topics: [],
    pollMs: 60_000,
    initial: false,
  });

  const create = async () => {
    if (!roleSlug || !prompt.trim()) return;
    const body: Record<string, unknown> = { role_slug: roleSlug, kind, prompt: prompt.trim() };
    if (kind === "cron") body.cron_expr = cron.trim();
    if (kind === "at") body.fire_at = at ? new Date(at).toISOString() : "";
    if (kind === "when") body.when_condition = when.trim();
    try {
      await api.addReminder(body);
      setPrompt("");
      setCreating(false);
      setStatus("");
      setCycle("");
      setQuery("");
      setNotice("提醒已添加。");
      await refresh();
    } catch (e) {
      setError(String(e));
    }
  };

  const fire = async (r: Reminder) => {
    const ok = await confirmDialog({
      title: "立即触发提醒？",
      message: "将立即唤醒" + (names.get(r.role_slug) ?? r.role_slug) +
        (r.kind === "cron" ? "，后续仍按原计划调度。" : "，跳过时间或任务条件。创建运行后删除此一次性计划，保留审计记录。"),
      confirmLabel: "确认触发",
    });
    if (!ok) return;
    try {
      await api.fireReminder(r.id);
      await refresh();
    } catch (e) {
      setError(String(e));
    }
  };

  const remove = async (id: string) => {
    const ok = await confirmDialog({
      title: "删除提醒？",
      message: "确定删除该提醒？删除后不会再触发。",
      confirmLabel: "删除提醒",
      danger: true,
    });
    if (!ok) return;
    try {
      await api.deleteReminder(id);
      setNotice("提醒已删除。");
      await refresh();
    } catch (e) {
      setError(String(e));
    }
  };

  return (
    <div className="reminders-page">
      <PageHeader kicker="REMINDERS" title="提醒"
        subtitle="一次性计划触发后自动删除并保留审计，循环计划按周期检查。"
        actions={<a className="small btn" href="/governance?tab=audit&amp;action=reminder">查看触发记录</a>} />
      {error && <p className="error">{error}</p>}
      {notice && (
        <InlineNotice tone="success" onDismiss={() => setNotice(null)}>
          {notice}
        </InlineNotice>
      )}

      <div className="toolbar">
        <input type="search" aria-label="搜索提醒" placeholder="搜索角色、提示或条件" value={query} onChange={e => setQuery(e.target.value)} />
        <select aria-label="提醒状态" value={status} onChange={e => setStatus(e.target.value)}>
          <option value="">全部状态</option>
          {Object.entries(STATUS_LABEL).map(([k, name]) => <option key={k} value={k}>{name}</option>)}
        </select>
        <select aria-label="重复方式" value={cycle} onChange={e => setCycle(e.target.value)}>
          <option value="">全部计划</option>
          <option value="once">一次性 · {matches.filter(r => r.kind !== "cron").length}</option>
          <option value="repeat">循环 · {matches.filter(r => r.kind === "cron").length}</option>
        </select>
        <span className="muted">{visible.length} 条</span>
        <button className="primary" aria-expanded={creating} onClick={() => setCreating(!creating)}>{creating ? "收起表单" : "＋ 新建提醒"}</button>
      </div>
      {creating && (
      <div className="toolbar">
        <select value={roleSlug} aria-label="提醒角色" onChange={(e) => setRoleSlug(e.target.value)}>
          <option value="">选择角色…</option>
          {roles.map((r) => (
            <option key={r.slug} value={r.slug}>{r.display_name}</option>
          ))}
        </select>
        <select value={kind} aria-label="提醒类型" onChange={(e) => setKind(e.target.value as Reminder["kind"])}>
          <option value="cron">循环 · 定时（cron）</option>
          <option value="at">一次性 · 延时</option>
          <option value="when">一次性 · 任务完成</option>
        </select>
        {kind === "cron" && (
          <input value={cron} aria-label="cron 表达式" onChange={(e) => setCron(e.target.value)} placeholder="0 9 * * *" />
        )}
        {kind === "at" && (
          <input type="datetime-local" value={at} aria-label="触发时间"
            onChange={(e) => setAt(e.target.value)} />
        )}
        {kind === "when" && (
          <input value={when} aria-label="条件任务 ID" onChange={(e) => setWhen(e.target.value)}
            placeholder="任务 id（如 T-1042）" />
        )}
        <input
          value={prompt}
          aria-label="提醒内容"
          onChange={(e) => setPrompt(e.target.value)}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.key === "Enter") create();
          }}
          placeholder="到期时注入给角色的提示"
          style={{ flex: 1 }}
        />
        <button className="primary" onClick={create} disabled={!roleSlug || !prompt.trim()}>添加提醒</button>
      </div>

      )}
      <div className="reminder-list">
        {!loaded && <LoadingState label="正在加载提醒…" />}
        {loaded && !visible.length && <EmptyState compact icon="bell" title={items.length ? "没有匹配的提醒" : "还没有提醒"} />}
        {visible.map(r => (
          <article key={r.id} className="reminder-row">
            <div><strong>{names.get(r.role_slug) ?? r.role_slug}</strong>
              <div className="reminder-meta">
                <span className={r.kind === "cron" ? "repeat" : "once"}>{r.kind === "cron" ? "循环" : "一次性"}</span>
                {KIND_LABEL[r.kind] ?? r.kind} · {STATUS_LABEL[r.status] ?? r.status}
              </div>
            </div>
            <details>
              <summary><span>{r.prompt?.trim().slice(0, 100) || "查看提醒"}</span></summary>
              <div className="muted">{r.kind === "cron" ? r.cron_expr : r.kind === "at" ? r.fire_at : r.when_condition}</div>
              <p>{r.prompt}</p>
            </details>
            <div className="muted"><Trigger reminder={r} /></div>
            <div className="card-actions">
              {r.kind === "when" && r.prompt?.startsWith("【知识收割】")
                ? <span className="muted" title="任务完成后自动收割知识">自动触发</span>
                : <button className="small" onClick={() => fire(r)}>立即触发</button>}
              <button className="small danger" onClick={() => remove(r.id)}>删除</button>
            </div>
          </article>
        ))}
      </div>
    </div>
  );
}
