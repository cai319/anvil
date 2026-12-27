import type { TimelineEvent } from "../../../../app/api";
import { RoleAvatar } from "../../../../shared/ui/RoleAvatar";
import { Icon } from "../../../../shared/ui/Icon";
import { formatDateTime, formatDuration } from "../../../../shared/ui/time";
import { runStatusLabel } from "../../../../shared/domain/statusPresentation";
import { stripSliceCriteria } from "../../../../shared/domain/internalMarkers";
import { ClarifyQuestions } from "../ClarifyQuestions";
import { DecisionCard } from "../DecisionCard";
import {
  renderMentionText, mentionChips,
} from "./taskDetailHelpers";
import {
  buildChatMessageView, hasHumanReplyAfter,
} from "../../model/chatMessageView";
import { HumanReplyBox } from "./HumanReplyBox";
import type { TaskDetailModel } from "../../hooks/useTaskDetailData";

// Only fold an explicitly delimited appendix. Never guess from message length or keywords.
function roleMessage(text: string, tokens: Map<string, string>) {
  const start = "\n【技术细节】\n";
  const end = "\n【/技术细节】";
  const content = text.replace(/\r\n/g, "\n").trimEnd();
  const index = content.indexOf(start);
  if (index > 0 && content.endsWith(end) && content.indexOf(end) === content.length - end.length
      && content.lastIndexOf(start) === index) {
    const body = content.slice(0, index).trimEnd();
    const extra = content.slice(index + start.length, -end.length).trim();
    if (body && extra) return <>{renderMentionText(body, tokens)}
      <details className="thread-appendix">
        <summary>技术细节</summary>
        {renderMentionText(extra, tokens)}
      </details>
    </>;
  }
  return renderMentionText(text, tokens);
}

