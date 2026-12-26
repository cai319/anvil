import { useEffect, useRef, useState } from "react";
import {
  api, type Finding, type QualityReview, type QualityReviewList,
  type ReviewMode, type ReviewStatus, type Role,
} from "../../../app/api";
import { ApiError } from "../../../shared/api/errors";
import { createRequestScope } from "../../../shared/data/requestScope";
import { taskTabHref } from "../../../shared/domain/taskTab";
import { ErrorNotice } from "../../../shared/ui/ErrorNotice";
import { formatDateTime } from "../../../shared/ui/time";
import { ActionForm, CreateForm, actionLabels, type ReviewContext } from "./QualityReviewForms";

const labels: Record<ReviewStatus, string> = {
  scheduled: "待工作流完成", proposed: "待授权", pending: "待处理", reviewing: "待独立复核",
  unassigned: "待指派", resolved: "已解决", cancelled: "已撤销",
};
const modes: Record<ReviewMode, string> = {
  delegated: "管理决策", specialist: "专业核实", independent: "独立复核",
};

interface Props {
  taskId: string;
  boardEnabled: boolean;
  initialReviewId?: string | null;
  initialFindingId: string | null;
  roles: Pick<Role, "slug" | "display_name">[];
  terminal: boolean;
}

function ReviewDetail({ item, context, finding }: {
  item: QualityReview;
  context: ReviewContext;
  finding?: Finding;
}) {
  const { name } = context;
  return (
    <section className="qr-detail" aria-label="事项详情">
      <header className="qr-heading">
        <span className="qr-kicker">{modes[item.mode]}</span>
        <h3>{item.title}</h3>
        <span className="qr-state" data-state={item.status}>{labels[item.status]}</span>
        <small>v{item.version}</small>
      </header>
      <p className="qr-copy">{item.scope}</p>
      <dl className="qr-roles">
        <div><dt>提出人</dt><dd>{name(item.created_by)}</dd></div>
        <div><dt>{item.mode === "delegated" ? "决策人" : "分析负责人"}</dt><dd>{name(item.owner_role)}</dd></div>
        {item.mode === "independent" && (
          <div><dt>复核候选 · 按优先顺序</dt><dd>{item.peer_roles.map(name).join(" → ") || "未指定"}</dd></div>
        )}
        {item.publisher_role && <div><dt>问题提交人</dt><dd>{name(item.publisher_role)}</dd></div>}
        <div><dt>当前处理人</dt><dd>{item.assignee ? name(item.assignee) : labels[item.status]}</dd></div>
      </dl>
      {item.finding_id && (
        <p>关联问题　<a href={taskTabHref(item.task_id, "findings") + "&finding=" + encodeURIComponent(item.finding_id)}>
          {finding?.title || item.finding_id}
        </a> {finding && <span className="muted"> · 创建者 {name(finding.author_role)}</span>}</p>
      )}
      {item.actions.length > 0 && <ActionForm context={context} item={item} finding={finding} />}
      <h4>处理记录 · {item.history.length}</h4>
      <ol className="qr-history">
        {item.history.slice().reverse().map((event, i) => (
          <li key={i}>
            <div className="qr-heading">
              <b>{name(event.actor)}</b>
              <span>{actionLabels[event.action] ?? event.action}</span>
              {event.assigned_to && <span>→ {name(event.assigned_to)}</span>}
              <time dateTime={event.at}>{formatDateTime(event.at)}</time>
            </div>
            {event.note && <div className="qr-copy">{event.note}</div>}
          </li>
        ))}
      </ol>
    </section>
  );
}

