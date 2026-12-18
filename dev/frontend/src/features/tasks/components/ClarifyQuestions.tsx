import { useState } from "react";
import { api } from "../../../app/api";
import { stripInternalMarkers } from "../../../shared/domain/internalMarkers";
import {
  dimensionLabel,
  questionStatusLabel,
  resolveQuestionIds,
} from "../model/clarifyLedger";

interface ClarifyQuestionOption {
  key: string;
  text: string;
}

interface ClarifyQuestion {
  id?: string;
  text: string;
  options: ClarifyQuestionOption[];
  recommend?: string;
  why?: string;
  /** 澄清维度（固定枚举）；旧通用问题块可能缺省。 */
  dimension?: string;
  /** 是否阻塞；缺省表示旧通用问题块未声明。 */
  blocking?: boolean;
}

const BLOCK_RE = /```anvil-questions\s*\n?([\s\S]*?)```/i;

function normalizeQuestion(raw: unknown): ClarifyQuestion | null {
  if (!raw || typeof raw !== "object") return null;
  const item = raw as Record<string, unknown>;
  const text = String(item.text || "").trim();
  if (!text || !Array.isArray(item.options)) return null;
  const options: ClarifyQuestionOption[] = [];
  const seen = new Set<string>();
  for (const option of item.options) {
    if (!option || typeof option !== "object") continue;
    const opt = option as Record<string, unknown>;
    const key = String(opt.key || "").trim().toUpperCase();
    const label = String(opt.text || "").trim();
    if (!key || !label || seen.has(key)) continue;
    seen.add(key);
    options.push({ key, text: label });
  }
  if (options.length < 2) return null;
  const recommendRaw = String(item.recommend || "").trim().toUpperCase();
  const recommend = seen.has(recommendRaw) ? recommendRaw : undefined;
  const dimension = item.dimension == null
    ? undefined
    : String(item.dimension).trim().toLowerCase() || undefined;
  const blocking = typeof item.blocking === "boolean"
    ? item.blocking : undefined;
  return {
    id: item.id == null ? undefined : String(item.id),
    text,
    options: options.slice(0, 4),
    recommend,
    why: item.why == null ? undefined : String(item.why).trim() || undefined,
    dimension,
    blocking,
  };
}

export function parseClarifyQuestions(message: string): {
  text: string;
  questions: ClarifyQuestion[];
} {
  const match = message.match(BLOCK_RE);
  if (!match) return { text: stripInternalMarkers(message), questions: [] };
  let data: unknown;
  try {
    data = JSON.parse(match[1].trim());
  } catch {
    return { text: stripInternalMarkers(message), questions: [] };
  }
  const raw = (data as { questions?: unknown })?.questions;
  if (!Array.isArray(raw)) return { text: stripInternalMarkers(message), questions: [] };
  const questions = raw.map(normalizeQuestion).filter(
    (q): q is ClarifyQuestion => q !== null).slice(0, 3);
  if (questions.length === 0) return { text: stripInternalMarkers(message), questions: [] };
  const start = match.index ?? 0;
  const text = stripInternalMarkers(
    message.slice(0, start) + message.slice(start + match[0].length));
  return { text, questions };
}

