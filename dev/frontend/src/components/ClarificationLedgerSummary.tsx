import type {
  ClarificationBriefDelta,
  ClarificationLedger,
  ClarificationMetrics,
  FlagList,
} from "../clarifyLedger";
import {
  acceptanceLabel,
  briefChangeTypeLabel,
  briefFieldLabel,
  briefValueText,
  chosenLabel,
  clarifyLedgerUiEnabled,
  coverageWarningLabel,
  formatAcceptanceRate,
  isSensitiveBriefField,
  recommendedLabel,
} from "../clarifyLedger";

/**
 * 任务级可解释指标（#354）：维度覆盖、推荐采纳率、每轮简报变更字段与
 * 确认时的假设/风险数量。只展示计数，不做总分或跨任务排名。
 */
function MetricsBlock({ metrics }: { metrics: ClarificationMetrics }) {
  const dimensions = Object.entries(metrics.questions_by_dimension ?? {})
    .filter(([, count]) => count > 0)
    .map(([dimension, count]) => `${coverageWarningLabel(dimension)} ${count}`);
  const recommended = metrics.recommended;
  const decided = (recommended?.accepted ?? 0) + (recommended?.declined ?? 0);
  const briefRounds = (metrics.brief_changes_by_round ?? [])
    .filter((item) => item.count > 0)
    .map((item) => `第 ${item.round} 轮 ${item.count} 项（${
      item.fields.map(briefFieldLabel).join("、")}）`);
  const unattached = (metrics.unattached_brief_fields ?? [])
    .map(briefFieldLabel);
  const assumptions = metrics.assumptions_at_confirmation;
  const risks = metrics.risks_at_confirmation;
  return (
    <div className="ibc-ledger-metrics" aria-label="澄清指标">
      <div className="muted ibc-ledger-dimensions">
        维度覆盖：{dimensions.length ? dimensions.join(" · ") : "无"}
      </div>
      <div className="muted ibc-ledger-acceptance-rate">
        推荐采纳率：{formatAcceptanceRate(recommended?.acceptance_rate)}
        {decided > 0
          ? `（采纳 ${recommended.accepted ?? 0} / 已选择 ${decided}）`
          : ""}
      </div>
      {briefRounds.length > 0 && (
        <div className="muted ibc-ledger-brief-by-round">
          每轮简报变更：{briefRounds.join("；")}
        </div>
      )}
      {unattached.length > 0 && (
        <div className="muted ibc-ledger-brief-unattached">
          未归属轮次：{unattached.join("、")}
        </div>
      )}
      {(assumptions !== null || risks !== null) && (
        <div className="muted ibc-ledger-confirmation-counts">
          确认时：假设 {assumptions ?? 0} · 风险 {risks ?? 0}
        </div>
      )}
    </div>
  );
}

/**
 * #351：假设/风险在澄清期间变化时的显式范围影响确认。
 *
 * 只在需要确认时渲染；勾选状态由简报卡持有，未勾选时确认按钮禁用。
 * 不替代开放问题/阻塞问题门，只是额外要求 human 看过影响。
 */
export function ScopeImpactAck({
  required, checked, disabled, onChange,
}: {
  required: boolean;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  if (!required) return null;
  return (
    <label className="checkline ibc-ack ibc-scope-ack">
      <input type="checkbox" checked={checked} disabled={disabled}
        onChange={(e) => onChange(e.target.checked)} />
      我已查看并接受假设/风险变化对范围的影响
    </label>
  );
}

/** 一轮（或未归属）的简报字段变化；assumptions/risks 单独高亮。 */
function BriefChangeList({ changes }: { changes: ClarificationBriefDelta[] }) {
  if (changes.length === 0) return null;
  return (
    <ul className="ibc-ledger-brief-changes">
      {changes.map((change, index) => {
        const sensitive = isSensitiveBriefField(change.field);
        return (
          <li
            key={`${change.field}-${change.to_version}-${index}`}
            className={
              "ibc-ledger-brief-delta"
              + (sensitive ? " ibc-ledger-brief-sensitive" : "")
            }
          >
            <span className="ibc-ledger-brief-field">
              {briefFieldLabel(change.field)}
              {sensitive ? "（需核对）" : ""}
            </span>
            <span className="muted"> · {briefChangeTypeLabel(change)}：</span>
            <span>{briefValueText(change.old_value)}</span>
            <span className="muted"> → </span>
            <span>{briefValueText(change.new_value)}</span>
          </li>
        );
      })}
    </ul>
  );
}

/**
 * #352：strict 任务的未覆盖维度提示。
 *
 * 与摘要面板解耦：即使 `clarify_ledger_ui` 关闭，确认卡也展示该警告。它只
 * 提示、不阻塞确认；非 strict 任务的 `warnings` 为空，不渲染。
 */
export function CoverageWarningNotice({ warnings }: { warnings: string[] }) {
  if (warnings.length === 0) return null;
  return (
    <div
      className="muted ibc-ledger-coverage ibc-coverage-warning"
      role="status"
      aria-label="未覆盖维度"
    >
      <span>以下方面未被已回答的问题覆盖（不阻塞确认）：</span>
      {warnings.map((dimension) => (
        <span key={dimension} className="ibc-ledger-coverage-warning">
          未覆盖：{coverageWarningLabel(dimension)}
        </span>
      ))}
    </div>
  );
}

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
  const briefChanges = ledger?.summary?.brief_changes ?? 0;
  const unattachedBrief = ledger?.unattached_brief_changes ?? [];
  if (!clarifyLedgerUiEnabled(flags) || !ledger
      || (!ledger.summary?.has_records
          && briefChanges === 0 && unattachedBrief.length === 0)) {
    return null;
  }
  const summary = ledger.summary;
  const metrics = ledger.metrics ?? summary.metrics ?? null;
  const answered = summary.answered ?? 0;
  const unanswered = summary.unanswered ?? 0;
  const unlinked = summary.unlinked ?? 0;
  const recommendedQuestions = summary.recommended_questions ?? 0;
  const recommendedAnswered = summary.recommendations_answered ?? 0;
  const recommendedAccepted = summary.recommendations_accepted ?? 0;
  const coverageWarnings = summary.coverage_warnings ?? [];
  const assumptionChanges = summary.assumption_changes ?? 0;
  const riskChanges = summary.risk_changes ?? 0;
  return (
    <section className="ibc-ledger" aria-label="澄清记录">
      <header className="ibc-ledger-head">
        <strong>澄清记录</strong>
        <span className="muted">
          共 {summary.rounds} 轮 · {summary.questions} 个问题 · 已回答{" "}
          {answered} / 未回答 {unanswered}
        </span>
      </header>
      <CoverageWarningNotice warnings={coverageWarnings} />
      {(metrics) && <MetricsBlock metrics={metrics} />}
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
      {briefChanges > 0 && (
        <div className="muted ibc-ledger-brief-summary">
          简报变化：{briefChanges}
          {(assumptionChanges > 0 || riskChanges > 0)
            ? ` · 假设 ${assumptionChanges} · 风险 ${riskChanges}`
            : ""}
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
            <BriefChangeList changes={round.brief_changes ?? []} />
          </li>
        ))}
      </ol>
      {unattachedBrief.length > 0 && (
        <div className="ibc-ledger-unattached-brief">
          <div className="muted">未归属当前轮的简报变化</div>
          <BriefChangeList changes={unattachedBrief} />
        </div>
      )}
    </section>
  );
}