export default function QualityReviews({ taskId, boardEnabled, initialReviewId, initialFindingId, roles, terminal }: Props) {
  const [data, setData] = useState<QualityReviewList | null>(null);
  const [board, setBoard] = useState<Awaited<ReturnType<typeof api.listFindings>> | null>(null);
  const [boardError, setBoardError] = useState("");
  const [selected, setSelected] = useState<string | null>(initialReviewId || null);
  const [creating, setCreating] = useState(false);
  const [related, setRelated] = useState(boardEnabled ? initialFindingId : null);
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const scope = useRef(createRequestScope());
  const needBoard = boardEnabled && Boolean(creating || related || data?.items.some(i => i.finding_id));

  useEffect(() => {
    const request = scope.current.begin();
    setBusy(true);
    api.listQualityReviews(taskId, request.signal)
      .then((list) => { if (request.isCurrent()) setData(list); })
      .catch((e) => { if (request.isCurrent()) setError(String(e)); })
      .finally(() => { if (request.isCurrent()) setBusy(false); });
    return () => scope.current.cancel();
  }, [taskId, refresh]);

  useEffect(() => {
    if (!needBoard) return;
    const ctrl = new AbortController();
    setBoardError("");
    api.listFindings(taskId, { signal: ctrl.signal })
      .then((value) => { if (!ctrl.signal.aborted) setBoard(value); })
      .catch((e) => { if (!ctrl.signal.aborted) setBoardError(String(e)); });
    return () => ctrl.abort();
  }, [taskId, needBoard, refresh]);

  const reload = () => { setError(""); setRefresh(n => n + 1); };
  const save = async (mutation: () => Promise<QualityReview>) => {
    if (busy) return;
    const request = scope.current.begin();
    setBusy(true);
    setError("");
    try {
      const saved = await mutation();
      if (!request.isCurrent()) return;
      setData(prev => prev && { ...prev, items: [saved, ...prev.items.filter(row => row.id !== saved.id)] });
      if (saved.finding_id && saved.history.at(-1)?.action === "withdraw") {
        setBoard(prev => prev && { ...prev, items: prev.items.map(f =>
          f.id === saved.finding_id ? { ...f, status: "withdrawn" as const } : f) });
      }
      setSelected(saved.id);
      setCreating(false);
      setQuery("");
      if (related !== saved.finding_id) setRelated(null);
    } catch (e) {
      if (!request.isCurrent()) return;
      if (e instanceof ApiError && e.status === 409) {
        setRefresh(n => n + 1);
        setError(`${e.message}。请核对当前版本后再操作。`);
      } else setError(String(e));
    } finally {
      if (request.isCurrent()) setBusy(false);
    }
  };

  const names = new Map(roles.map(r => [r.slug, r.display_name]));
  const name = (slug: string) => slug === "human" ? "人工" : names.get(slug) || slug;
  const needle = query.trim().toLowerCase();
  const items = (data?.items ?? []).filter(item => (!related || item.finding_id === related)
    && (!needle || [item.id, item.title, item.scope, labels[item.status], modes[item.mode],
      ...[item.owner_role, item.assignee, item.publisher_role, ...item.peer_roles]
        .flatMap(role => role ? [role, name(role)] : [])].join(" ").toLowerCase().includes(needle)));
  const current = selected ? items.find(i => i.id === selected) : items[0];
  const context: ReviewContext = {
    taskId, name, busy, save, roles: data?.roles ?? [],
    reviewers: board?.board_reviewer_roles ?? board?.reviewers ?? [],
  };

  return (
    <section className="quality-reviews" aria-label="决策与复核">
      <header className="qr-heading">
        <h2>决策与复核</h2>
        {data && <span className="muted">{items.length} 项</span>}
        <span className="qr-spacer" />
        <button className="small" disabled={busy} onClick={reload}>刷新</button>
        {!terminal && <button className="primary" disabled={!data || busy || creating}
          onClick={() => setCreating(true)}>新建事项</button>}
      </header>
      {error && <ErrorNotice message={error} retrying={busy} onRetry={reload} />}
      {boardError && <ErrorNotice message={"关联问题加载失败 · " + boardError} onRetry={reload} />}
      {!data && !error && <p role="status">正在读取决策与复核…</p>}
      {data && creating && (
        <CreateForm context={context} initialFindingId={related}
          findings={boardEnabled ? board?.items : undefined} onCancel={() => setCreating(false)} />
      )}
      {data && !creating && (
        <div className="qr-layout">
          <section className="qr-list" aria-label="事项列表">
            <input type="search" aria-label="筛选事项" placeholder="搜索标题、状态或责任人"
              value={query} onChange={e => { setSelected(null); setQuery(e.target.value); }} disabled={busy} />
            {related && <button className="small" onClick={() => setRelated(null)}>仅看关联问题 · 显示全部</button>}
            {items.map(item => (
              <button key={item.id} disabled={busy} aria-pressed={item.id === current?.id}
                onClick={() => { setSelected(item.id); setError(""); }}>
                <strong>{item.title}</strong>
                <span className="qr-heading">
                  <span className="qr-state" data-state={item.status}>{labels[item.status]}</span>
                  {item.assignee && name(item.assignee)}
                  <small>{modes[item.mode]}</small>
                </span>
              </button>
            ))}
          </section>
          {current ? (
            <ReviewDetail key={current.id + ":" + current.version} item={current} context={context}
              finding={board?.items.find(f => f.id === current.finding_id)} />
          ) : <section className="qr-detail">
            <h3>{selected ? "未找到指定事项，请核对任务和事项编号" : related ? "此问题尚无关联事项" : needle ? "没有匹配的事项" : "暂无决策与复核事项"}</h3>
            <p className="muted">授权内的管理事项由负责人直接决定。专业问题请相应角色核实，有独立验收要求时再安排复核。</p>
          </section>}
        </div>
      )}
    </section>
  );
}
