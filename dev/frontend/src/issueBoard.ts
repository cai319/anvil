/** 任务档案问题板区的纯函数视图模型（v1.87.7：仅在创建任务时启用）。 */

export interface IssueBoardTaskFacts {
  issue_board_enabled?: boolean | null;
  archived_at?: string | null;
}

export interface IssueBoardSideState {
  enabled: boolean;
  archived: boolean;
  /** 所有可读用户都能打开已启用的问题板。 */
  canOpen: boolean;
}

/** 任务档案侧栏问题板区的可见/可操作状态。 */
export function issueBoardSideState(
  task: Pick<IssueBoardTaskFacts, "issue_board_enabled" | "archived_at">,
): IssueBoardSideState {
  const enabled = Boolean(task.issue_board_enabled);
  const archived = Boolean(task.archived_at);
  return {
    enabled,
    archived,
    canOpen: enabled,
  };
}
