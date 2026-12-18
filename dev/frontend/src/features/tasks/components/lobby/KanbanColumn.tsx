import type { DragEvent, ReactNode } from "react";
import type { TaskListItem } from "../../../../app/api";
import type { TaskStatus } from "../../../../generated/statusVocabulary";
import { Icon } from "../../../../shared/ui/Icon";
import { headWindow } from "../../../../shared/data/listWindow";
import { TASK_STATUS_META } from "../../../../shared/domain/statusPresentation";
import type { ColumnMeta } from "./lobbyBoard";

interface KanbanColumnProps {
  status: TaskStatus;
  tasks: TaskListItem[];
  collapsed: boolean;
  meta: ColumnMeta;
  cardLimit: number;
  loading: boolean;
  onToggle: () => void;
  onShowMore: () => void;
  onDragEnterColumn: () => void;
  onDrop: () => void;
  renderCard: (task: TaskListItem) => ReactNode;
}

const COLUMN_TONE: Record<TaskStatus, "gray" | "orange" | "yellow" | "green"> = {
  todo: "gray",
  in_progress: "orange",
  in_review: "yellow",
  done: "green",
  closed: "gray",
};

export function KanbanColumn({
  status,
  tasks,
  collapsed,
  meta,
  cardLimit,
  loading,
  onToggle,
  onShowMore,
  onDragEnterColumn,
  onDrop,
  renderCard,
}: KanbanColumnProps) {
  const label = TASK_STATUS_META[status].label;
  const windowed = headWindow(tasks, cardLimit);
  const bodyId = `kanban-body-${status}`;
  const metaParts: string[] = [];
  if (meta.oldest) metaParts.push(`最久 ${meta.oldest}`);
  if (meta.needsHuman > 0) metaParts.push(`${meta.needsHuman} 待人工`);
  const metaText = metaParts.join(" · ");

  const ariaParts = [`${label}，${meta.count} 个任务`];
  if (meta.oldest) ariaParts.push(`最久 ${meta.oldest}`);
  if (meta.needsHuman > 0) ariaParts.push(`${meta.needsHuman} 个待人工`);
  ariaParts.push(collapsed ? "已折叠" : "已展开");
  const headerLabel = ariaParts.join("，");

  const onDragOver = (event: DragEvent<HTMLElement>) => {
    event.preventDefault();
  };
  const onDragEnter = () => {
    onDragEnterColumn();
  };
  const handleDrop = (event: DragEvent<HTMLElement>) => {
    event.preventDefault();
    onDrop();
  };

  return (
    <section
      className={`kanban-col${collapsed ? " is-collapsed" : ""}`}
      data-status={status}
      onDragOver={onDragOver}
      onDragEnter={onDragEnter}
      onDrop={handleDrop}
    >
      <h2 className="kanban-heading">
        <button
          type="button"
          className="kanban-head"
          aria-expanded={!collapsed}
          aria-controls={bodyId}
          aria-label={headerLabel}
          title={headerLabel}
          onClick={onToggle}
        >
          <span className={`kanban-tone ${COLUMN_TONE[status]}`} aria-hidden="true" />
          <span className="kanban-head-label">{label}</span>
          <span className="count">{meta.count}</span>
          <Icon
            name={collapsed ? "chevron-right" : "chevron-down"}
            size={13}
            className="kanban-chev"
          />
          {metaText && <span className="kanban-head-meta">{metaText}</span>}
        </button>
      </h2>

      <div className="kanban-body" id={bodyId} hidden={collapsed}>
        {!collapsed && (
          <>
            {windowed.visible.map(renderCard)}
            {windowed.hidden > 0 && (
              <button type="button" className="small kanban-more" onClick={onShowMore}>
                显示更多 {windowed.hidden} 张
              </button>
            )}
            {tasks.length === 0 && (
              <p className="muted kanban-empty">{loading ? "加载中…" : "暂无任务"}</p>
            )}
          </>
        )}
      </div>
    </section>
  );
}
