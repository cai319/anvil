import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  api,
  type Channel,
  type KnowledgeAuthority,
  type KnowledgeCardCheck,
  type KnowledgeKind,
  type KnowledgeReview,
  type Participant,
  type Role,
  type Task,
  type WorkspaceKnowledge,
} from "../app/api";
import { queries } from "../app/queries";
import { EmptyState, LoadingState, PageHeader } from "../shared/ui/ui";
import { Icon } from "../shared/ui/Icon";
import { useModalA11y } from "../shared/ui/useModalA11y";
import { NewTaskModal } from "../features/tasks/components/NewTaskModal";
import { useLiveRefresh } from "../shared/live/useLiveRefresh";
import { confirmDialog } from "../shared/ui/dialogs";
import {
  UNBOUND_CHANNEL_VIEW,
  channelSelectionSearch,
  parseChannelSelection,
  type ChannelSelectionPatch,
} from "../features/tasks/model/channelView";
import { createLatestRequestGate } from "../shared/data/requestSequence";
import {
  AUTHORITY_LABEL,
  KNOWLEDGE_CARD_FIELDS,
  KNOWLEDGE_QUALITY_FIELDS,
  KNOWLEDGE_FIELD_HINT,
  KNOWLEDGE_KINDS,
  KNOWLEDGE_KIND_LABEL,
  KNOWLEDGE_STATUS_LABEL,
} from "../features/knowledge/model/knowledgeCard";
import { KnowledgeFieldList } from "../features/knowledge/components/knowledge/KnowledgeDetail";
import { TASK_STATUS_META } from "../shared/domain/statusPresentation";

type Tab = "overview" | "tasks" | "knowledge" | "assets" | "participants" | "settings";

const REVIEW_REASON_LABEL: Record<string, string> = {
  expired: "已过期",
  review_due: "复核到期",
  stale: "长期未复核",
  conflict: "冲突未裁决",
  low_hit: "长期未命中",
};

/** 字段说明气泡：固定定位到 body，避免被频道详情的滚动容器裁切。 */
function FieldHint({ text }: { text: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);

  const show = () => {
    const el = ref.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const width = Math.min(280, window.innerWidth - 24);
    const left = Math.min(
      window.innerWidth - width - 12,
      Math.max(12, rect.left + rect.width / 2 - width / 2),
    );
    const spaceBelow = window.innerHeight - rect.bottom;
    const top = spaceBelow >= 110 ? rect.bottom + 8 : Math.max(12, rect.top - 104);
    setPos({ top, left });
  };

  return (
    <>
      <span
        ref={ref}
        className="field-hint"
        tabIndex={0}
        aria-label={text}
        onMouseEnter={show}
        onMouseLeave={() => setPos(null)}
        onFocus={show}
        onBlur={() => setPos(null)}
      >
        ?
      </span>
      {pos && createPortal(
        <span className="field-hint-bubble" style={{ top: pos.top, left: pos.left }} role="tooltip">
          {text}
        </span>,
        document.body,
      )}
    </>
  );
}

function FieldLabel({ label, hint }: { label: string; hint?: string }) {
  return (
    <span className="channel-field-label">
      {label}
      {hint && <FieldHint text={hint} />}
    </span>
  );
}

const TABS: { key: Tab; label: string }[] = [
  { key: "overview", label: "概览" },
  { key: "tasks", label: "任务" },
  { key: "knowledge", label: "知识" },
  { key: "assets", label: "资产" },
  { key: "participants", label: "参与角色" },
  { key: "settings", label: "设置" },
];