export function ChatMessageItem({
  model,
  ev,
  roleTokens,
  displayNameFor,
}: {
  model: TaskDetailModel;
  ev: TimelineEvent;
  roleTokens: Map<string, string>;
  displayNameFor: (slug: string) => string;
}) {
  const task = model.task;
  const view = buildChatMessageView(ev, {
    clarificationStatus: model.clarification?.status ?? "none",
    taskTerminal: Boolean(
      task?.status === "done" || task?.status === "closed" || task?.archived_at),
    nameFor: displayNameFor,
  });
  const {
    described: d, clarifyParsed, decisionCard, isSystemNote, role, showClarify,
    showQuestions, replyRequired, questionTerminal, isHuman, systemLabel,
    displayRole, metaTitle, noteText, systemNotice, systemAlert,
  } = view;
  const roleInfo = model.roles.find((item) => item.slug === role);
  const liveRole = !isHuman && !systemLabel && !isSystemNote
    ? model.roleLiveFor(role) : null;
  const decisionRecord = decisionCard
    ? model.decisionsById[decisionCard.decisionId]
    : undefined;
  const systemPseudo = Boolean(systemLabel) && !isSystemNote;

  return (
    <div
      id={ev.key}
      className={`thread-item ${ev.kind === "comment" ? "is-message" : ""} ${d.mention && !systemLabel ? "is-mention" : ""} ${isHuman ? "is-human" : ""} ${isSystemNote ? "is-system-note" : ""} ${systemPseudo ? "is-system-event" : ""} ${systemAlert ? "is-system-alert" : ""}`}
    >
      {isSystemNote ? (
        <span className="thread-avatar system-avatar" title="系统备注">
          <Icon name="cpu" size={16} />
        </span>
      ) : systemAlert ? (
        <span className="thread-avatar system-avatar" title={systemAlert.tag}>
          <Icon name="alert" size={16} />
        </span>
      ) : systemPseudo ? null : d.mention ? (
        <span className="thread-avatar mention-avatar">@</span>
      ) : isHuman ? (
        <span className="thread-avatar human-avatar">人</span>
      ) : (
        <RoleAvatar
          slug={role}
          name={displayRole}
          avatar={roleInfo?.avatar}
          color={roleInfo?.avatar_color}
          size={32}
          className="thread-role-avatar"
          tone={liveRole?.state.tone}
        />
      )}
      <div className="thread-body">
        <div className="thread-meta">
          <strong title={metaTitle}>{displayRole}</strong>
          {isSystemNote && <span className="thread-note-badge">系统备注</span>}
          {systemPseudo && (
            <span className="thread-notify-badge"
              title="系统伪角色只发送通知，无需回复">
              仅通知
            </span>
          )}
          <span className="muted mono" title={ev.ts ? `UTC: ${ev.ts}` : undefined}>
            {formatDateTime(ev.ts)}
          </span>
          {ev.step_id && (
            <span className="muted mono" title="执行号 / 步骤">
              {ev.execution_no ? `E${ev.execution_no} ` : ""}{ev.step_id}
            </span>
          )}
          {d.replyTo && (
            <span className="muted mono" title={`回复消息 #${d.replyTo}`}>
              ↳ 回复 #{d.replyTo.slice(-6)}
            </span>
          )}
          {isSystemNote && (
            <>
              {view.noteAuthor && (
                <span className="muted">作者 {displayNameFor(view.noteAuthor)}</span>
              )}
              <span className="thread-scope-tag" title="系统备注作用范围">
                作用范围 · {view.noteScope}
              </span>
            </>
          )}
          {d.runStatus && (
            <span className={`status status-${d.runStatus}`}>
              {runStatusLabel(d.runStatus)}
            </span>
          )}
          {d.mention === "human" && !replyRequired
            && !systemLabel && role !== "human" && (
            <span className="thread-notify-badge"
              title="这条消息无需文字回复。涉及审批时，请在对应的待办卡片上处理。">
              无需文字回复
            </span>
          )}
        </div>
        <div className="thread-text">
          {systemAlert ? (
            <div className="sys-alert">
              <div className="sys-alert-title">
                <Icon name="alert" size={15} />
                <span>{systemAlert.tag}</span>
              </div>
              <div className="sys-alert-task">
                子任务《{systemAlert.childTitle || "未命名子任务"}》
                <code title={systemAlert.childTaskId}>
                  {systemAlert.childTaskId.slice(0, 8)}
                </code>
              </div>
              <div className="sys-alert-facts">
                <span><em>父步骤</em><strong>{systemAlert.parentStep}</strong></span>
                <span>
                  <em>已等待</em>
                  <strong>{formatDuration(systemAlert.blockedSeconds)}</strong>
                </span>
              </div>
              <div className="sys-alert-reason">
                <span className="sys-alert-label">原因</span>
                <code title={systemAlert.rawReason}>{systemAlert.reason}</code>
              </div>
              {systemAlert.advice && (
                <div className="sys-alert-advice">{systemAlert.advice}</div>
              )}
            </div>
          ) : systemPseudo ? (
            systemNotice?.kind === "tagged" ? (
              <>
                <span className="thread-notice-tag">[{systemNotice.tag}]</span>{" "}
                {renderMentionText(systemNotice.body, roleTokens)}
              </>
            ) : (
              renderMentionText(stripSliceCriteria(d.text), roleTokens)
            )
          ) : isSystemNote ? (
            renderMentionText(noteText, roleTokens)
          ) : d.mention ? (
            systemNotice?.kind === "tagged" ? (
              <>
                <span className="thread-notice-tag">[{systemNotice.tag}]</span>{" "}
                {renderMentionText(systemNotice.body, roleTokens)}
              </>
            ) : (
              <>
                {!systemNotice && (
                  <>
                    {mentionChips(d, displayNameFor).map((chip) => (
                      <span
                        key={chip.slug}
                        className={`mention-tag${chip.undelivered ? " is-undelivered" : ""}`}
                        title={chip.undelivered
                          ? `未送达：${chip.label}` : undefined}
                      >
                        @{chip.label}
                        {chip.undelivered && (
                          <span className="mention-undelivered">未送达</span>
                        )}
                      </span>
                    ))}
                    {" "}
                  </>
                )}
                {d.mention === "human" && !isHuman && !replyRequired && !decisionCard && !clarifyParsed && !d.invalidQuestion
                  ? roleMessage(stripSliceCriteria(d.text), roleTokens)
                  : renderMentionText(decisionCard?.text ?? clarifyParsed?.text ?? stripSliceCriteria(d.text), roleTokens)}
              </>
            )
          ) : systemNotice?.kind === "tagged" ? (
            <>
              <span className="thread-notice-tag">[{systemNotice.tag}]</span>{" "}
              {renderMentionText(systemNotice.body, roleTokens)}
            </>
          ) : !isHuman && ev.kind === "comment" ? (
            roleMessage(noteText, roleTokens)
          ) : (
            renderMentionText(noteText, roleTokens)
          )}
        </div>
        {d.mention === "human" && d.invalidQuestion && (
          <div className="thread-invalid-question" role="alert">
            <strong>问题块格式无效</strong>
            <div className="thread-invalid-question-diagnostic">
              {d.invalidQuestion}
            </div>
            <div>可直接文字回复，或让发送者重发合法问题块</div>
          </div>
        )}
        {(showClarify || showQuestions) && clarifyParsed && (
          <ClarifyQuestions
            taskId={model.id}
            target={role}
            targetLabel={displayRole}
            requestId={d.requestId}
            title={showClarify ? "澄清问题" : "需要你选择"}
            questions={clarifyParsed.questions}
            answered={Boolean(d.mentionState && d.mentionState !== "live")}
            clarifyStatus={model.clarification?.status ?? "none"}
            mode={showClarify ? "clarify" : "question"}
            terminal={questionTerminal}
            onAnswered={() => { void model.refresh(); }}
          />
        )}
        {decisionCard && (
          <DecisionCard
            card={decisionCard}
            state={decisionRecord?.state}
            onAnswer={(answer, message) =>
              model.answerDecision(decisionCard.decisionId, answer, message, role)}
          />
        )}
        {d.mention === "human" && replyRequired && !decisionCard
          && !view.questionCard && !questionTerminal && !systemLabel && role !== "human"
          && (!d.mentionState || d.mentionState === "live")
          && !hasHumanReplyAfter(model.timeline, ev.key, role) && (
          <HumanReplyBox taskId={model.id} target={role}
            requestId={d.requestId}
            onSent={() => { void model.refresh(); }} />
        )}
      </div>
    </div>
  );
}
