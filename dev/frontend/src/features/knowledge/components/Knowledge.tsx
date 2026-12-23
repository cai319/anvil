import { useCallback, useEffect, useMemo, useState } from "react";
import { useLiveRefresh } from "../../../shared/live/useLiveRefresh";
import {
  api, type Channel, type KnowledgeRepoProfile, type Lesson, type LessonHealth,
  type Proposal, type Role, type Task,
} from "../../../app/api";
import { queries } from "../../../app/queries";
import {
  countPendingProposals,
  knowledgeTabCountsFromStats,
  statsInputFrom,
  type KnowledgeTabCounts,
} from "../model/knowledgeSummary";
import {
  DEFAULT_LIST_LIMIT,
  DEFAULT_LIST_STEP,
  growWindowLimit,
  headWindow,
} from "../../../shared/data/listWindow";
import { PageHeader } from "../../../shared/ui/ui";
import { Icon } from "../../../shared/ui/Icon";
import { CompletionFlag } from "../../../shared/ui/CompletionFlag";
import { choiceDialog, confirmDialog } from "../../../shared/ui/dialogs";
import {
  KNOWLEDGE_CARD_FIELDS,
  KNOWLEDGE_QUALITY_FIELDS,
  qualityFieldLabel,
} from "../model/knowledgeCard";
import { formatDateTime } from "../../../shared/ui/time";
import { ChannelKnowledgeTab } from "./knowledge/ChannelKnowledgeTab";
import { TaskKnowledgeTab } from "./knowledge/TaskKnowledgeTab";
import { TopicKnowledgeTab } from "./knowledge/TopicKnowledgeTab";
import { RoleKnowledgeTab } from "./knowledge/RoleKnowledgeTab";
import { KnowledgeStatsTab } from "./knowledge/KnowledgeStatsTab";
import {
  LessonDetailModal,
  LessonSource,
  LessonTags,
  normalizeLesson,
} from "./knowledge/LessonDetail";

const LESSON_FORM_FIELDS = [
  ...KNOWLEDGE_QUALITY_FIELDS.map((field) => field.key),
  ...(KNOWLEDGE_CARD_FIELDS.insight || []).map((field) => field.key),
].filter((key, index, all) => key !== "exclusions" && all.indexOf(key) === index);
const LESSON_REQUIRED_FIELDS = [
  "use_when", "expected_effect", "evidence",
  "observation", "lesson", "applicability", "counterexamples",
];