export function ClarifyQuestions({
  taskId, target, targetLabel, requestId, questions, answered = false,
  clarifyStatus = "none", mode = "clarify", terminal = false, title,
  onAnswered,
}: {
  taskId: string;
  /** 问题发送者：回答会定向 @ 回去。 */
  target: string;
  targetLabel?: string;
  /** v1.86.1：这条问题所属的 reply request id；答复精确结算这一条。 */
  requestId?: string;
  questions: ClarifyQuestion[];
  /** 该条问题消息之后是否已经有人类回复；用于刷新/重进后仍保持锁定。 */
  answered?: boolean;
  /** 当前任务澄清状态；mode=clarify 时只有 in_progress 允许回答。 */
  clarifyStatus?: string;
  /** clarify：澄清阶段问题；question：普通/历史问题块（只要未回答即可点选）。 */
  mode?: "clarify" | "question";
  /** 任务已结束：普通问题块只读。 */
  terminal?: boolean;
  title?: string;
  onAnswered: () => void;
}) {
  const [selected, setSelected] = useState<Record<number, string>>({});
  const [freeText, setFreeText] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const allAnswered = questions.every((_, index) => Boolean(selected[index]));
  const clarified = sent || answered;
  const active = mode === "question"
    ? !terminal
    : clarifyStatus === "in_progress";
  const locked = busy || clarified || !active;
  const lockNote = mode === "question"
    ? terminal
      ? "任务已结束，仅供查看。"
      : clarified
        ? "已回答，等待角色下一轮。"
        : ""
    : !active
      ? clarifyStatus === "confirmed"
        ? "简报已确认，澄清问题已锁定。"
        : clarifyStatus === "skipped"
          ? "已直接规划，问题已锁定。"
          : clarifyStatus === "stale"
            ? "简报已过期，请重新澄清。"
            : "澄清不在进行中，问题已锁定。"
      : clarified
        ? "已回答，等待角色下一轮。"
        : "";
  const who = targetLabel || target;
  const buttonLabel = !active
    ? mode === "question"
      ? "已结束"
      : clarifyStatus === "confirmed"
        ? "已确认"
        : clarifyStatus === "skipped"
          ? "已直接规划"
          : clarifyStatus === "stale"
            ? "已失效"
            : "已锁定"
    : clarified
      ? "已回答"
      : "发送回答";
  const canSend = Boolean(freeText.trim()) || allAnswered;

  const send = async () => {
    if (busy || sent || answered || !active || !canSend) return;
    setBusy(true);
    setError(null);
    try {
      const lines: string[] = [];
      const answers: Array<{ question_id: string; option: string }> = [];
      // 题号生成与后端 `_question_identity` 一致（缺失回退 q<ordinal>，重复加后缀），
      // 否则前端回传的题号可能在后端被标成 unlinked。
      const questionIds = resolveQuestionIds(questions);
      questions.forEach((question, index) => {
        const key = selected[index];
        if (!key) return;
        const option = question.options.find((item) => item.key === key);
        lines.push(`Q${index + 1} ${question.text} → ${key}. ${option?.text || ""}`);
        // #349：按稳定题号回传结构化回答；未点选的题不发，保持未回答。
        answers.push({ question_id: questionIds[index], option: key });
      });
      const text = freeText.trim();
      const parts = [
        lines.length ? `回答 ${who} 的问题：\n${lines.join("\n")}` : "",
        text ? `补充：${text}` : "",
      ].filter(Boolean);
      if (!parts.length) return;
      await api.mentionTask(taskId, target, parts.join("\n"), undefined, {
        answers: answers.length ? answers : undefined,
        free_text: text || undefined,
        request_id: requestId,
      });
      setSent(true);
      onAnswered();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="clarify-questions">
      <div className="cq-head">{title || "澄清问题"}</div>
      {questions.map((question, index) => {
        const statusLabel = questionStatusLabel(undefined, question.blocking);
        return (
        <div className="cq-question" key={question.id || index}>
          <div className="cq-text">Q{index + 1}. {question.text}</div>
          {(question.dimension || statusLabel) && (
            <div className="cq-meta">
              {question.dimension && (
                <span className="cq-dimension">
                  {dimensionLabel(question.dimension)}
                </span>
              )}
              {statusLabel && (
                <span className={`cq-status is-${question.blocking ? "blocking" : "open"}`}>
                  {statusLabel}
                </span>
              )}
            </div>
          )}
          <div className="cq-options">
            {question.options.map((option) => (
              <button
                key={option.key}
                type="button"
                className={`cq-option ${selected[index] === option.key ? "is-active" : ""}`
                  + `${question.recommend === option.key ? " is-rec" : ""}`}
                disabled={locked}
                onClick={() => setSelected((prev) => ({ ...prev, [index]: option.key }))}
              >
                <strong>{option.key}</strong>
                <span>{option.text}</span>
                {question.recommend === option.key && (
                  <em className="cq-rec">推荐</em>
                )}
              </button>
            ))}
          </div>
          {question.recommend && question.why && (
            <div className="cq-why">
              {who} 推荐 {question.recommend}：{question.why}
            </div>
          )}
        </div>
        );
      })}
      {!locked && (
        <input
          className="cq-free-text"
          value={freeText}
          placeholder="或直接文字回答/补充（不必点选选项）"
          onChange={(e) => setFreeText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void send();
            }
          }}
          disabled={busy}
        />
      )}
      <div className="cq-actions">
        <button className="primary" type="button"
          disabled={locked || !canSend} onClick={send}>
          {buttonLabel}
        </button>
        {!canSend && !locked && (
          <span className="muted">选择选项，或直接输入文字回复</span>
        )}
        {!locked && (
          <span className="muted cq-lock-note">
            选项是建议；也可以不点选，直接文字回答。
          </span>
        )}
        {lockNote && <span className="muted cq-lock-note">{lockNote}</span>}
      </div>
      {error && <p className="error">{error}</p>}
    </div>
  );
}
