/**
 * 任务详情面板的边界模型：每个面板只接收自己关心的字段。
 *
 * 这样 hook 里的无关状态（例如输入框草稿）变化时，memo 化的头部/侧栏
 * 仍然能命中缓存，不会重渲染整棵子树。
 */
import type { Dispatch, RefObject, SetStateAction } from "react";
import type {
  FindingSummary,
  Role,
  RoleRuntimeStatus,
  Task,
  TaskChild,
  TaskDeliverables,
  TimelineEvent,
} from "../../../app/api";
import type { WorkflowHeaderInput } from "../../workflow/api/workflows";
import type { RoleStatus } from "../../../shared/domain/roleStatus";
import type { TaskTab } from "../../../shared/domain/taskTab";
import type { PanelLayout } from "../../../shared/ui/usePanelLayout";

type TaskClaim = NonNullable<Task["role_claims"]>[number];

/** `roleLiveFor` 的返回值：一个角色在任务页的实时状态投影。 */
export interface TaskRoleLive {
  slug: string;
  rt: RoleRuntimeStatus | undefined;
  claim: TaskClaim | undefined;
  state: RoleStatus;
  queued: number;
  detail: string;
  title: string;
}

export interface TaskDetailHeaderModel {
  id: string;
  task: Task | null;
  busy: boolean;
  act: (fn: () => Promise<unknown>) => Promise<void>;
  timeline: TimelineEvent[];
  workflow: WorkflowHeaderInput | null;
  findingSummary: FindingSummary | null;
  children: TaskChild[];
  deliverables: TaskDeliverables | null;
  panel: PanelLayout;
  tab: TaskTab;
  selectTab: (next: TaskTab) => void;
  setError: Dispatch<SetStateAction<string | null>>;
  setBusy: Dispatch<SetStateAction<boolean>>;
}

export interface TaskDetailSideModel {
  task: Task | null;
  findingSummary: FindingSummary | null;
  roles: Role[];
  roleLiveFor: (slug: string) => TaskRoleLive;
  panel: PanelLayout;
  descRef: RefObject<HTMLDivElement>;
  descOpen: boolean;
  descOverflow: boolean;
  setDescOpen: Dispatch<SetStateAction<boolean>>;
  liveSlugs: string[];
  refresh: () => Promise<unknown>;
  setTask: Dispatch<SetStateAction<Task | null>>;
  selectTab: (next: TaskTab) => void;
}

/** 侧栏里的“问题板”小块只需要这四个入口。 */
export type TaskIssueBoardModel = Pick<
  TaskDetailSideModel,
  "task" | "findingSummary" | "setTask" | "selectTab" | "refresh"
>;
