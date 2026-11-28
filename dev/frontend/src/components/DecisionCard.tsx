import type { DecisionCardView } from "../decisionCard";

/**
 * Slice 级人工决策卡（issue #27，只读）。
 *
 * 显示选项、推荐与 decision_id；没有 `anvil-questions` 块时显示通用回复卡。
 * 答复路由、阻塞与收件箱由后续 ticket 接入，本卡不提交答复。
 */
export function DecisionCard({ card }: { card: DecisionCardView }) {
  return (
    <div className="decision-card">
      <div className="dc-head">人工决策请求</div>
      {card.generic ? (
        <div className="muted">
          已在该块上发起人工决策，等待自然人处理。
        </div>
      ) : (
        card.questions.map((question, index) => (
          <div className="dc-question" key={question.id || index}>
            <div className="dc-text">Q{index + 1}. {question.text}</div>
            <div className="dc-options">
              {question.options.map((option) => (
                <span
                  key={option.key}
                  className={`dc-option ${question.recommend === option.key ? "is-rec" : ""}`}
                >
                  <strong>{option.key}</strong>
                  <span>{option.text}</span>
                  {question.recommend === option.key && (
                    <em className="dc-rec">推荐</em>
                  )}
                </span>
              ))}
            </div>
            {question.recommend && question.why && (
              <div className="dc-why">
                推荐 {question.recommend}：{question.why}
              </div>
            )}
          </div>
        ))
      )}
      <div className="dc-meta">
        决策编号 <code>{card.decisionId}</code>
      </div>
    </div>
  );
}
