import { useEffect, useState } from "react";
import type { Lesson, Role } from "../../../../app/api";
import { lessonsApi } from "../../api/lessons";
import { RoleAvatar } from "../../../../shared/ui/RoleAvatar";
import {
  completionActionLabel,
  completionBlocked,
  completionLabel,
} from "../../model/knowledgeCard";
import { formatDateTime } from "../../../../shared/ui/time";
import { KnowledgeDetailModal } from "./KnowledgeDetail";

const LESSON_STATUS_LABEL: Record<Lesson["status"], string> = {
  pending: "待审批",
  approved: "已批准",
  rejected: "已拒绝",
};

const LESSON_LIFECYCLE_LABEL: Record<string, string> = {
  active: "生效中",
  archived: "已归档",
  superseded: "已被替代",
};

function canonicalLessonFields(fields?: Record<string, unknown> | null) {
  const out = { ...(fields || {}) };
  if (!String(out.counterexamples ?? "").trim() && out.exclusions) {
    out.counterexamples = out.exclusions;
  }
  delete out.exclusions;
  return out;
}

/** 兼容旧后端：早期 lesson 只有 content，没有 title/tldr/fields。 */
export function normalizeLesson(lesson: Lesson): Lesson {
  return {
    ...lesson,
    title: lesson.title || (lesson.content || "").split("\n")[0] || "",
    tldr: lesson.tldr || "",
    fields: canonicalLessonFields(lesson.fields),
    tags: lesson.tags || [],
    source_repo: lesson.source_repo ?? null,
    lifecycle: lesson.lifecycle || "active",
    lifecycle_reason: lesson.lifecycle_reason ?? null,
    superseded_by: lesson.superseded_by ?? null,
    archived_at: lesson.archived_at ?? null,
  };
}

export function LessonTags({ tags }: { tags: string[] }) {
  if (tags.length === 0) return <span className="muted">无标签</span>;
  return (
    <span className="lesson-tags">
      {tags.map((tag) => (
        <span className="inbox-meta-chip" key={tag}>#{tag}</span>
      ))}
    </span>
  );
}

/** 共享经验的提出者：角色头像；旧数据没有 source_role 时用中性占位头像。 */
export function LessonSource({ lesson, roles, showName = false }: {
  lesson: Lesson;
  roles: Role[];
  showName?: boolean;
}) {
  const slug = lesson.source_role;
  const role = slug ? roles.find((r) => r.slug === slug) : undefined;
  const human = slug === "human";
  const unknown = !slug;
  const name = unknown ? "未知来源" : human ? "人类" : (role?.display_name ?? slug);
  return (
    <span className="lesson-source">
      <RoleAvatar
        slug={unknown ? "unknown" : human ? "human" : slug}
        name={unknown ? "?" : name}
        avatar={unknown || human ? "initials" : role?.avatar}
        color={unknown ? "#8b8496" : human ? "#22d3ee" : role?.avatar_color}
        size={24}
        label={`提供者：${name}`}
      />
      {showName && <span className="lesson-source-name">{name}</span>}
    </span>
  );
}

