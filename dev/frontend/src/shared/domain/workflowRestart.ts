export const WORKFLOW_RESTART_CONFIRMATION = {
  title: "终止当前执行并重新开始？",
  message: "当前执行将终止，旧执行记录保留在任务历史中。"
    + "新执行从头开始，系统会尝试清理旧切片会话，也不保证继承旧切片计划。"
    + "\n产物路径和文件指纹仅用于核对，无法恢复文件。请先备份需要保留的文件。",
  confirmLabel: "终止并重跑",
  danger: true,
};

export const WORKFLOW_RESTART_REASON = {
  title: "重新执行原因",
  message: "可留空。原因会写入任务会话，便于追溯。",
  confirmLabel: "继续",
  input: { placeholder: "为什么需要重新执行？" },
};
