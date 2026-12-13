import type {
  ClarificationLedger,
  FlagList,
} from "../clarifyLedger";
import { clarifyLedgerUiEnabled, recommendedLabel } from "../clarifyLedger";

/**
 * 任务详情里的澄清摘要（#348）：轮数 + 每轮题目/选项/推荐。
 *
 * 只在 `clarify_ledger_ui` 开启时渲染；没有记录时保持现状（不显示空块）。
 * 后续 ticket 在这里扩展明细、回答与简报变化，不改变读模型入口。
 */
export function ClarificationLedgerPanel({
  flags, ledger,
}: {
  flags: FlagList;
  ledger: ClarificationLedger | null;
}) {
  if (!clarifyLedgerUiEnabled(flags) || !ledger
      || !ledger.summary?.has_records) {
    return null;
  }
  return (
    <section className="ibc-ledger" aria-label="澄清记录">
      <header className="ibc-ledger-head">
        <strong>澄清记录</strong>
        <span className="muted">
          共 {ledger.summary.rounds} 轮 · {ledger.summary.questions} 个问题
        </span>
      </header>
      <ol className="ibc-ledger-rounds">
        {ledger.rounds.map((round) => (
          <li key={round.round} className="ibc-ledger-round">
            <div className="ibc-ledger-round-title">第 {round.round} 轮</div>
            <ol className="ibc-ledger-questions">
              {round.questions.map((question) => {
                const recommendation = recommendedLabel(question);
                return (
                  <li key={question.question_id} className="ibc-ledger-question">
                    <div className="ibc-ledger-question-text">{question.text}</div>
                    {question.options.length > 0 && (
                      <div className="muted ibc-ledger-options">
                        {question.options.map((option) => (
                          <span key={option.key} className="ibc-ledger-option">
                            {option.key}. {option.text}
                          </span>
                        ))}
                      </div>
                    )}
                    {recommendation && (
                      <div className="muted ibc-ledger-recommend">
                        推荐：{recommendation}
                        {question.why ? `（${question.why}）` : ""}
                      </div>
                    )}
                  </li>
                );
              })}
            </ol>
          </li>
        ))}
      </ol>
    </section>
  );
}