function LessonProposeModal({
  title, tldr, content, tags, repo, repoOptions, fields, error, busy,
  onTitleChange, onTldrChange, onContentChange, onTagsChange, onRepoChange,
  onFieldChange, onClose, onSubmit,
}: {
  title: string;
  tldr: string;
  content: string;
  tags: string;
  repo: string;
  repoOptions: string[];
  fields: Record<string, string>;
  error: string | null;
  busy: boolean;
  onTitleChange: (value: string) => void;
  onTldrChange: (value: string) => void;
  onContentChange: (value: string) => void;
  onTagsChange: (value: string) => void;
  onRepoChange: (value: string) => void;
  onFieldChange: (key: string, value: string) => void;
  onClose: () => void;
  onSubmit: () => void;
}) {
  const complete = Boolean(title.trim() && tldr.trim() && content.trim()
    && LESSON_REQUIRED_FIELDS.every((key) => String(fields[key] || "").trim()));
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, onClose]);

  return (
    <div
      className="modal-overlay"
      onMouseDown={(event) => event.target === event.currentTarget && !busy && onClose()}
    >
      <div
        className="modal lesson-propose modal-flex"
        role="dialog"
        aria-modal="true"
        aria-label="提议升格共享经验"
      >
        <div className="modal-head">
          <h2>提议升格共享经验</h2>
          <button className="modal-close" onClick={onClose} disabled={busy} aria-label="关闭">
            <Icon name="x" size={12} />
          </button>
        </div>

        <div className="modal-flex-body">
        <p className="muted">
          知识提交前的必须条款：标题、TLDR、正文、通用质量字段与 insight 类型字段必须完整；缺项会被服务端以“知识格式不合法”拒绝。
        </p>
        <label className="field">
          <span>标题（一句话结论）</span>
          <input
            value={title}
            onChange={(e) => onTitleChange(e.target.value)}
            maxLength={80}
            autoFocus
            placeholder="例如：先核对 OpenSSL 版本再判断漏洞"
          />
        </label>
        <label className="field">
          <span>TLDR（1–2 句）</span>
          <textarea
            value={tldr}
            onChange={(e) => onTldrChange(e.target.value)}
            rows={2}
            maxLength={200}
            placeholder="让人先读这一句就能判断是否相关…"
          />
        </label>
        <label className="field">
          <span>正文</span>
          <textarea
            value={content}
            onChange={(e) => onContentChange(e.target.value)}
            rows={4}
            maxLength={4000}
            placeholder="观察、证据、结论与执行方式…"
          />
        </label>
        <div className="knowledge-editor-fields">
          {LESSON_FORM_FIELDS.map((key) => (
            <label className="field" key={key}>
              <span>{qualityFieldLabel(key)}</span>
              <textarea
                rows={2}
                maxLength={2000}
                value={String(fields[key] || "")}
                onChange={(e) => onFieldChange(key, e.target.value)}
              />
            </label>
          ))}
        </div>
        <label className="field">
          <span>标签</span>
          <input
            value={tags}
            onChange={(e) => onTagsChange(e.target.value)}
            placeholder="逗号分隔，例如 anvil,reminder"
          />
        </label>
        <label className="field">
          <span>仓库</span>
          <select value={repo} onChange={(e) => onRepoChange(e.target.value)}>
            {(repoOptions.includes(repo) ? repoOptions : [repo, ...repoOptions]).map((option) => (
              <option key={option} value={option}>
                {option === "shared" ? "shared（全局）" : option}
              </option>
            ))}
          </select>
          <small>
            shared = 全角色、全仓库通用；选择具体仓库时，只对该仓库的任务生效。
          </small>
        </label>

        {error && <p className="error">{error}</p>}
        </div>

        <div className="modal-actions">
          <button type="button" onClick={onClose} disabled={busy}>取消</button>
          <button
            type="button"
            className="primary"
            onClick={onSubmit}
            disabled={!complete || busy}
          >
            {busy ? "提交中…" : "提交提议"}
          </button>
        </div>
      </div>
    </div>
  );
}

function LessonList({ lessons, roles, empty, dateKey, onOpen, onArchive, onRestore }: {
  lessons: Lesson[];
  roles: Role[];
  empty: string;
  dateKey: "created_at" | "approved_at";
  onOpen: (lesson: Lesson) => void;
  onArchive?: (lesson: Lesson) => void;
  onRestore?: (lesson: Lesson) => void;
}) {
  const [limit, setLimit] = useState(DEFAULT_LIST_LIMIT);
  if (lessons.length === 0) return <p className="muted">{empty}</p>;
  const page = headWindow(lessons, limit);
  return (
    <ul className="lesson-list">
      {page.visible.map((lesson) => (
        <li key={lesson.id} className="lesson-row-wrap">
          <button type="button" className="lesson-row" onClick={() => onOpen(lesson)}>
            <LessonSource lesson={lesson} roles={roles} />
            <span className="lesson-row-main">
              <span className="lesson-row-title-row">
                <span className="lesson-row-title">{lesson.title || lesson.content}</span>
                <CompletionFlag completion={lesson.completion} />
              </span>
              {lesson.tldr && lesson.tldr !== (lesson.title || lesson.content) && (
                <span className="lesson-row-tldr">{lesson.tldr}</span>
              )}
              <span className="lesson-row-meta">
                <LessonTags tags={lesson.tags} />
                <span>repo={lesson.repo || "shared"}</span>
                {lesson.lifecycle && lesson.lifecycle !== "active" && (
                  <span className="review-reason"
                    title={lesson.lifecycle_reason || undefined}>
                    {lesson.lifecycle === "archived" ? "已归档" : "已替代"}
                  </span>
                )}
                {lesson.status === "pending" && lesson.ready === false && (
                  <span className="review-reason">未达入库标准</span>
                )}
                {lesson.status === "pending" && lesson.ready === true
                  && !lesson.completion && (
                  <span className="chip">可入库</span>
                )}
                {lesson.status === "approved" && (
                  <span className="knowledge-record-hits"
                    title="最终注入 CIC / one-shot 上下文的次数（召回但未注入不计入）">
                    {lesson.hit_count ? `注入 ${lesson.hit_count} 次` : "未注入"}
                    {lesson.recall_count ? ` · 召回 ${lesson.recall_count} 次` : ""}
                    {lesson.last_hit_at ? ` · 最近注入 ${formatDateTime(lesson.last_hit_at)}` : ""}
                  </span>
                )}
              </span>
            </span>
            <span className="lesson-row-date">{formatDateTime(lesson[dateKey]) || "—"}</span>
            <span className="lesson-row-chevron" aria-hidden="true">
              <Icon name="chevron-right" size={14} />
            </span>
          </button>
          {onArchive && lesson.status === "approved"
            && (lesson.lifecycle || "active") === "active" && (
            <button
              type="button"
              className="lesson-row-delete"
              onClick={() => onArchive(lesson)}
              aria-label={`归档共享经验：${lesson.content.slice(0, 30)}`}
              title="归档（不再检索，历史保留，可恢复）"
            >
              <Icon name="archive" size={14} />
            </button>
          )}
          {onRestore && lesson.status === "approved"
            && lesson.lifecycle === "archived" && (
            <button
              type="button"
              className="lesson-row-delete"
              onClick={() => onRestore(lesson)}
              disabled={lesson.ready === false}
              aria-label={`恢复共享经验：${lesson.content.slice(0, 30)}`}
              title={lesson.ready === false
                ? "未达到入库标准：先补全字段再恢复"
                : "恢复为生效经验"}
            >
              <Icon name="restore" size={14} />
            </button>
          )}
        </li>
      ))}
      {page.hidden > 0 && (
        <li>
          <button type="button" className="small"
            onClick={() => setLimit(growWindowLimit(limit, lessons.length, DEFAULT_LIST_STEP))}>
            显示更多 {page.hidden} 条
          </button>
        </li>
      )}
    </ul>
  );
}