export function Channels() {
  const [channels, setChannels] = useState<Channel[]>([]);
  const [channelsLoaded, setChannelsLoaded] = useState(false);
  const [tasksLoaded, setTasksLoaded] = useState(false);
  const [roles, setRoles] = useState<Role[]>([]);
  const [selected, setSelected] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("overview");
  const [participants, setParticipants] = useState<Participant[]>([]);
  const [knowledge, setKnowledge] = useState<WorkspaceKnowledge[]>([]);
  const [review, setReview] = useState<KnowledgeReview | null>(null);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const [createOpen, setCreateOpen] = useState(false);
  const createDialogRef = useModalA11y<HTMLDivElement>(createOpen, () => setCreateOpen(false));
  const [newTaskOpen, setNewTaskOpen] = useState(false);
  const [newName, setNewName] = useState("");
  const [newRepo, setNewRepo] = useState("");
  const [newKnowledgeRepo, setNewKnowledgeRepo] = useState("");
  const [newDescription, setNewDescription] = useState("");

  const [repo, setRepo] = useState("");
  const [description, setDescription] = useState("");
  const [knowledgeRepo, setKnowledgeRepo] = useState("");
  const [roleSlug, setRoleSlug] = useState("");

  const [cardTitle, setCardTitle] = useState("");
  const [cardTldr, setCardTldr] = useState("");
  const [cardKind, setCardKind] = useState<KnowledgeKind>("convention");
  const [cardAuthority, setCardAuthority] = useState<KnowledgeAuthority>("normative");
  const [cardFields, setCardFields] = useState<Record<string, string>>({});
  const [cardCheck, setCardCheck] = useState<KnowledgeCardCheck | null>(null);
  const [harvestTask, setHarvestTask] = useState("");
  const [knowledgeTools, setKnowledgeTools] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [taskQuery, setTaskQuery] = useState("");

  const isUnbound = selected === UNBOUND_CHANNEL_VIEW;
  const selectedChannel = isUnbound ? null : channels.find((c) => c.id === selected) ?? null;
  // 请求序号：只有最新一次频道详情请求可以写状态，避免慢响应覆盖新频道。
  const detailGate = useRef(createLatestRequestGate()).current;

  const refreshChannels = () =>
    queries.channels()
      .then((items) => { setChannels(items); setChannelsLoaded(true); })
      .catch((e) => setError(String(e)));

  const activeId = isUnbound ? UNBOUND_CHANNEL_VIEW : selectedChannel?.id;
  const activeRef = useRef(activeId);
  const refreshDetail = (id: string) => {
    if (id !== activeRef.current) return;
    const token = detailGate.begin();
    if (id === UNBOUND_CHANNEL_VIEW) {
      // 未绑定频道只展示任务；不建立频道知识/资产/参与角色作用域。
      return queries.tasks({ include_archived: true })
        .then((all) => {
          if (!detailGate.isCurrent(token)) return;
          setDetailError(null);
          setTasks(all.filter((t) => !t.workspace_id));
          setTasksLoaded(true);
          setParticipants([]);
          setKnowledge([]);
          setReview(null);
        })
        .catch((e) => {
          if (detailGate.isCurrent(token)) setDetailError(String(e));
        });
    }
    return Promise.all([
      api.listParticipants(id),
      api.listWorkspaceKnowledge(id),
      api.reviewWorkspaceKnowledge(id),
      queries.tasks({ workspace_id: id, include_archived: true }),
    ])
      .then(([p, k, r, t]) => {
        if (!detailGate.isCurrent(token)) return;
        setDetailError(null);
        setParticipants(p);
        setKnowledge(k);
        setReview(r);
        setTasks(t);
        setTasksLoaded(true);
      })
      .catch((e) => {
        if (detailGate.isCurrent(token)) setDetailError(String(e));
      });
  };

  /** 选择同步到 URL；深链刷新后仍停留在同一频道/页签。 */
  const syncChannelUrl = (patch: ChannelSelectionPatch) => {
    try {
      const url = new URL(window.location.href);
      url.search = channelSelectionSearch(url.search, patch);
      window.history.replaceState({}, "", url);
    } catch {
      // 地址栏同步失败不影响频道选择
    }
  };

  const selectChannel = (id: string | null) => {
    if (selected !== id) {
      detailGate.invalidate();
      activeRef.current = undefined;
      setError(null);
    }
    setSelected(id);
    syncChannelUrl({ channel: id });
  };

  const selectTab = (next: Tab) => {
    setTab(next);
    syncChannelUrl({ tab: next });
  };

  useEffect(() => {
    // 支持从任务详情深链：/channels?channel=<id>&tab=knowledge
    const route = parseChannelSelection(window.location.search, TABS.map((t) => t.key));
    if (route.channel) setSelected(route.channel);
    if (route.tab) setTab(route.tab as Tab);
    refreshChannels();
    queries.roles().then(setRoles).catch(() => {});
  }, []);

  useEffect(() => {
    if (channelsLoaded && !selected && channels.length) setSelected(channels[0].id);
  }, [channelsLoaded, channels, selected]);

  useEffect(() => {
    activeRef.current = activeId;
    detailGate.invalidate();
    setDetailError(null);
    setTasks([]);
    setTasksLoaded(false);
    setKnowledge([]);
    setReview(null);
    setParticipants([]);
    setKnowledgeTools(false);
    setCardTitle("");
    setCardTldr("");
    setCardFields({});
    setCardCheck(null);
    if (activeId) refreshDetail(activeId);
    setRoleSlug("");
    setHarvestTask("");
    setTaskQuery("");
  }, [activeId]);

  useLiveRefresh(
    () => Promise.all([
      refreshChannels(),
      selected ? refreshDetail(selected) : Promise.resolve(),
    ]),
    {
      topics: ["task", "tick"],
      tickMinGapMs: 15_000,
      pollMs: 60_000,
      initial: false,
    },
  );

  useEffect(() => {
    setRepo(selectedChannel?.repo ?? "");
    setDescription(selectedChannel?.description ?? "");
    setKnowledgeRepo(selectedChannel?.knowledge_repo ?? "");
  }, [selectedChannel?.id, selectedChannel?.repo, selectedChannel?.description, selectedChannel?.knowledge_repo]);

  useEffect(() => {
    if (cardKind === "convention") setCardAuthority("normative");
    else setCardAuthority("reference");
    setCardFields({});
    setCardCheck(null);
  }, [cardKind]);

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      if (selected) await refreshDetail(selected);
      await refreshChannels();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const createChannel = () =>
    run(async () => {
      if (!newName.trim()) return;
      const c = await api.createChannel(newName.trim(), {
        repo: newRepo.trim() || null,
        description: newDescription.trim() || null,
        knowledge_repo: newKnowledgeRepo.trim() || null,
      });
      setNewName("");
      setNewRepo("");
      setNewKnowledgeRepo("");
      setNewDescription("");
      setCreateOpen(false);
      setChannels(items => [...items.filter(item => item.id !== c.id), c]);
      selectChannel(c.id);
      selectTab("overview");
    });

  const saveChannel = () =>
    run(async () => {
      if (!selected || isUnbound) return;
      await api.updateChannel(selected, {
        repo: repo.trim() || null,
        description: description.trim() || null,
        knowledge_repo: knowledgeRepo.trim() || null,
      });
    });

  const addParticipant = () =>
    run(async () => {
      if (!selected || isUnbound || !roleSlug) return;
      await api.addParticipant(selected, roleSlug);
      setRoleSlug("");
    });

  const removeParticipant = (slug: string) =>
    run(async () => {
      if (!selected || isUnbound) return;
      await api.removeParticipant(selected, slug);
    });

  const cardFieldsPayload = () => Object.fromEntries(
    Object.entries(cardFields).filter(([, v]) => String(v || "").trim())
  );

  const validateCard = async () => {
    setCardCheck(null);
    try {
      setCardCheck(await api.validateKnowledgeCard({
        kind: cardKind,
        fields: cardFieldsPayload(),
        for_approval: true,
      }));
    } catch (e) {
      setError(String(e));
    }
  };

  const createCard = () =>
    run(async () => {
      if (!selected || isUnbound || !cardTitle.trim() || !cardTldr.trim()) return;
      await api.createWorkspaceKnowledge(selected, {
        title: cardTitle.trim(),
        tldr: cardTldr.trim(),
        kind: cardKind,
        authority: cardAuthority,
        fields: cardFieldsPayload(),
      });
      setCardTitle("");
      setCardTldr("");
      setCardFields({});
      setCardCheck(null);
    });

  const approveCard = (card: WorkspaceKnowledge) =>
    run(() => api.approveWorkspaceKnowledge(card.workspace_id, card.id, card.version));
  const rejectCard = (card: WorkspaceKnowledge) =>
    run(() => api.rejectWorkspaceKnowledge(card.workspace_id, card.id, card.version));
  const deleteCard = (card: WorkspaceKnowledge) =>
    run(() => api.deleteWorkspaceKnowledge(card.workspace_id, card.id));
  const resolveConflicts = (card: WorkspaceKnowledge) =>
    run(() => api.resolveWorkspaceKnowledgeConflicts(card.workspace_id, card.id));

  const harvest = () =>
    run(async () => {
      if (!selected || isUnbound || !harvestTask) return;
      await api.harvestWorkspaceKnowledge(selected, harvestTask);
      setHarvestTask("");
    });

  const deleteChannel = () => {
    if (!selected || isUnbound) return;
    void confirmDialog({
      title: "删除频道？",
      message: "任务会解绑进入「#无主题」，频道知识会删除。",
      confirmLabel: "删除频道",
      danger: true,
    }).then((ok) => {
      if (!ok) return;
      void run(async () => {
        await api.deleteChannel(selected);
        setChannels(items => items.filter(item => item.id !== selected));
        if (activeRef.current === selected) selectChannel(UNBOUND_CHANNEL_VIEW);
      });
    });
  };

  const doneTasks = useMemo(
    () => tasks.filter((t) => t.status === "done" || t.status === "closed"),
    [tasks]
  );
  const archivedCount = tasks.filter((t) => t.archived_at).length;
  const visibleTasks = useMemo(() => {
    const needle = taskQuery.trim().toLowerCase();
    if (!needle) return tasks;
    return tasks.filter((t) => t.title.toLowerCase().includes(needle));
  }, [tasks, taskQuery]);
  const emptyTaskText = taskQuery.trim() ? "没有匹配的任务。" : "暂无任务。";

  const renderTaskSearch = () => (
    <div className="channel-task-search">
      <input value={taskQuery} onChange={(e) => setTaskQuery(e.target.value)}
        placeholder="按任务名称过滤" aria-label="按任务名称过滤" />
      <span className="muted">{taskQuery ? visibleTasks.length + " / " : ""}{tasks.length} 个任务</span>
      {archivedCount > 0 && <span className="muted">含 {archivedCount} 个已归档</span>}
      {taskQuery && (
        <button type="button" className="small" onClick={() => setTaskQuery("")}>清除</button>
      )}
    </div>
  );

  const renderTaskList = (items: Task[]) => (
    <ul className="roles-list channel-task-list">
      {!tasksLoaded && (
        <li><LoadingState label="正在加载任务…" /></li>
      )}
      {tasksLoaded && items.length === 0 && <li className="muted">{emptyTaskText}</li>}
      {items.map((t) => (
        <li key={t.id}>
          <a className="channel-task-link" href={`/tasks/${t.id}`}>
            <span className={`status status-${t.status}`}>
              {TASK_STATUS_META[t.status]?.label ?? t.status}
            </span>
            <span>{t.title}</span>
            <span className="channel-task-meta muted">
              {t.parent_id && <small>子任务</small>}
              {t.archived_at && <small title={t.archived_at.slice(0, 10)}>已归档</small>}
              <small>{t.repo || "临时知识空间"}</small>
            </span>
          </a>
        </li>
      ))}
    </ul>
  );

  return (
    <div className="roles roles-page channels-page">
      <PageHeader
        kicker="CHANNELS"
        title="频道"
        subtitle="任务归属 · 知识作用域 · 资产"
        actions={
          <button className="primary" onClick={() => setCreateOpen(true)}>新建频道</button>
        }
      />
      {error && <p className="error">{error}</p>}
      {detailError && <p className="error">{detailError}</p>}
      {channelsLoaded && selected && !activeId && !busy && <p role="status" className="error">找不到此频道，请重新选择。</p>}

      <div className="roles-layout">
        <ul className="roles-list channels-list">
          <li className={isUnbound ? "active" : ""}>
            <a href="#" onClick={(e) => { e.preventDefault(); selectChannel(UNBOUND_CHANNEL_VIEW); }}>
              <span className="channel-list-name"># 无主题</span>
              <small className="muted">未绑定频道的任务</small>
            </a>
          </li>
          {!channelsLoaded && <li><LoadingState label="正在加载频道…" /></li>}
          {channelsLoaded && channels.length === 0 && (
            <li>
              <EmptyState compact icon="hash" title="还没有频道"
                hint="用右上角「新建频道」创建第一个工作区。" />
            </li>
          )}
          {channels.map((c) => (
            <li key={c.id} className={selected === c.id ? "active" : ""}>
              <a href="#" onClick={(e) => { e.preventDefault(); selectChannel(c.id); }}>
                <span className="channel-list-name">{c.name}</span>
                <small className="muted">
                  {c.participant_count ?? c.member_count} 参与 · {c.task_count} 任务
                </small>
              </a>
            </li>
          ))}
        </ul>

        <div className="roles-detail">
          {isUnbound ? (
            <>
              <div className="role-detail-head">
                <div className="role-detail-title">
                  <h2># 无主题</h2>
                  <span className="mono">未绑定频道的任务 · 不建立知识作用域</span>
                </div>
              </div>
              <div className="channel-detail-body">
                <p className="muted">
                  这些任务没有上一层频道，知识没有共通主题，因此不提供频道知识、资产或参与角色；归档任务也在这里查看。该视图是内置的，不是真实频道对象，不可删除。
                </p>
                <h3>未绑定任务</h3>
                <p className="muted">
                  共 {tasks.length} 个任务，其中 {archivedCount} 个已归档。
                </p>
                {tasks.length > 0 && renderTaskSearch()}
                {renderTaskList(visibleTasks)}
              </div>
            </>
          ) : !selectedChannel ? (
            <p className="muted">选择左侧频道管理任务、知识与参与角色。</p>
          ) : (
            <>
              <div className="role-detail-head">
                <div className="role-detail-title">
                  <h2>{selectedChannel.name}</h2>
                  {selectedChannel.repo && <span className="mono">{selectedChannel.repo}</span>}
                </div>
              </div>
              <div className="tabs" role="tablist" aria-label="频道页签">
                {TABS.map((t) => (
                  <button key={t.key} role="tab" aria-selected={tab === t.key}
                    className={tab === t.key ? "active" : ""}
                    onClick={() => selectTab(t.key)}>
                    {t.label}
                    {t.key === "tasks" && tasks.length > 0 && (
                      <span className="tab-count">{tasks.length}</span>
                    )}
                  </button>
                ))}
              </div>

              <div className="channel-detail-body">
                {tab === "overview" && (
                  <>
                    <div className="channel-stats">
                      <div className="channel-stat">
                        <span>任务</span><strong>{tasks.length}</strong>
                        <small>{archivedCount} 个已归档</small>
                      </div>
                      <div className="channel-stat">
                        <span>知识卡</span><strong>{knowledge.length}</strong>
                        <small>{knowledge.filter((k) => k.status === "approved").length} 个已批准</small>
                      </div>
                      <div className="channel-stat">
                        <span>参与角色</span><strong>{participants.length}</strong>
                        <small>仅自动分配偏好</small>
                      </div>
                    </div>

                    <h3>频道信息</h3>
                    <div className="channel-form-grid two-col">
                      <label>
                        执行 repo
                        <input value={repo} onChange={(e) => setRepo(e.target.value)}
                          placeholder="频道默认/领域 repo；任务可不同" />
                      </label>
                      <label>
                        知识 repo
                        <input value={knowledgeRepo} onChange={(e) => setKnowledgeRepo(e.target.value)}
                          placeholder="频道知识卡所属 knowledge repo" />
                      </label>
                      <label className="span-2">
                        描述
                        <textarea value={description} onChange={(e) => setDescription(e.target.value)}
                          rows={2} placeholder="这个频道负责什么、涉及哪些技术领域" />
                      </label>
                    </div>
                    <div className="toolbar">
                      <button type="button" className="primary" onClick={saveChannel} disabled={busy}>
                        保存频道信息
                      </button>
                      <button type="button" onClick={() => setNewTaskOpen(true)}>新建任务</button>
                      <button type="button" onClick={() => selectTab("tasks")}>查看全部任务</button>
                    </div>
                  </>
                )}

                {tab === "tasks" && (
                  <>
                    {tasks.length > 0 && renderTaskSearch()}
                    {renderTaskList(visibleTasks)}
                  </>
                )}

                {tab === "knowledge" && (
                  <>
                    <div className="channel-knowledge-head">
                      <strong>频道知识 · {knowledge.length}</strong>
                      <button type="button" className="primary" aria-expanded={knowledgeTools}
                        aria-controls="channel-knowledge-tools" onClick={() => setKnowledgeTools(!knowledgeTools)}>
                        {knowledgeTools ? "收起创建与收割" : "＋ 创建或收割知识"}
                      </button>
                    </div>
                    <section id="channel-knowledge-tools" hidden={!knowledgeTools}>
                    <h3>新增知识卡</h3>
                    <div className="channel-form-grid">
                      <label className="span-2">
                        <FieldLabel label="标题" hint={KNOWLEDGE_FIELD_HINT.title} />
                        <input value={cardTitle} onChange={(e) => setCardTitle(e.target.value)} />
                      </label>
                      <label className="span-2">
                        <FieldLabel label="TL;DR" hint={KNOWLEDGE_FIELD_HINT.tldr} />
                        <input value={cardTldr} onChange={(e) => setCardTldr(e.target.value)} />
                      </label>
                      <label>
                        <FieldLabel label="类型" hint={KNOWLEDGE_FIELD_HINT.kind} />
                        <select value={cardKind} onChange={(e) => setCardKind(e.target.value as KnowledgeKind)}>
                          {KNOWLEDGE_KINDS.map((k) => <option key={k} value={k}>{KNOWLEDGE_KIND_LABEL[k]}</option>)}
                        </select>
                      </label>
                      <label>
                        <FieldLabel label="约束力" hint={KNOWLEDGE_FIELD_HINT.authority} />
                        <select value={cardAuthority} onChange={(e) => setCardAuthority(e.target.value as KnowledgeAuthority)}>
                          <option value="normative">normative（仅 convention）</option>
                          <option value="reference">reference</option>
                        </select>
                      </label>
                      <p className="muted">
                        知识提交前必须条款：标题、TLDR、正文、通用质量字段与该类型必填字段必须完整；缺项会被服务端以“知识格式不合法”拒绝。
                      </p>
                      {[...KNOWLEDGE_QUALITY_FIELDS,
                        ...KNOWLEDGE_CARD_FIELDS[cardKind]].map((f) => (
                        <label key={f.key}>
                          <FieldLabel label={f.label}
                            hint={KNOWLEDGE_FIELD_HINT[f.key] || (f as { hint?: string }).hint || ""} />
                          <textarea rows={2} value={cardFields[f.key] || ""}
                            onChange={(e) => setCardFields({ ...cardFields, [f.key]: e.target.value })} />
                        </label>
                      ))}
                    </div>
                    <div className="toolbar">
                      <button type="button" onClick={validateCard} disabled={busy}>
                        校验完整度
                      </button>
                      <button type="button" className="primary" onClick={createCard} disabled={busy}>
                        创建知识卡
                      </button>
                      {cardCheck && (
                        <span className="muted">
                          完整度 {Math.round(cardCheck.completeness * 100)}%
                        </span>
                      )}
                    </div>
                    {cardCheck?.errors.map((msg) => (
                      <p key={msg} className="error">{msg}</p>
                    ))}
                    {cardCheck?.warnings.map((msg) => (
                      <p key={msg} className="muted">⚠ {msg}</p>
                    ))}

                    <h3>从任务收割</h3>
                    <div className="toolbar">
                      <select value={harvestTask} onChange={(e) => setHarvestTask(e.target.value)}>
                        <option value="">选择已完成任务</option>
                        {doneTasks.map((t) => <option key={t.id} value={t.id}>{t.title}</option>)}
                      </select>
                      <button type="button" onClick={harvest} disabled={busy || !harvestTask}>收割</button>
                    </div>

                    </section>
                    <h3>知识复盘</h3>
                    {!review || review.total === 0 ? (
                      <p className="muted">暂无过期、待复核、冲突或长期未命中的知识卡。</p>
                    ) : (
                      <ul className="roles-list channel-knowledge-list">
                        {review.items.map(({ card, reasons }) => (
                          <li key={card.id}>
                            <strong>{card.title}</strong>
                            <span className="channel-knowledge-badges">
                              {reasons.map((reason) => (
                                <span key={reason} className="review-reason">
                                  {REVIEW_REASON_LABEL[reason] ?? reason}
                                </span>
                              ))}
                              <small className="muted">新鲜度 {(card.freshness ?? 0).toFixed(2)}</small>
                            </span>
                            {reasons.includes("conflict") && (
                              <button type="button" className="small"
                                onClick={() => resolveConflicts(card)} disabled={busy}>
                                冲突已裁决
                              </button>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}

                    <h3>频道知识</h3>
                    <ul className="roles-list channel-knowledge-list">
                      {knowledge.length === 0 && <li className="muted">暂无频道知识。</li>}
                      {knowledge.map((k) => (
                        <li key={k.id}>
                          <div className="channel-knowledge-main">
                            <strong>{k.title}</strong>
                            <span className="channel-knowledge-badges">
                              <span className={`authority-badge authority-${k.authority}`}>
                                {AUTHORITY_LABEL[k.authority]}
                              </span>
                              <small className="muted">
                                {KNOWLEDGE_KIND_LABEL[k.kind] ?? k.kind} ·
                                {KNOWLEDGE_STATUS_LABEL[k.status] ?? k.status} ·
                                完整度 {Math.round(k.completeness * 100)}%
                                {k.expires_at ? ` · 过期 ${k.expires_at.slice(0, 10)}` : ""}
                                {k.is_expired ? " · 已过期（不进入上下文）" : ""}
                                {k.review_at ? ` · 复核 ${k.review_at.slice(0, 10)}` : ""}
                                {k.status === "approved"
                                  ? ` · 命中 ${k.hit_count ?? 0} 次${k.last_hit_at ? `（最近命中 ${k.last_hit_at.slice(0, 10)}）` : ""}`
                                  : ""}
                                {k.conflicts.length > 0 ? ` · 冲突 ${k.conflicts.length} 条` : ""}
                              </small>
                            </span>
                            <div className="channel-knowledge-tldr">{k.tldr}</div>
                            <details>
                              <summary>查看完整知识卡（字段 + 正文）</summary>
                              <KnowledgeFieldList kind={k.kind} fields={k.fields} />
                              <pre style={{ whiteSpace: "pre-wrap" }}>{k.body_md}</pre>
                            </details>
                          </div>
                          <span className="channel-knowledge-actions">
                            {k.status === "proposed" && (
                              <>
                                <button type="button" className="small" onClick={() => approveCard(k)} disabled={busy}>批准</button>
                                <button type="button" className="small danger" onClick={() => rejectCard(k)} disabled={busy}>拒绝</button>
                              </>
                            )}
                            {k.conflicts.length > 0 && (
                              <button type="button" className="small"
                                onClick={() => resolveConflicts(k)} disabled={busy}>
                                冲突已裁决
                              </button>
                            )}
                            <button type="button" className="small danger" onClick={() => deleteCard(k)} disabled={busy}>删除</button>
                          </span>
                        </li>
                      ))}
                    </ul>
                  </>
                )}

                {tab === "assets" && (
                  <>
                    <h3>频道资产</h3>
                    <div className="channel-stats">
                      <div className="channel-stat"><span>执行 repo</span><strong>{selectedChannel.repo || "未绑定"}</strong></div>
                      <div className="channel-stat"><span>知识 repo</span><strong>{selectedChannel.knowledge_repo || "未绑定"}</strong></div>
                      <div className="channel-stat"><span>任务</span><strong>{tasks.length}</strong><small>{archivedCount} 个已归档</small></div>
                      <div className="channel-stat"><span>知识卡</span><strong>{knowledge.length}</strong><small>{knowledge.filter((k) => k.status === "approved").length} 个已批准</small></div>
                    </div>
                  </>
                )}

                {tab === "participants" && (
                  <>
                    <h3>参与角色</h3>
                    <p className="muted">仅作自动分配偏好与展示，不是权限；Cindy/claim 不受此限制。</p>
                    <div className="toolbar">
                      <select value={roleSlug} onChange={(e) => setRoleSlug(e.target.value)}>
                        <option value="">选择角色</option>
                        {roles.map((r) => <option key={r.slug} value={r.slug}>{r.display_name || r.slug}</option>)}
                      </select>
                      <button type="button" onClick={addParticipant} disabled={busy || !roleSlug}>加入</button>
                    </div>
                    <ul className="roles-list">
                      {participants.length === 0 && <li className="muted">暂无参与角色。</li>}
                      {participants.map((p) => (
                        <li key={p.role_slug}>
                          <span>{p.role_slug}</span>
                          <button type="button" className="small danger"
                            onClick={() => removeParticipant(p.role_slug)} disabled={busy}>移除</button>
                        </li>
                      ))}
                    </ul>
                  </>
                )}

                {tab === "settings" && (
                  <>
                    <h3>设置</h3>
                    <p className="muted">删除频道会解绑任务（不删除任务），并删除频道知识与参与角色。</p>
                    <button type="button" className="danger" onClick={deleteChannel} disabled={busy}>删除频道</button>
                  </>
                )}
              </div>
            </>
          )}
        </div>
      </div>

      {newTaskOpen && selectedChannel && (
        <NewTaskModal
          roles={roles}
          channels={channels}
          defaultChannelId={selectedChannel.id}
          onClose={() => setNewTaskOpen(false)}
          onCreated={() => {
            setNewTaskOpen(false);
            if (selected) refreshDetail(selected);
            refreshChannels();
            selectTab("tasks");
          }}
        />
      )}

      {createOpen && (
        <div className="modal-overlay"
          onMouseDown={(e) => e.target === e.currentTarget && setCreateOpen(false)}>
          <div ref={createDialogRef} className="modal modal-flex" role="dialog"
            aria-modal="true" aria-label="新建频道" tabIndex={-1}>
            <div className="modal-head">
              <h2>新建频道</h2>
              <button className="modal-close" onClick={() => setCreateOpen(false)} aria-label="关闭">
                <Icon name="x" size={12} />
              </button>
            </div>
            <div className="modal-flex-body">
            <div className="channel-form-grid two-col">
              <label className="span-2">频道名
                <input autoFocus value={newName} onChange={(e) => setNewName(e.target.value)} />
              </label>
              <label>执行 repo
                <input value={newRepo} onChange={(e) => setNewRepo(e.target.value)}
                  placeholder="可选，频道默认/领域 repo" />
              </label>
              <label>知识 repo
                <input value={newKnowledgeRepo} onChange={(e) => setNewKnowledgeRepo(e.target.value)}
                  placeholder="可选，频道知识卡所属 repo" />
              </label>
              <label className="span-2">描述
                <textarea rows={2} value={newDescription}
                  onChange={(e) => setNewDescription(e.target.value)}
                  placeholder="这个频道负责什么、涉及哪些技术领域" />
              </label>
            </div>
            </div>
            <div className="modal-actions">
              <button onClick={() => setCreateOpen(false)} disabled={busy}>取消</button>
              <button className="primary" onClick={createChannel}
                disabled={busy || !newName.trim()}>创建频道</button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
