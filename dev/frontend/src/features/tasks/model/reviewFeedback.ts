import { promptDialog } from "../../../shared/ui/dialogs";

/**
 * Ask the human for final-review rejection feedback.
 *
 * A workflow task routes the feedback to its last executable analysis slice
 * (or an explicitly selected physical slice/step session); returning ``null``
 * means the reject action was cancelled. Whitespace-only input re-prompts and
 * never resolves an empty string, so a rejection cannot bypass the
 * required-feedback prompt.
 */
export async function promptReviewFeedback(): Promise<string | null> {
  for (;;) {
    const text = await promptDialog({
      title: "驳回任务评审",
      message: "请写明需要角色处理的具体问题或修改要求。"
        + "工作流任务会转交最后可执行分析切片（或指定物理切片会话）处理，并回到最终评审。",
      input: {
        label: "驳回反馈",
        placeholder: "例如：证据不足，请补复现日志",
        multiline: true,
      },
      inputRequired: true,
      confirmLabel: "驳回",
      danger: true,
    });
    if (text === null) return null;
    const trimmed = text.trim();
    if (trimmed) return trimmed;
    // Whitespace-only feedback: re-open the prompt, never submit empty text.
  }
}
