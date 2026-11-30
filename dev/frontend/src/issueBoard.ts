/** 问题板后启用（issue #108）的纯函数视图模型。 */

export interface IssueBoardTaskFacts {
  issue_board_enabled?: boolean | null;
  archived_at?: string | null;
}

export interface IssueBoardSideState {
  enabled: boolean;
  archived: boolean;
  /** 所有可读用户都能打开已启用的问题板。 */
  canOpen: boolean;
  /** 只有 human 能后启用；归档任务永远不能。 */
  canEnable: boolean;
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
