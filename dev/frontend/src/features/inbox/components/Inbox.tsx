import { api, type InboxItem } from "../../../app/api";
import { avatarColor } from "../../../shared/ui/avatarColor";
import { PageHeader } from "../../../shared/ui/ui";
import { formatDateTime, formatRelative } from "../../../shared/ui/time";
import { taskTabHref } from "../../../shared/domain/taskTab";
import { useInboxController } from "../hooks/useInboxController";
import {
  INBOX_BUCKETS,
  INBOX_KIND_META,
  findingBoardCardView,
  hasExtraDetail,
  primaryTextOf,
  relatedTaskLabelOf,
  scopeLabelOf,
  secondaryOf,
  signalsOf,
  taskKeyOf,
  taskLabelOf,
  taskTitleOf,
  type InboxEntry,
} from "../model/inboxLayout";
import { GateReviewDrawer } from "../../tasks/components/GateReviewDrawer";
import {
  LessonDetailModal,
} from "../../knowledge/components/knowledge/LessonDetail";
import { InboxItemActions } from "./InboxItemActions";
import { InboxItemDetail } from "./InboxItemDetail";

/** Inbox（信息架构重构）：四类人机决策点统一入口，action card 式就地操作。 */
export function Inbox() {
  const model = useInboxController();
  const {
    roles, busy, bucket, setBucket, expandedId, setExpandedId,
    reviewTarget, setReviewTarget, lessonDetail, setLessonDetail,
    counts, sections, inboxPhase, actionableCount, now,
    error, actionError, loadError, lessonsError, rolesError, notice, boardBlock,
    act, refresh, approveDraftItem, rejectDraftItem, openLesson,
    requestLessonCompletion,
  } = model;

  const taskAccent = (it: InboxItem): string => {
    const key = taskKeyOf(it);
    return key ? avatarColor(key) : "#8b8496";
  };

  const renderRow = (it: InboxItem, grouped: boolean) => {
    const expandable = hasExtraDetail(it);
    const expanded = expandedId === it.id && expandable;
    const signals = signalsOf(it, now);
    const taskLabel = taskLabelOf(it);
    const taskTitle = taskTitleOf(it);
    const relatedTask = relatedTaskLabelOf(it);
    const secondary = secondaryOf(it);
    const boardView = findingBoardCardView(it);
    const hasTask = taskKeyOf(it) !== null;
    const actorTone = it.actor_kind === "system"
      ? "#8b8496"
      : avatarColor(it.actor || "human");
    return (
      <div key={it.id}
        className={`inbox-row ${grouped ? "is-grouped" : "is-solo"} inbox-kind-${it.kind}${expanded ? " is-expanded" : ""}`}>
        <div className="inbox-row-line1">
          <span className="badge inbox-kind-badge inbox-row-kind">
            {it.id.startsWith("step_failure:") ? "步骤失败" : INBOX_KIND_META[it.kind].label}
          </span>
          <strong className="inbox-row-title" title={it.title}>
            {primaryTextOf(it)}
          </strong>
          {signals.map((signal) => (
            <span key={signal.label} className={`inbox-signal is-${signal.tone}`}
              title={signal.title}>
              {signal.label}
            </span>
          ))}
          <time className="inbox-row-time mono" dateTime={it.created_at}
            title={formatDateTime(it.created_at)}>
            {formatRelative(it.created_at, now)}
          </time>
          {expandable && (
            <button type="button" className="inbox-expand"
              aria-expanded={expanded}
              onClick={() => setExpandedId(expanded ? null : it.id)}>
              {expanded ? "收起" : "展开"}
            </button>
          )}
        </div>
        <div className="inbox-row-line2">
          {it.actor && (
            <span className="inbox-actor">
              <i className="inbox-actor-dot" style={{ background: actorTone }} />
              {it.actor}
            </span>
          )}
          {!grouped && taskLabel && (
            <span className="inbox-task-chip"
              title={taskTitle ? `任务：${taskTitle}` : "任务"}>
              <i className="inbox-task-dot" style={{ background: taskAccent(it) }} />
              <span className="inbox-task-chip-label">任务</span>
              <span className="inbox-task-chip-name">{taskLabel}</span>
            </span>
          )}
          {!grouped && !taskLabel && !hasTask && (
            relatedTask ? (
              <span className="inbox-task-chip is-related"
                title={it.meta?.related_task_deleted
                  ? `关联任务（已删除）：${relatedTask}`
                  : `关联任务：${relatedTask}`}>
                <i className="inbox-task-dot"
                  style={{ background: avatarColor(it.meta?.related_task_id || relatedTask) }} />
                <span className="inbox-task-chip-label">关联任务</span>
                <span className="inbox-task-chip-name">{relatedTask}</span>
                {it.meta?.related_task_deleted && (
                  <span className="inbox-task-chip-deleted">已删除</span>
                )}
              </span>
            ) : (
              <span className="inbox-task-chip is-global"
                title="未关联任务；这是运行时/角色/知识库级事项">
                {scopeLabelOf(it)}
              </span>
            )
          )}
          {secondary && (
            <span className="inbox-row-secondary" title={secondary}>{secondary}</span>
          )}
          <div className="card-actions inbox-row-actions">
            <InboxItemActions
              item={it}
              disabled={busy}
              act={act}
              approveDraftItem={approveDraftItem}
              rejectDraftItem={rejectDraftItem}
              openLesson={openLesson}
              setReviewTarget={setReviewTarget}
            />
          </div>
        </div>
        {boardView?.summary && (
          <p className="inbox-row-board-summary">
            <span className="inbox-meta-chip">最终汇总</span> {boardView.summary}
          </p>
        )}
        {expanded && <InboxItemDetail item={it} />}
      </div>
    );
  };

  const renderEntry = (entry: InboxEntry) => {
    if (entry.type === "row") return renderRow(entry.item, false);
    const newest = entry.items[0];
    return (
      <details className="inbox-group" open key={entry.taskKey}>
        <summary className="inbox-group-head">
          <i className="inbox-group-dot" style={{ background: avatarColor(entry.taskKey) }} />
          <span className="inbox-group-title" title={entry.title}>{entry.title}</span>
          <span className="inbox-group-count">{entry.items.length} 条</span>
          <span className="inbox-group-time mono">
            {formatRelative(newest.created_at, now)}
          </span>
          <svg className="inbox-group-chev" viewBox="0 0 24 24" fill="none"
            stroke="currentColor" strokeWidth="2" aria-hidden="true">
            <polyline points="6 9 12 15 18 9" />
          </svg>
        </summary>
        {entry.items.map((it) => renderRow(it, true))}
      </details>
    );
  };

  return (
    <div className="session inbox-page">
      <PageHeader
        kicker="INBOX"
        title={<>
          收件箱 · 待我处理 {actionableCount > 0 && (
            <span className="badge badge-in_progress">{actionableCount}</span>
          )}
        </>}
      />

      {loadError && (
        <p className="error">
          {loadError}{" "}
          <button type="button" className="small" onClick={() => { void refresh(); }}>
            重试
          </button>
        </p>
      )}
      {actionError && <p className="error">{actionError}</p>}
      {lessonsError && (
        <p className="error">
          经验待办加载失败：{lessonsError}{" "}
          <button type="button" className="small" onClick={() => { void refresh(); }}>
            重试
          </button>
        </p>
      )}
      {rolesError && <p className="error">角色列表加载失败：{rolesError}</p>}
      {error && error !== loadError && error !== actionError && (
        <p className="error">{error}</p>
      )}
      {notice && <p className="inbox-notice">{notice}</p>}
      {boardBlock && (
        <p className="inbox-notice">
          该任务的问题板尚未就绪，请
          <a href={taskTabHref(boardBlock, "findings")}>打开问题板</a>
          查看待确认的 finding 或审查者结单状态（无审查者且全部已确认时可在问题板人工完成结单），就绪后再通过。
        </p>
      )}

      <div className="tabs tabs-scroll inbox-filters" role="tablist" aria-label="收件箱筛选">
        {INBOX_BUCKETS.map((item) => {
          const count = counts[item.key];
          return (
            <button key={item.key} role="tab" aria-selected={bucket === item.key}
              className={`tab ${bucket === item.key ? "active" : ""}`}
              onClick={() => setBucket(item.key)}>
              {item.label}{count > 0 ? <span className="tab-count">{count}</span> : null}
            </button>
          );
        })}
      </div>

      {inboxPhase === "loading" && <p className="muted">加载中…</p>}
      {inboxPhase === "empty" && <p className="muted">没有待处理的事项 —— 所有 agent 各自运转中。</p>}

      <div className="inbox-stream">
        {sections.map((section) => (
          <section className="inbox-section" key={section.key}>
            <h2 className="inbox-section-head">
              <span>{section.label}</span>
              <span className="inbox-section-count">{section.count} 条</span>
            </h2>
            {section.entries.map(renderEntry)}
          </section>
        ))}
      </div>
      {reviewTarget && (
        <GateReviewDrawer
          wid={reviewTarget.wid}
          sid={reviewTarget.sid}
          taskId={reviewTarget.taskId}
          onClose={() => setReviewTarget(null)}
          onDone={() => { setReviewTarget(null); void refresh(); }}
        />
      )}
      {lessonDetail && (
        <LessonDetailModal
          lesson={lessonDetail}
          roles={roles}
          error={error}
          onClose={() => setLessonDetail(null)}
          onApprove={(replacesLessonId) => {
            void act(`lesson:${lessonDetail.id}`, async () => {
              await api.approveLesson(lessonDetail.id, replacesLessonId);
              setLessonDetail(null);
            });
          }}
          onKeepInSourceRepo={
            lessonDetail.source_repo
              && lessonDetail.source_repo !== (lessonDetail.repo || "shared")
              ? () => {
                void act(`lesson:${lessonDetail.id}`, async () => {
                  await api.updateLesson(
                    lessonDetail.id, { repo: lessonDetail.source_repo! });
                  await api.approveLesson(lessonDetail.id);
                  setLessonDetail(null);
                });
              }
              : undefined
          }
          onReject={() => {
            void act(`lesson:${lessonDetail.id}`, async () => {
              await api.rejectLesson(lessonDetail.id);
              setLessonDetail(null);
            });
          }}
          onDelete={() => setLessonDetail(null)}
          onRequestCompletion={requestLessonCompletion}
        />
      )}
    </div>
  );
}
