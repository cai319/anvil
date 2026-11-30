/** 问题板后启用（issue #108）的纯函数视图模型。 */

/** 角色可选所需的字段；Role 结构上满足，测试可用最小对象。 */
export interface ReviewerRoleFacts {
  slug: string;
  enabled?: boolean;
  deleted?: boolean;
  definition?: Record<string, unknown> | null;
}

export interface IssueBoardTaskFacts {
  issue_board_enabled?: boolean | null;
  archived_at?: string | null;
  assignees?: string[] | null;
  reviewer_roles?: string[] | null;
}

export interface IssueBoardSideState {
  enabled: boolean;
  archived: boolean;
  /** 所有可读用户都能打开已启用的问题板。 */
  canOpen: boolean;
  /** 只有 human 能后启用；归档任务永远不能。 */
  canEnable: boolean;
}

function isSelectableReviewer(role: ReviewerRoleFacts): boolean {
  if (role.enabled === false || role.deleted === true) return false;
  return role.definition?.kind !== "onboarding";
}

/** 可作为 reviewer 的角色：已启用、未删除、非 onboarding。 */
export function selectableReviewerRoles<T extends ReviewerRoleFacts>(roles: T[]): T[] {
  return roles.filter(isSelectableReviewer);
}

/**
 * 默认 reviewer：已有 reviewer 优先，其次任务参与角色（assignees）；
 * 过滤不可选/不存在的角色并去重，保证提交的都是合法角色。
 */
export function defaultIssueBoardReviewers(
  task: IssueBoardTaskFacts,
  roles: ReviewerRoleFacts[],
): string[] {
  const selectable = new Set(selectableReviewerRoles(roles).map((role) => role.slug));
  const ordered = [...(task.reviewer_roles ?? []), ...(task.assignees ?? [])];
  const out: string[] = [];
  for (const slug of ordered) {
    if (selectable.has(slug) && !out.includes(slug)) out.push(slug);
  }
  return out;
}

/** 任务档案侧栏问题板区的可见/可操作状态。 */
export function issueBoardSideState(
  task: Pick<IssueBoardTaskFacts, "issue_board_enabled" | "archived_at">,
  isHuman: boolean,
): IssueBoardSideState {
  const enabled = Boolean(task.issue_board_enabled);
  const archived = Boolean(task.archived_at);
  return {
    enabled,
    archived,
    canOpen: enabled,
    canEnable: isHuman && !enabled && !archived,
  };
}