type Scope = "channel" | "task" | "topic" | "role" | "shared" | "proposals" | "stats";

const SCOPES: { key: Scope; label: string }[] = [
  { key: "channel", label: "频道知识" },
  { key: "task", label: "任务知识" },
  { key: "topic", label: "主题知识库" },
  { key: "role", label: "角色知识" },
  { key: "shared", label: "共享经验" },
  { key: "proposals", label: "演化提案" },
  { key: "stats", label: "效果评估" },
];

function ProposalSummary({ value }: { value: unknown }) {
  const obj = value && typeof value === "object" ? value as Record<string, unknown> : {};
  const edits: unknown[] = Array.isArray(obj.edits) ? obj.edits : [value];
  return <>
    {edits.map((edit, index) => {
      const item = edit && typeof edit === "object" ? edit as Record<string, unknown> : {};
      const text = [item.content_md, item.content, item.text, item.value, edit].find(v => typeof v === "string");
      const action = item.operator === "append_principle" ? "新增原则" : String(item.operator || "调整");
      return <div className="proposal-change" key={index}>
        <strong>{action} {String(item.target ?? "")}</strong>
        {typeof text === "string" && <p>{text}</p>}
        {item.tier === "human_approval" && <span className="muted">需要人工批准</span>}
      </div>;
    })}
    <details><summary>完整变更数据</summary><pre className="run-log">{JSON.stringify(value, null, 2)}</pre></details>
  </>;
}

