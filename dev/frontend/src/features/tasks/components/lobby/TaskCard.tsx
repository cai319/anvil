import {
  memo,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type DragEvent,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import type {
  Role,
  RoleRuntimeStatus,
  TaskListItem,
  TaskRoleState,
  TaskRoleStatusSummary,
} from "../../../../app/api";
import type { RunStatus } from "../../../../generated/statusVocabulary";
import { RoleAvatar } from "../../../../shared/ui/RoleAvatar";
import { Icon } from "../../../../shared/ui/Icon";
import { copyText } from "../../../../shared/ui/clipboard";
import { roleStatusFromServer, taskRoleState } from "../../../../shared/domain/roleStatus";
import { TASK_STATUS_META } from "../../../../shared/domain/statusPresentation";
import { formatDateTime } from "../../../../shared/ui/time";
import {
  cardPrimaryAction,
  cardSignal,
  compactAge,
  visibleCardTags,
  type CardAction,
  type CardSignal,
} from "./lobbyBoard";

export interface LobbyCardContext {
  roleBySlug: Map<string, Role>;
  runtimeByRole: Map<string, RoleRuntimeStatus>;
  relatedTaskIds: string[];
  summary?: TaskRoleStatusSummary;
  runStatusByTaskRole: Map<string, { status: RunStatus; started: string }>;
  serverStates?: Record<string, TaskRoleState>;
  now: number;
  channelLabel: string;
}

type CardActionId = "start" | "submit" | "approve" | "reject";

interface TaskCardProps {
  task: TaskListItem;
  context: LobbyCardContext;
  busy: boolean;
  draggable: boolean;
  selected?: boolean;
  onPreview?: (id: string) => void;
  onAction: (task: TaskListItem, action: CardActionId) => void;
  onDragStart: () => void;
  onDragEnd: () => void;
}

interface PopoverState {
  left: number;
  top: number;
  above: boolean;
  ready: boolean;
}

export function taskAssignees(task: TaskListItem) {
  return task.assignees?.length
    ? task.assignees
    : task.assignee
      ? [task.assignee]
      : [];
}

export function TaskRoleAvatar({
  task,
  slug,
  context,
}: {
  task: TaskListItem;
  slug: string;
  context: LobbyCardContext;
}) {
  const role = context.roleBySlug.get(slug);
  const runtime = context.runtimeByRole.get(slug);
  const serverState = context.serverStates?.[slug];
  const state = serverState
    ? roleStatusFromServer({ ...serverState, currentStepId: runtime?.current_step_id })
    : taskRoleState({
        task,
        role: slug,
        runtime,
        relatedTaskIds: context.relatedTaskIds,
        workflow: context.summary?.workflow,
        runStatus: context.summary?.run_statuses?.[slug]?.status
          ?? context.runStatusByTaskRole.get(`${task.id}:${slug}`)?.status,
      });
  const name = role?.display_name ?? slug;
  return (
    <RoleAvatar
      slug={slug}
      name={name}
      avatar={role?.avatar}
      color={role?.avatar_color}
      size={28}
      tone={state.tone}
      label={`${name} · ${state.label} · ${state.detail}`}
    />
  );
}

function renderSignal(signal: CardSignal): ReactNode {
  if (signal.kind === "waiting") {
    return (
      <span className="badge review-flag awaiting-human-flag" title={signal.label}>
        <Icon name="clock" size={11} />{signal.label}
      </span>
    );
  }
  if (signal.kind === "review") {
    return (
      <span className="badge review-flag" title="进入收件箱做任务级评审">
        <Icon name="clock" size={11} />{signal.label}
      </span>
    );
  }
  if (signal.kind === "failed") {
    return (
      <span className="badge badge-failed" title={signal.label}>
        <Icon name="alert" size={11} />{signal.label}
      </span>
    );
  }
  if (signal.kind === "done") {
    return (
      <span className="card-signal-pill is-done">
        <Icon name="check" size={11} />{signal.label}
      </span>
    );
  }
  if (signal.kind === "closed") {
    return (
      <span className="card-signal-pill is-closed">
        <Icon name="minus" size={11} />{signal.label}
      </span>
    );
  }
  if (signal.kind === "progress") {
    return <span className="card-signal-pill is-progress">{signal.label}</span>;
  }
  if (signal.kind === "running") {
    return <span className="card-signal-pill is-running">{signal.label}</span>;
  }
  const icon = signal.kind === "planning"
    ? <Icon name={signal.label.includes("简报") ? "alert" : "pencil"} size={10} />
    : null;
  return <span className="card-signal-pill">{icon}{signal.label}</span>;
}

function renderAction(
  action: CardAction,
  task: TaskListItem,
  busy: boolean,
  onAction: (task: TaskListItem, action: CardActionId) => void,
): ReactNode {
  switch (action.kind) {
    case "review":
      return (
        <>
          <button
            type="button"
            className="small danger"
            disabled={busy}
            onClick={() => onAction(task, "reject")}
          >驳回</button>
          <button
            type="button"
            className="small primary"
            disabled={busy}
            onClick={() => onAction(task, "approve")}
          >通过</button>
        </>
      );
    case "submit":
      return (
        <button
          type="button"
          className="small"
          disabled={busy}
          onClick={() => onAction(task, "submit")}
        >提交评审</button>
      );
    case "start":
      return (
        <button
          type="button"
          className="small primary"
          disabled={busy}
          title={action.hint}
          onClick={() => onAction(task, "start")}
        >{action.label}</button>
      );
    case "confirm":
      return <a className="small button-like" href={action.href} draggable={false}>去确认</a>;
    case "confirm-brief":
      return (
        <a
          className="small button-like"
          href={action.href}
          draggable={false}
          title={action.hint}
        >去确认简报</a>
      );
    case "waiting":
      return <button type="button" className="small" disabled title={action.hint}>{action.label}</button>;
    case "open":
      return <a className="small button-like" href={action.href} draggable={false}>打开</a>;
    default:
      return null;
  }
}

function TaskCardImpl({
  task,
  context,
  busy,
  draggable,
  selected,
  onPreview,
  onAction,
  onDragStart,
  onDragEnd,
}: TaskCardProps) {
  const titleRef = useRef<HTMLElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  const [popover, setPopover] = useState<PopoverState | null>(null);
  const [copied, setCopied] = useState(false);

  const action = cardPrimaryAction(task);
  const signal = cardSignal(task, context.summary);
  const tags = visibleCardTags(task, context.channelLabel);
  const assignees = taskAssignees(task);
  const updatedAge = compactAge(task.updated_at, context.now) ?? "";
  const extraTagNames = (task.tags ?? []).slice(tags.tags.length);

  const closePopover = () => setPopover(null);

  const showPopover = () => {
    const el = titleRef.current;
    if (!el) return;
    // 只有真正被省略的标题才弹层，短标题保持安静。
    if (el.scrollWidth <= el.clientWidth + 1) return;
    const rect = el.getBoundingClientRect();
    const maxWidth = Math.min(420, window.innerWidth - 16);
    const left = Math.min(
      Math.max(8, rect.left),
      Math.max(8, window.innerWidth - maxWidth - 8),
    );
    setPopover({ left, top: rect.bottom + 6, above: false, ready: false });
  };

  const onTitleEnter = () => {
    const canHover = typeof window.matchMedia !== "function"
      || window.matchMedia("(hover: hover) and (pointer: fine)").matches;
    if (canHover) showPopover();
  };

  // 先隐藏渲染测量实际高度，再决定向上还是向下，避免固定阈值把多行标题算错。
  useLayoutEffect(() => {
    if (!popover || popover.ready) return;
    const el = popoverRef.current;
    const anchor = titleRef.current;
    if (!el || !anchor) return;
    const height = el.getBoundingClientRect().height;
    const rect = anchor.getBoundingClientRect();
    const above = rect.bottom + 6 + height > window.innerHeight - 8;
    setPopover({
      ...popover,
      above,
      top: above ? rect.top - 6 : rect.bottom + 6,
      ready: true,
    });
  }, [popover]);

  useEffect(() => {
    if (!popover) return undefined;
    const close = () => setPopover(null);
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") close();
    };
    // focus 触发时浏览器可能先把元素滚入视口；延迟一帧再监听 scroll。
    const timer = window.setTimeout(() => {
      window.addEventListener("scroll", close, true);
      window.addEventListener("resize", close);
    }, 0);
    window.addEventListener("keydown", onKey);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("scroll", close, true);
      window.removeEventListener("resize", close);
      window.removeEventListener("keydown", onKey);
    };
  }, [popover]);

  useEffect(() => {
    if (!copied) return undefined;
    const timer = window.setTimeout(() => setCopied(false), 1500);
    return () => window.clearTimeout(timer);
  }, [copied]);

  const handleCopy = async () => {
    const ok = await copyText(`${window.location.origin}/tasks/${task.id}`);
    if (ok) setCopied(true);
  };

  const handleDragStart = (event: DragEvent<HTMLElement>) => {
    // 卡片主体（标题/头像/标签）仍可拖拽；只阻止从底部的按钮、菜单和链接开始拖。
    if ((event.target as HTMLElement).closest("button,summary,.card-footer")) {
      event.preventDefault();
      return;
    }
    closePopover();
    onDragStart();
  };

  return (
    <article
      className={`card task-card${draggable ? "" : " card-static"}`}
      data-selected={selected || undefined}
      draggable={draggable}
      onDragStart={handleDragStart}
      onDragEnd={onDragEnd}
    >
      <a
        className="card-link"
        href={`/tasks/${task.id}`}
        draggable={false}
        onFocus={showPopover}
        onBlur={closePopover}
      >
        <strong
          ref={titleRef}
          className="card-title"
          onMouseEnter={onTitleEnter}
          onMouseLeave={closePopover}
        >{task.title}</strong>

        <div className="card-meta">
          {assignees.length > 0 ? (
            <span className="card-roles">
              {assignees.map((slug) => (
                <TaskRoleAvatar key={slug} task={task} slug={slug} context={context} />
              ))}
            </span>
          ) : (
            <span className="tiny muted">未指派</span>
          )}
          <time
            dateTime={task.updated_at}
            title={`${formatDateTime(task.updated_at)} · ${task.id}`}
          >{updatedAge} 更新</time>
        </div>

        <div className="card-tags" title={
          task.tags?.length
            ? `标签：${task.tags.map((tag) => `#${tag}`).join(" ")}`
            : "所属频道"
        }>
          <span className="card-tag channel" title="所属频道"># {tags.channel}</span>
          {tags.tags.map((tag) => (
            <span className="card-tag" key={tag}>#{tag}</span>
          ))}
          {tags.extra > 0 && (
            <span
              className="card-tag card-tag-more"
              aria-label={`另外 ${tags.extra} 个标签：${extraTagNames.join("、")}`}
            >+{tags.extra}</span>
          )}
        </div>

        <div className="card-signal">{renderSignal(signal)}</div>
      </a>

      <footer className="card-footer">
        <div className="card-actions">
          {onPreview && <button type="button" className="small board-preview" aria-pressed={selected}
            aria-label={"预览 " + task.title} onClick={() => onPreview(task.id)}>预览</button>}
          {renderAction(action, task, busy, onAction)}
        </div>
        <details className="card-more">
          <summary className="card-more-toggle" aria-label="更多操作" title="更多操作">
            <Icon name="more-horizontal" size={13} />
          </summary>
          <div className="card-more-menu">
            <a href={`/tasks/${task.id}`} draggable={false}>打开任务详情</a>
            <button type="button" onClick={handleCopy}>
              {copied ? "已复制" : "复制任务链接"}
            </button>
            {(action.kind === "review" || action.kind === "confirm") && (
              <a href="/inbox" draggable={false}>打开收件箱</a>
            )}
          </div>
        </details>
      </footer>

      {popover && createPortal(
        <div
          ref={popoverRef}
          className={`hint-pop title-pop${popover.above ? " is-above" : ""}`}
          style={{
            left: popover.left,
            top: popover.top,
            visibility: popover.ready ? "visible" : "hidden",
          }}
          aria-hidden="true"
        >
          <div className="title-pop-text">{task.title}</div>
          <div className="title-pop-meta">
            # {context.channelLabel} · {TASK_STATUS_META[task.status].label}
          </div>
        </div>,
        document.body,
      )}
    </article>
  );
}

/** 列表行 memo：任务卡只在自身任务/上下文/忙碌状态变化时重渲染。 */
export const TaskCard = memo(TaskCardImpl);
