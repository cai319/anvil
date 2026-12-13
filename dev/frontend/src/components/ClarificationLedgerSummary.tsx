import type {
  ClarificationLedger,
  FlagList,
} from "../clarifyLedger";
import {
  acceptanceLabel,
  chosenLabel,
  clarifyLedgerUiEnabled,
  coverageWarningLabel,
  recommendedLabel,
} from "../clarifyLedger";

/**
 * 任务详情里的澄清摘要（#348 / #349）：轮数、回答计数与每题选择/推荐。
 *
 * 只在 `clarify_ledger_ui` 开启时渲染；没有记录时保持现状（不显示空块）。
 * 未回答的题明确显示「未回答」，不把未选中的选项当成默认接受推荐；
 * 无法关联的自由文本单独列出（unlinked）。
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
  const summary = ledger.summary;
  const answered = summary.answered ?? 0;
  const unanswered = summary.unanswered ?? 0;
  const unlinked = summary.unlinked ?? 0;
  const recommendedQuestions = summary.recommended_questions ?? 0;
  const recommendedAnswered = summary.recommendations_answered ?? 0;
  const recommendedAccepted = summary.recommendations_accepted ?? 0;
  const coverageWarnings = summary.coverage_warnings ?? [];
  return (
    <section className="ibc-ledger" aria-label="澄清记录">
      <header className="ibc-ledger-head">
        <strong>澄清记录</strong>
        <span className="muted">
          共 {summary.rounds} 轮 · {summary.questions} 个问题 · 已回答{" "}
          {answered} / 未回答 {unanswered}
        </span>
      </header>
      {coverageWarnings.length > 0 && (
        <div
          className="muted ibc-ledger-coverage"
          role="status"
          aria-label="未覆盖维度"
        >
          <span>以下方面未被已回答的问题覆盖（不阻塞确认）：</span>
          {coverageWarnings.map((dimension) => (
            <span key={dimension} className="ibc-ledger-coverage-warning">
              未覆盖：{coverageWarningLabel(dimension)}
            </span>
          ))}
        </div>
      )}
      {recommendedQuestions > 0 && (
        <div className="muted ibc-ledger-acceptance">
          推荐采纳：{recommendedAccepted}/{recommendedAnswered}
        </div>
      )}
      {unlinked > 0 && (
        <div className="muted ibc-ledger-unlinked">
          未关联回答：{unlinked}
        </div>
      )}
      <ol className="ibc-ledger-rounds">
        {ledger.rounds.map((round) => (
          <li key={round.round} className="ibc-ledger-round">
            <div className="ibc-ledger-round-title">第 {round.round} 轮</div>
            <ol className="ibc-ledger-questions">
              {round.questions.map((question) => {
                const recommendation = recommendedLabel(question);
                const chosen = chosenLabel(question);
                const acceptance = acceptanceLabel(question);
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
                    {chosen ? (
                      <div className="ibc-ledger-chosen">
                        已选：{chosen}
                        {acceptance ? ` · ${acceptance}` : ""}
                      </div>
                    ) : (
                      <div className="muted ibc-ledger-unanswered">未回答</div>
                    )}
                  </li>
                );
              })}
            </ol>
            {(round.unlinked_answers ?? []).length > 0 && (
              <div className="muted ibc-ledger-unlinked-list">
                未关联补充：
                {(round.unlinked_answers ?? []).map((answer, index) => (
                  <span key={index} className="ibc-ledger-unlinked-answer">
                    {answer.free_text || answer.chosen_option || "（空）"}
                  </span>
                ))}
              </div>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}
