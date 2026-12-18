import { Icon } from "../../../../shared/ui/Icon";
import type { TaskDetailModel } from "../../hooks/useTaskDetailData";
import type { useChatComposer } from "../../hooks/useChatComposer";

type ChatComposerController = ReturnType<typeof useChatComposer>;

/** Chat composer with @-mention palette; interaction rules live in useChatComposer. */
export function ChatComposer({
  model, composer, cindyPending,
}: {
  model: TaskDetailModel;
  composer: ChatComposerController;
  cindyPending: boolean;
}) {
  const {
    comment, setComment, mention, setMention, mentionIndex, setMentionIndex,
    inputRef, blurTimerRef, clarification, busy,
  } = model;
  const { mentionCandidates, syncMention, insertMention, chooseMention,
    onComposerKeyDown, send } = composer;
  return (
    <div className="session-compose">
      <button
        type="button"
        className="compose-at"
        onMouseDown={(event) => event.preventDefault()}
        onClick={insertMention}
        aria-label="提及角色"
        title="提及角色"
      >
        <Icon name="at-sign" />
      </button>
      <div className="mention-input-wrap">
        <input
          ref={inputRef}
          value={comment}
          onChange={(e) => {
            const value = e.target.value;
            setComment(value);
            syncMention(value, e.target.selectionStart);
          }}
          onKeyDown={onComposerKeyDown}
          onKeyUp={(e) => {
            if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
              syncMention(comment, e.currentTarget.selectionStart);
            }
          }}
          onClick={(e) => syncMention(comment, e.currentTarget.selectionStart)}
          onBlur={() => {
            if (blurTimerRef.current != null) {
              window.clearTimeout(blurTimerRef.current);
            }
            blurTimerRef.current = window.setTimeout(() => setMention(null), 150);
          }}
          placeholder={clarification?.status === "in_progress"
            ? cindyPending
              ? "Cindy 正在整理问题，问题卡出现后再回答；直接发送会提前进入下一轮"
              : "输入你的回答，发送后进入下一轮澄清（自动 @Cindy）"
            : "输入消息；@ 选择角色（↑↓ 选择，Enter 发送；会唤醒角色）"}
        />
        {mention && mentionCandidates.length > 0 && (
          <div className="mention-menu" role="listbox" aria-label="选择要 @ 的角色">
            {mentionCandidates.map((candidate, i) => (
              <button
                key={candidate.slug}
                type="button"
                role="option"
                aria-selected={i === mentionIndex}
                className={`mention-item ${i === mentionIndex ? "active" : ""}`}
                onMouseDown={(e) => e.preventDefault()}
                onMouseEnter={() => setMentionIndex(i)}
                onClick={() => chooseMention(candidate)}
              >
                <span className="mention-item-name">
                  {candidate.name !== candidate.slug
                    ? `${candidate.name}（${candidate.slug}）`
                    : candidate.slug}
                </span>
              </button>
            ))}
          </div>
        )}
      </div>
      <button className="primary" onClick={() => { void send(); }}
        disabled={busy || !comment.trim()}>
        {clarification?.status === "in_progress" ? "发送给 Cindy（下一轮）" : "发送"}
      </button>
    </div>
  );
}