export function Knowledge() {
  const [scope, setScope] = useState<Scope>("channel");
  // 页签徽标只依赖一次摘要请求；隐藏页签不再挂载，因此不会发请求或轮询。
  const [counts, setCounts] = useState<KnowledgeTabCounts>({
    channel: 0, task: 0, topic: 0, role: 0, shared: 0,
  });
  const [pending, setPending] = useState<Lesson[]>([]);
  const [approved, setApproved] = useState<Lesson[]>([]);
  const [lessonsLoaded, setLessonsLoaded] = useState(false);
  const [lessonHealth, setLessonHealth] = useState<LessonHealth | null>(null);
  const [lifecycleFilter, setLifecycleFilter] = useState<"" | "active" | "archived" | "superseded">("");
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [roles, setRoles] = useState<Role[]>([]);
  const [channels, setChannels] = useState<Channel[]>([]);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [catalogRepos, setCatalogRepos] = useState<KnowledgeRepoProfile[]>([]);
  const [lessonTitle, setLessonTitle] = useState("");
  const [lessonTldr, setLessonTldr] = useState("");
  const [content, setContent] = useState("");
  const [lessonFields, setLessonFields] = useState<Record<string, string>>({});
  const [tags, setTags] = useState("");
  const [repo, setRepo] = useState("shared");
  const [query, setQuery] = useState("");
  const [proposeOpen, setProposeOpen] = useState(false);
  const [proposing, setProposing] = useState(false);
  const [detail, setDetail] = useState<Lesson | null>(null);
  const [proposalLimit, setProposalLimit] = useState(DEFAULT_LIST_LIMIT);
  const [error, setError] = useState<string | null>(null);
  const [metaError, setMetaError] = useState<string | null>(null);

  // 页面外壳元数据：角色/任务/频道/知识仓库/提案。页签内容各自按需加载。
  const refreshMeta = useCallback(
    () => Promise.all([
      queries.roles(),
      queries.tasks(),
      queries.channels(),
      api.listKnowledgeRepos(),
      api.listProposals(),
    ])
      .then(([rs, taskRows, chans, catalog, props]) => {
        setRoles(rs);
        setTasks(taskRows);
        setChannels(chans);
        setCatalogRepos(catalog.repos ?? []);
        setProposals(props);
        setMetaError(null);
      })
      .catch((e) => {
        setMetaError(String(e));
        setError(String(e));
      }),
    [],
  );

  // 页签计数统一从一次摘要接口派生，避免通过挂载隐藏页签来统计。
  const refreshCounts = useCallback(
    () => api.getKnowledgeStats()
      .then((stats) => setCounts(knowledgeTabCountsFromStats(statsInputFrom(stats))))
      .catch(() => {}),
    [],
  );

  const refreshLessons = useCallback(
    () => Promise.all([
      api.listLessons("pending"),
      api.listLessons("approved", lifecycleFilter || undefined),
    ])
      .then(([p, a]) => {
        setPending(p.map(normalizeLesson));
        setApproved(a.map(normalizeLesson));
        setLessonsLoaded(true);
      })
      .catch((e) => setError(String(e))),
    [lifecycleFilter],
  );

  const refreshLessonHealth = useCallback(
    // 健康提示是辅助信息，加载失败不能影响经验列表。
    () => api.lessonHealth().then(setLessonHealth).catch(() => setLessonHealth(null)),
    [],
  );

  const refresh = useCallback(
    () => Promise.all([
      refreshMeta(),
      refreshCounts(),
      scope === "shared" ? refreshLessons() : Promise.resolve(),
      scope === "shared" ? refreshLessonHealth() : Promise.resolve(),
    ]),
    [refreshMeta, refreshCounts, refreshLessons, refreshLessonHealth, scope],
  );

  useEffect(() => { void refreshMeta(); void refreshCounts(); },
    [refreshMeta, refreshCounts]);
  useEffect(() => {
    if (scope === "shared") {
      void refreshLessons();
      void refreshLessonHealth();
    }
  }, [scope, refreshLessons, refreshLessonHealth]);

  useLiveRefresh(refresh, {
    topics: ["task", "proposal"],
    tickMinGapMs: 15_000,
    pollMs: 60_000,
    initial: false,
  });

  const repoOptions = useMemo(() => {
    const names = new Set<string>(["shared"]);
    for (const item of catalogRepos) if (item.repo) names.add(item.repo);
    for (const lesson of [...pending, ...approved]) if (lesson.repo) names.add(lesson.repo);
    for (const task of tasks) if (task.repo) names.add(task.repo);
    for (const channel of channels) if (channel.repo) names.add(channel.repo);
    return [...names].sort((x, y) => (
      x === "shared" ? -1 : y === "shared" ? 1 : x.localeCompare(y)
    ));
  }, [catalogRepos, pending, approved, tasks, channels]);

  const propose = async () => {
    if (!content.trim() || proposing) return;
    setProposing(true);
    setError(null);
    try {
      await api.proposeLesson(
        content.trim(),
        tags.split(",").map((t) => t.trim()).filter(Boolean),
        repo.trim() || "shared",
        {
          title: lessonTitle.trim(),
          tldr: lessonTldr.trim(),
          fields: Object.fromEntries(
            Object.entries(lessonFields)
              .filter(([, value]) => String(value || "").trim())
          ),
        },
      );
      setLessonTitle("");
      setLessonTldr("");
      setContent("");
      setLessonFields({});
      setTags("");
      setRepo("shared");
      setProposeOpen(false);
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setProposing(false);
    }
  };

  const openPropose = () => {
    setError(null);
    setLessonTitle("");
    setLessonTldr("");
    setContent("");
    setLessonFields({});
    setTags("");
    setRepo("shared");
    setProposeOpen(true);
  };

  const closePropose = () => {
    setProposeOpen(false);
    setError(null);
  };

  const act = async (fn: () => Promise<unknown>) => {
    try {
      await fn();
      await refresh();
    } catch (e) {
      setError(String(e));
    }
  };

  const openDetail = (lesson: Lesson) => {
    setError(null);
    setDetail(lesson);
  };

  const closeDetail = () => {
    setDetail(null);
    setError(null);
  };

  const actDetail = async (fn: () => Promise<unknown>) => {
    try {
      await fn();
      setDetail(null);
      setError(null);
      await refresh();
    } catch (e) {
      setError(String(e));
    }
  };

  const requestDetailCompletion = async () => {
    if (!detail) return { status: "already_complete" as const };
    try {
      const result = await api.requestLessonCompletion(detail.id);
      setDetail({ ...detail, completion: result.completion });
      await refresh();
      return result;
    } catch (e) {
      setError(String(e));
      throw e;
    }
  };

  // Detail and list rows share one archive/restore flow so the two entry points
  // cannot drift; actDetail already refreshes the page and closes any modal.
  const archiveLesson = (lesson: Lesson) => {
    void choiceDialog({
      title: "归档共享经验？",
      message: "归档后不再参与检索，但正文、来源与审批历史仍可查看，之后可以恢复。请选择归档原因。",
      choicesLabel: "归档原因",
      choices: [
        { label: "人工归档", value: "manual", hint: "不会自动恢复" },
        { label: "已过时（stale）", value: "stale", hint: "知识陈旧或被取代" },
      ],
      confirmLabel: "归档经验",
    }).then((reason) => {
      if (!reason) return;
      void actDetail(() => api.archiveLesson(lesson.id, reason as "manual" | "stale"));
    });
  };

  const restoreLesson = (lesson: Lesson) => {
    void confirmDialog({
      title: "恢复共享经验？",
      message: "恢复后该经验会重新进入检索与共享经验导出。",
      confirmLabel: "恢复经验",
    }).then((ok) => {
      if (ok) void actDetail(() => api.restoreLesson(lesson.id));
    });
  };

  const removeDetail = (lesson: Lesson) => {
    void confirmDialog({
      title: "删除共享经验？",
      message: "该条经验会被永久删除，其他角色将不再检索到它。",
      confirmLabel: "删除经验",
      danger: true,
    }).then((ok) => {
      if (ok) void actDetail(() => api.deleteLesson(lesson.id));
    });
  };

  const proposerLabel = (slug: string | null) => {
    if (!slug) return "未知来源";
    if (slug === "human") return "人类 human";
    const role = roles.find((r) => r.slug === slug);
    return `${role?.display_name ?? slug} ${slug}`;
  };
  const needle = query.trim().toLowerCase();
  const matchesQuery = (lesson: Lesson) => !needle || [
    lesson.content,
    proposerLabel(lesson.source_role),
    ...lesson.tags,
    ...lesson.tags.map((t) => `#${t}`),
    lesson.repo,
  ].join(" ").toLowerCase().includes(needle);
  const filteredPending = pending.filter(matchesQuery);
  const filteredApproved = approved.filter(matchesQuery);
  const sharedHealth = lessonHealth?.repos.find((item) => item.repo === "shared");
  const pendingProposals = countPendingProposals(proposals);
  const [proposalFilter, setProposalFilter] = useState("pending");
  const filteredProposals = proposals.filter(p => (p.status === "pending") === (proposalFilter === "pending"));
  const proposalPage = headWindow(filteredProposals, proposalLimit);

  const tabCount = (key: Scope): number | undefined => {
    if (key === "channel") return counts.channel;
    if (key === "task") return counts.task;
    if (key === "topic") return counts.topic;
    if (key === "role") return counts.role;
    if (key === "shared") return counts.shared;
    if (key === "proposals") return pendingProposals;
    return undefined;
  };

  return (
    <div className="knowledge-page">
      <PageHeader
        kicker="KNOWLEDGE"
        title="知识库"
        subtitle="频道 / 任务 / 主题知识库 / 角色 / 共享经验"
        actions={scope === "shared" ? (
          <button className="primary propose-btn" onClick={openPropose}>
            <Icon name="plus" size={14} /> 提议升格
          </button>
        ) : undefined}
      />
      {metaError && (
        <p className="error" role="alert">
          {metaError}{" "}
          <button
            type="button"
            className="small"
            onClick={() => {
              setMetaError(null);
              void refreshMeta();
              void refreshCounts();
            }}
          >
            重试
          </button>
        </p>
      )}
      {error && !metaError && <p className="error">{error}</p>}

      <div className="tabs knowledge-tabs">
        {SCOPES.map((item) => {
          const count = tabCount(item.key);
          return (
            <button
              key={item.key}
              className={scope === item.key ? "active" : ""}
              onClick={() => setScope(item.key)}
            >
              {item.label}
              {count !== undefined && count > 0 && (
                <span className="tab-count">{count}</span>
              )}
            </button>
          );
        })}
      </div>

      <div className="knowledge-scope-body">
        {scope === "channel" && <ChannelKnowledgeTab channels={channels} />}
        {scope === "task" && <TaskKnowledgeTab channels={channels} />}
        {scope === "topic" && <TopicKnowledgeTab channels={channels} />}
        {scope === "role" && <RoleKnowledgeTab roles={roles} />}
        {scope === "shared" && (
          <div>
            {lessonHealth && lessonHealth.repos.length > 0 && (
              <div className="knowledge-health-summary">
                {lessonHealth.repos.map((item) => (
                  <span key={item.repo} className="knowledge-health-item">
                    <span className="mono">repo={item.repo}</span>
                    <span>生效 {item.active}</span>
                    <span>归档 {item.archived}</span>
                    <span>替代 {item.superseded}</span>
                    <span>可注入 {item.ready}</span>
                    {item.over_threshold && (
                      <span className="review-reason">
                        达软阈值 {item.ready}/{lessonHealth.soft_cap}
                      </span>
                    )}
                  </span>
                ))}
              </div>
            )}
            {sharedHealth?.over_threshold && (
              <p className="muted knowledge-scope-note">
                共享经验已达软阈值 {sharedHealth.ready}/{lessonHealth?.soft_cap ?? "—"}，建议复审已批准经验；不影响继续审批。
              </p>
            )}
            <div className="knowledge-scope-toolbar">
              <input
                type="search"
                className="knowledge-search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜索内容或提议人（角色名 / slug）"
                aria-label="搜索共享经验"
              />
              <select
                value={lifecycleFilter}
                onChange={(e) => setLifecycleFilter(
                  e.target.value as "" | "active" | "archived" | "superseded")}
                aria-label="按生命周期筛选已批准经验"
                title="按生命周期筛选已批准经验"
              >
                <option value="">全部生命周期</option>
                <option value="active">生效中</option>
                <option value="archived">已归档</option>
                <option value="superseded">已被替代</option>
              </select>
              {query && (
                <button type="button" className="small" onClick={() => setQuery("")}>清除</button>
              )}
              <span className="muted knowledge-scope-count">
                待审批 {pending.length} · 已批准 {approved.length}
              </span>
            </div>
            {lessonsLoaded ? (
              <>
                <h3 className="knowledge-list-title">
                  待审批 {pending.length}
                  {needle && ` · 匹配 ${filteredPending.length}`}
                </h3>
                <LessonList
                  lessons={filteredPending}
                  roles={roles}
                  empty={needle ? "没有匹配的待审经验。" : "没有待审经验。"}
                  dateKey="created_at"
                  onOpen={openDetail}
                />
                <h3 className="knowledge-list-title">
                  已批准 {approved.length}
                  {needle && ` · 匹配 ${filteredApproved.length}`}
                </h3>
                <LessonList
                  lessons={filteredApproved}
                  roles={roles}
                  empty={needle ? "没有匹配的已批准经验。" : "暂无已批准经验。"}
                  dateKey="approved_at"
                  onOpen={openDetail}
                  onArchive={archiveLesson}
                  onRestore={restoreLesson}
                />
              </>
            ) : (
              <p className="muted">加载中…</p>
            )}
          </div>
        )}
        {scope === "proposals" && (
          <div>
            <div className="knowledge-scope-toolbar">
              <span className="muted">
                在这里跨角色审核经验转化出的行为调整。批准后应用到对应角色，已回滚的变更仅供查阅。
              </span>
            </div>
            <div className="tabs">
              <button className={proposalFilter === "pending" ? "active" : ""} aria-pressed={proposalFilter === "pending"}
                onClick={() => setProposalFilter("pending")}>待审核 {pendingProposals}</button>
              <button className={proposalFilter === "history" ? "active" : ""} aria-pressed={proposalFilter === "history"}
                onClick={() => setProposalFilter("history")}>处理历史 {proposals.length - pendingProposals}</button>
            </div>
            <ul className="drafts proposal-list">
              {!filteredProposals.length && <li className="muted">{proposalFilter === "pending" ? "暂无待审核的角色变更" : "暂无处理记录"}</li>}
              {proposalPage.visible.map((p) => (
                <li key={p.id}>
                  <strong>{p.role_slug}</strong> · <span className="mono">{p.field}</span>{" "}
                  <span className={`status status-${p.status === "pending" ? "in_review" : p.status === "approved" ? "done" : "closed"}`}>
                    {({ pending: "待审核", approved: "已批准", rolled_back: "已回滚", rejected: "已拒绝", applied: "已应用" } as Record<string, string>)[p.status] ?? p.status}
                  </span>
                  <ProposalSummary value={p.proposed} />
                  {p.rationale && <div className="muted">依据：{p.rationale}</div>}
                  {p.risk && <div className="muted">风险：{p.risk}</div>}
                  {p.status === "pending" && (
                    <div className="card-actions">
                      <button onClick={() => act(() => api.approveProposal(p.id))}>批准并应用</button>
                      <button className="danger" onClick={() => act(() => api.rejectProposal(p.id))}>拒绝</button>
                    </div>
                  )}
                </li>
              ))}
              {proposalPage.hidden > 0 && (
                <li>
                  <button type="button" className="small"
                    onClick={() => setProposalLimit(growWindowLimit(
                      proposalLimit, filteredProposals.length, DEFAULT_LIST_STEP))}>
                    显示更多 {proposalPage.hidden} 条
                  </button>
                </li>
              )}
            </ul>
          </div>
        )}
        {scope === "stats" && <KnowledgeStatsTab />}
      </div>

      {detail && (
        <LessonDetailModal
          lesson={detail}
          roles={roles}
          error={error}
          onClose={closeDetail}
          onApprove={(replacesLessonId) =>
            actDetail(() => api.approveLesson(detail.id, replacesLessonId))}
          onKeepInSourceRepo={
            detail.source_repo && detail.source_repo !== (detail.repo || "shared")
              ? () => actDetail(async () => {
                await api.updateLesson(detail.id, { repo: detail.source_repo! });
                await api.approveLesson(detail.id);
              })
              : undefined
          }
          onReject={() => actDetail(() => api.rejectLesson(detail.id))}
          onDelete={() => removeDetail(detail)}
          onArchive={() => archiveLesson(detail)}
          onRestore={() => restoreLesson(detail)}
          onRequestCompletion={requestDetailCompletion}
        />
      )}

      {proposeOpen && (
        <LessonProposeModal
          title={lessonTitle}
          tldr={lessonTldr}
          content={content}
          tags={tags}
          repo={repo}
          repoOptions={repoOptions}
          fields={lessonFields}
          error={error}
          busy={proposing}
          onTitleChange={setLessonTitle}
          onTldrChange={setLessonTldr}
          onContentChange={setContent}
          onTagsChange={setTags}
          onRepoChange={setRepo}
          onFieldChange={(key, value) => setLessonFields((prev) => ({ ...prev, [key]: value }))}
          onClose={closePropose}
          onSubmit={() => { void propose(); }}
        />
      )}
    </div>
  );
}
