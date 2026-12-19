import { useState } from "react";
import { api } from "../../../../app/api";
import { classifyActionFailure } from "../../../../shared/domain/actionOutcomes";
import { useMutationGuard } from "../../../../shared/data/useMutationGuard";

/** 直接回复某条 @human：自动路由回发送者，不用用户手写 @。 */
export function HumanReplyBox({ taskId, target, requestId, onSent }: {
  taskId: string;
  target: string;
  requestId?: string;
  onSent: () => void;
}) {
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const mutation = useMutationGuard();

  const send = async () => {
    const message = text.trim();
    if (!message || mutation.busy) return;
    setError(null);
    const result = await mutation.run("reply", () => api.mentionTask(
      taskId, target, message, undefined,
      requestId ? { request_id: requestId } : undefined));
    if (result.status === "failed") {
      const failure = classifyActionFailure(result.error);
      if (failure.severity !== "silent") setError(failure.message);
      return;
    }
    if (result.status === "ran") {
      setText("");
      onSent();
    }
  };

  return (
    <div className="human-reply-box">
      <input
        value={text}
        placeholder={`直接回复 ${target}（也可在下方输入框 @ 回复）`}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            void send();
          }
        }}
        disabled={mutation.busy}
      />
      <button className="small primary" onClick={() => { void send(); }}
        disabled={mutation.busy || !text.trim()}>回复</button>
      {error && <span className="error small">{error}</span>}
    </div>
  );
}