export function LessonDetailModal({
  lesson, roles, error, onClose, onApprove, onKeepInSourceRepo, onReject,
  onDelete, onArchive, onRestore, onRequestCompletion,
}: {
  lesson: Lesson;
  roles: Role[];
  error: string | null;
  onClose: () => void;
  onApprove: (replacesLessonId?: string | null) => void;
  onKeepInSourceRepo?: () => void;
  onReject: () => void;
  onDelete: () => void;
  onArchive?: () => void;
  onRestore?: () => void;
  onRequestCompletion?: () => Promise<{
    status: string; role?: string; queued?: boolean;
  }>;
}) {
  const [requesting, setRequesting] = useState(false);
  const [completionNotice, setCompletionNotice] = useState("");
  const [similar, setSimilar] = useState<Lesson[]>([]);
  const [selectedSimilar, setSelectedSimilar] = useState<string | null>(null);
  const completionText = completionLabel(lesson.completion);
  const completionDisabled = completionBlocked(lesson.ready, lesson.completion);

  useEffect(() => {
    setCompletionNotice("");
    setSimilar([]);
    setSelectedSimilar(null);
    if (lesson.status !== "pending") return;
    let cancelled = false;
    void lessonsApi.similarLessons(lesson.id, 3)
      .then((items) => { if (!cancelled) setSimilar(items.slice(0, 3)); })
      .catch(() => { if (!cancelled) setSimilar([]); });
    return () => { cancelled = true; };
  }, [lesson.id, lesson.status]);

  const displayTitle = lesson.title.length > 80
    ? `${lesson.title.slice(0, 80)}…`
    : lesson.title;
  // "Keep in original repo" is distinct only when the source task's repo is
  // known and differs from where the pending card currently lives.
  const currentRepo = lesson.repo || "shared";
  const canKeepInSourceRepo = Boolean(
    onKeepInSourceRepo && lesson.source_repo && lesson.source_repo !== currentRepo);

  const meta = [
    { label: "状态", value: LESSON_STATUS_LABEL[lesson.status] },
    {
      label: "生命周期",
      value: lesson.status === "approved"
        ? `${LESSON_LIFECYCLE_LABEL[lesson.lifecycle || "active"] || lesson.lifecycle}`
          + (lesson.lifecycle === "archived" && lesson.lifecycle_reason
            ? ` · ${lesson.lifecycle_reason}` : "")
        : "—",
    },
    { label: "提供者", value: <LessonSource lesson={lesson} roles={roles} showName /> },
    { label: "标签", value: <LessonTags tags={lesson.tags} /> },
    { label: "仓库", value: <span className="mono">{lesson.repo || "shared"}</span> },
    {
      label: "注入",
      value: lesson.status === "approved"
        ? `${lesson.hit_count ?? 0} 次${lesson.last_hit_at ? ` · 最近 ${formatDateTime(lesson.last_hit_at)}` : ""}`
        : "批准后开始统计",
    },
    {
      label: "召回",
      value: lesson.status === "approved"
        ? `${lesson.recall_count ?? 0} 次${lesson.last_recall_at ? ` · 最近 ${formatDateTime(lesson.last_recall_at)}` : ""}`
        : "批准后开始统计",
    },
    {
      label: "来源任务",
      value: lesson.source_task
        ? <a className="mono" href={`/tasks/${lesson.source_task}`}>{lesson.source_task}</a>
        : "—",
    },
    { label: "创建时间", value: <span className="mono">{formatDateTime(lesson.created_at)}</span> },
    {
      label: "批准时间",
      value: <span className="mono">{lesson.approved_at ? formatDateTime(lesson.approved_at) : "—"}</span>,
    },
  ];

  const requestCompletion = async () => {
    if (!onRequestCompletion) return;
    setRequesting(true);
    setCompletionNotice("");
    try {
      const result = await onRequestCompletion();
      setCompletionNotice(
        result.status === "already_complete"
          ? "字段已经完整，无需补全。"
          : result.status === "already_queued"
            ? "补全请求已在排队/处理中，完成后会更新状态。"
            : result.status === "deduped"
              ? "内容与上次已完成的补全请求一致，已复用上次结果，不会重复补全。"
              : result.queued
              ? `收割角色 ${result.role || lesson.source_role || ""} 正在工作，补全请求已排队；`
                + "它会在当前工作结束后使用来源任务上下文补全。"
              : `已通知收割角色 ${result.role || lesson.source_role || ""} 补全；`
                + "它会使用来源任务上下文填写，完成后刷新详情即可查看。");
    } catch {
      // 错误由父组件的 error 提示。
    } finally {
      setRequesting(false);
    }
  };

  return (
    <KnowledgeDetailModal
      heading="共享经验详情"
      kind="insight"
      title={displayTitle || "共享经验"}
      gate={lesson.ready === undefined ? undefined : {
        ready: lesson.ready,
        errors: lesson.submission_errors || [],
      }}
      tldr={lesson.tldr}
      fields={lesson.fields}
      body={lesson.content}
      quality={lesson.quality}
      meta={meta}
      error={error}
      onClose={onClose}
      actions={(
        <>
          <button type="button" onClick={onClose}>关闭</button>
          {onRequestCompletion && lesson.status !== "rejected" && lesson.source_role && (
            <button type="button" onClick={() => { void requestCompletion(); }}
              disabled={requesting || completionDisabled}
              title={lesson.ready ? "已满足入库标准"
                : lesson.completion?.active ? completionText : undefined}>
              {requesting ? "通知中…"
                : completionActionLabel(
                  lesson.ready, lesson.completion,
                  "让收割角色补全", "已满足入库标准")}
            </button>
          )}
          {lesson.status === "pending" && (
            <>
              <button type="button" className="danger" onClick={onReject}>
                拒绝
              </button>
              <button type="button" onClick={() => onApprove()}
                disabled={lesson.ready === false}
                title={lesson.ready === false
                  ? "未达到知识入库标准：请先让收割角色补全字段/缩短标题"
                  : "作为新条目批准，不改变任何已有经验"}>
                批准为新条目
              </button>
              {canKeepInSourceRepo && (
                <button type="button" onClick={onKeepInSourceRepo}
                  disabled={lesson.ready === false}
                  title={lesson.ready === false
                    ? "未达到知识入库标准：请先让收割角色补全字段/缩短标题"
                    : `先把仓库从 ${currentRepo} 改为来源仓库 ${lesson.source_repo}，再批准为新条目`}>
                  保留在原 repo（{lesson.source_repo}）
                </button>
              )}
              <button type="button" className="primary"
                onClick={() => onApprove(selectedSimilar)}
                disabled={lesson.ready === false || !selectedSimilar}
                title={!selectedSimilar
                  ? "先选择一张相似经验"
                  : lesson.ready === false
                    ? "未达到知识入库标准：请先让收割角色补全字段/缩短标题"
                    : "批准新卡并在同一事务中把所选经验标记为已被替代"}>
                批准并替代所选
              </button>
            </>
          )}
          {lesson.status === "approved" && (
            <>
              {(lesson.lifecycle || "active") === "active" && onArchive && (
                <button type="button" className="primary" onClick={onArchive}>
                  归档
                </button>
              )}
              {lesson.lifecycle === "archived" && onRestore && (
                <button type="button" className="primary" onClick={onRestore}
                  disabled={lesson.ready === false}
                  title={lesson.ready === false
                    ? "未达到入库标准：请先补全字段再恢复"
                    : "恢复为生效经验"}>
                  恢复
                </button>
              )}
              <button type="button" className="danger" onClick={onDelete}>删除</button>
            </>
          )}
        </>
      )}
    >
      {lesson.status === "pending" && similar.length > 0 && (
        <section className="knowledge-detail-section lesson-similar">
          <h4>相似经验（最多 3 条）</h4>
          <p className="muted">
            相似卡只是建议，不会自动合并；可选“批准并替代所选”让旧卡进入
            superseded 生命周期。
          </p>
          <ul className="lesson-similar-list">
            {similar.map((item) => (
              <li key={item.id}
                className={`lesson-similar-item${selectedSimilar === item.id ? " is-selected" : ""}`}>
                <label>
                  <input
                    type="radio"
                    name="similar-lesson"
                    checked={selectedSimilar === item.id}
                    onChange={() => setSelectedSimilar(item.id)}
                  />
                  <span className="lesson-similar-body">
                    <strong>{item.title || item.content.split("\n")[0]}</strong>
                    {item.tldr && <span className="muted">{item.tldr}</span>}
                    <span className="inbox-meta-chip mono">{item.repo || "shared"}</span>
                  </span>
                </label>
              </li>
            ))}
          </ul>
        </section>
      )}
      {completionText && (
        <p className={`lesson-completion-notice ${lesson.completion?.state === "failed" ? "is-error" : ""}`}>
          {completionText}
          {lesson.completion?.role_slug ? ` · ${lesson.completion.role_slug}` : ""}
        </p>
      )}
      {completionNotice && <p className="lesson-completion-notice">{completionNotice}</p>}
    </KnowledgeDetailModal>
  );
}
