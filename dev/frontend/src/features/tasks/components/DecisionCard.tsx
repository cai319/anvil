import { useState } from "react";

import type { DecisionCardView } from "../model/decisionCard";
import { canAnswerDecision, decisionStateLabel } from "../model/decisionCard";

/**
 * Slice 级人工决策卡（issue #27/#28）。
 *
 * 显示选项、推荐与 decision_id；pending 时可直接答复，答复会带上 decision_id
 * 精确路由到该 slice。answered/superseded/cancelled 只读展示状态。
 */
export function DecisionCard({
  card,
  state,
  onAnswer,
}: {
  card: DecisionCardView;
  state?: string | null;
  onAnswer?: (answer: unknown, message: string) => void;
}) {
  const [selected, setSelected] = useState<Record<string, string>>({});
  const [text, setText] = useState("");
  const [sent, setSent] = useState(false);
  const stateLabel = decisionStateLabel(state);
  const answerable = canAnswerDecision(state) && Boolean(onAnswer) && !sent;

  const questionKey = (question: DecisionCardView["questions"][number], index: number) =>
    question.id || `q${index + 1}`;

  const allChosen = card.questions.every(
    (question, index) => Boolean(selected[questionKey(question, index)]));

  const submit = () => {
    if (!onAnswer || !answerable) return;
    const message = text.trim();
    if (card.generic) {
      if (!message) return;
      onAnswer({ text: message }, message);
      setSent(true);
      return;
    }
    // 选项和文字可以二选一，也可以同时提交：不点选项、直接按消息方式
    // 文字回答同样有效。
    if (!allChosen && !message) return;
    const answer: Record<string, string> = {};
    const parts: string[] = [];
    card.questions.forEach((question, index) => {
      const key = questionKey(question, index);
      const choice = selected[key];
      if (!choice) return;
      answer[key] = choice;
      const label = question.options.find((o) => o.key === choice)?.text || choice;
      parts.push(`${question.text} → ${choice} ${label}`);
    });
    if (message) {
      answer.text = message;
      parts.push(message);
    }
    onAnswer(answer, parts.join("；"));
    setSent(true);
  };

  return (
    <div className={`decision-card ${answerable ? "is-answerable" : "is-locked"}`}>
      <div className="dc-head">
        人工决策请求
        <span className={`dc-state dc-state-${state || "pending"}`}>{stateLabel}</span>
      </div>
      {card.generic ? (
        <div className="muted">
          已在该块上发起人工决策，等待自然人处理。
        </div>
      ) : (
        card.questions.map((question, index) => {
          const key = questionKey(question, index);
          return (
            <div className="dc-question" key={key}>
              <div className="dc-text">Q{index + 1}. {question.text}</div>
              <div className="dc-options">
                {question.options.map((option) => (
                  <button
                    type="button"
                    key={option.key}
                    className={`dc-option ${question.recommend === option.key ? "is-rec" : ""} ${selected[key] === option.key ? "is-picked" : ""}`}
                    onClick={() => answerable && setSelected((prev) => ({
                      ...prev, [key]: option.key,
                    }))}
                    disabled={!answerable}
                  >
                    <strong>{option.key}</strong>
                    <span>{option.text}</span>
                    {question.recommend === option.key && (
                      <em className="dc-rec">推荐</em>
                    )}
                  </button>
                ))}
              </div>
              {question.recommend && question.why && (
                <div className="dc-why">
                  推荐 {question.recommend}：{question.why}
                </div>
              )}
            </div>
          );
        })
      )}
      {answerable && (
        <textarea
          className="dc-answer-input"
          value={text}
          placeholder={card.generic ? "写下你的答复…" : "或直接文字回答/补充（不必点选选项）"}
          onChange={(e) => setText(e.target.value)}
        />
      )}
      {answerable && onAnswer && (
        <button
          type="button"
          className="small primary dc-send"
          onClick={submit}
          disabled={card.generic ? !text.trim() : (!allChosen && !text.trim())}
        >
          发送答复
        </button>
      )}
      <div className="dc-meta">
        决策编号 <code>{card.decisionId}</code>
      </div>
    </div>
  );
}
