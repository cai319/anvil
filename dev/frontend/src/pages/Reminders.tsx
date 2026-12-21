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
  fired: "已触发",
  error: "异常",
};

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
      setNotice("提醒已添加。");
      await refresh();
    } catch (e) {
      setError(String(e));
    }
  };

  const fire = async (id: string) => {
    try {
      await api.fireReminder(id);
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
      <PageHeader kicker="REMINDERS" title="提醒" />
      {error && <p className="error">{error}</p>}
      {notice && (
        <InlineNotice tone="success" onDismiss={() => setNotice(null)}>
          {notice}
        </InlineNotice>
      )}

      <div className="toolbar">
        <select value={roleSlug} aria-label="提醒角色" onChange={(e) => setRoleSlug(e.target.value)}>
          <option value="">选择角色…</option>
          {roles.map((r) => (
            <option key={r.slug} value={r.slug}>{r.display_name}</option>
          ))}
        </select>
        <select value={kind} aria-label="提醒类型" onChange={(e) => setKind(e.target.value as Reminder["kind"])}>
          <option value="cron">定时（cron）</option>
          <option value="at">延时（一次性）</option>
          <option value="when">条件（任务 done）</option>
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

      <div className="table-scroll reminders-table-scroll">
      <table className="records board reminders-table">
        <colgroup>
          <col style={{ width: "9%" }} />
          <col style={{ width: "6%" }} />
          <col style={{ width: "14%" }} />
          <col />
          <col style={{ width: "16%" }} />
          <col style={{ width: "8%" }} />
          <col style={{ width: "15%" }} />
        </colgroup>
        <thead>
          <tr><th>角色</th><th>类型</th><th>表达式 / 条件</th><th>提示</th><th>下次触发</th><th>状态</th><th>操作</th></tr>
        </thead>
        <tbody>
          {!loaded && (
            <tr><td colSpan={7}><LoadingState label="正在加载提醒…" /></td></tr>
          )}
          {loaded && items.length === 0 && (
            <tr>
              <td colSpan={7}>
                <EmptyState compact icon="bell" title="还没有提醒"
                  hint="填好上方表单添加；Agent 也可通过 `anvil reminder add` 自建。" />
              </td>
            </tr>
          )}
          {items.map((r) => (
            <tr key={r.id}>
              <td data-label="角色">{roles.find((role) => role.slug === r.role_slug)?.display_name ?? r.role_slug ?? "—"}</td>
              <td data-label="类型">{KIND_LABEL[r.kind] ?? r.kind}</td>
              <td data-label="表达式 / 条件" className="mono reminder-long">{r.kind === "cron" ? r.cron_expr : r.kind === "at" ? r.fire_at : r.when_condition}</td>
              <td data-label="提示" className="reminder-long">{r.prompt ?? "—"}</td>
              <td data-label="下次触发" className="mono muted">{formatDateTime(r.next_fire_at) || "—"}</td>
              <td data-label="状态">{STATUS_LABEL[r.status] ?? r.status}</td>
              <td data-label="操作">
                <button className="small" onClick={() => fire(r.id)}>立即触发</button>
                <button className="small danger" onClick={() => remove(r.id)}>删除</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
    </div>
  );
}
