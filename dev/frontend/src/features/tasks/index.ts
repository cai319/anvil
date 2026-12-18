/** Public entry for the tasks feature (lobby, task detail, replay, findings). */
export { TaskDetail } from "./components/TaskDetail";
export { TaskFindingBoard } from "./components/TaskFindingBoard";
export { TaskReplay } from "./components/TaskReplay";
export { Lobby } from "./components/Lobby";
export { NewTaskModal } from "./components/NewTaskModal";
export { tasksApi } from "./api/tasks";
export type {
  Task,
  TaskDecision,
  TaskListPage,
  TaskListItem,
  TaskListScope,
} from "./api/tasks";
export {
  TASK_TABS,
  TASK_TAB_LABELS,
  parseTaskTab,
  taskDeliverablesHref,
  taskTabHref,
  visibleTaskTabs,
  type TaskTab,
} from "../../shared/domain/taskTab";
