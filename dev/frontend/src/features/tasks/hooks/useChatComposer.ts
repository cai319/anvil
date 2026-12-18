import {
  useMemo, type KeyboardEvent, type MutableRefObject,
} from "react";
import {
  api, type ClarificationState, type Role, type Task,
} from "../../../app/api";
import {
  buildMentionCandidates, buildMentionRoles, buildRoleTokens,
  mentionQueryAt, resolveMentionTargets,
} from "../model/chatMentions";
import { MENTION_BOUNDARY } from "../components/taskDetail/taskDetailHelpers";

export interface ChatComposerInput {
  id: string;
  task: Task | null;
  roles: Role[];
  clarification: ClarificationState | null;
  comment: string;
  setComment: (value: string) => void;
  mention: { start: number; query: string } | null;
  setMention: (mention: { start: number; query: string } | null) => void;
  mentionIndex: number;
  setMentionIndex: (
    value: number | ((current: number) => number),
  ) => void;
  inputRef: MutableRefObject<HTMLInputElement | null>;
  blurTimerRef: MutableRefObject<number | null>;
  act: (fn: () => Promise<unknown>) => Promise<void>;
  pinnedRef: MutableRefObject<boolean>;
  scrollToBottom: (behavior?: ScrollBehavior) => void;
}

/** Composer/mention interaction rules for the task chat panel. */
export function useChatComposer(input: ChatComposerInput) {
  const {
    id, task, roles, clarification, comment, setComment, mention, setMention,
    mentionIndex, setMentionIndex, inputRef, blurTimerRef, act, pinnedRef,
    scrollToBottom,
  } = input;

  const mentionRoles = useMemo(
    () => buildMentionRoles(task, roles),
    [task, roles],
  );
  const { tokens: roleTokens, displayNameFor } = useMemo(
    () => buildRoleTokens(mentionRoles, roles),
    [mentionRoles, roles],
  );
  const mentionCandidates = useMemo(
    () => buildMentionCandidates(mentionRoles, mention?.query || ""),
    [mentionRoles, mention?.query],
  );

  const syncMention = (value: string, caret: number | null) => {
    const next = mentionQueryAt(value, caret);
    setMention(next);
    if (next) setMentionIndex(0);
  };

  const insertMention = () => {
    if (blurTimerRef.current != null) {
      window.clearTimeout(blurTimerRef.current);
      blurTimerRef.current = null;
    }
    const el = inputRef.current;
    const focused = el != null && document.activeElement === el;
    const start = focused && el.selectionStart != null ? el.selectionStart : comment.length;
    const end = focused && el.selectionEnd != null ? el.selectionEnd : start;
    const before = comment.slice(0, start);
    const token = before && !MENTION_BOUNDARY.test(before.slice(-1)) ? " @" : "@";
    const next = comment.slice(0, start) + token + comment.slice(end);
    setComment(next);
    const caret = start + token.length;
    syncMention(next, caret);
    requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(caret, caret);
    });
  };

  const chooseMention = (candidate: { slug: string; name: string }) => {
    const el = inputRef.current;
    if (!el || !mention) return;
    const caret = el.selectionStart ?? comment.length;
    let after = comment.slice(caret);
    if (after.startsWith(" ")) after = after.slice(1);
    // 输入框显示昵称，真正发送时再解析回 slug；后台数据和激活都只用 slug。
    const next = comment.slice(0, mention.start)
      + "@" + candidate.name + " " + after;
    setComment(next);
    setMention(null);
    const pos = mention.start + candidate.name.length + 2;
    requestAnimationFrame(() => {
      el.focus();
      el.setSelectionRange(pos, pos);
    });
  };

  const send = async () => {
    const text = comment.trim();
    if (!text) return;
    setMention(null);
    const targets = resolveMentionTargets(text, mentionRoles);
    const clarifying = clarification?.status === "in_progress";
    await act(async () => {
      if (targets.length) {
        await api.mentionTask(id, targets, text);
      } else if (clarifying) {
        await api.mentionTask(id, task?.planner || "cindy", text);
      } else {
        await api.commentTask(id, text);
      }
      setComment("");
    });
    pinnedRef.current = true;
    scrollToBottom("smooth");
  };

  const onComposerKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.nativeEvent.isComposing) return;
    if (mention && mentionCandidates.length > 0) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setMentionIndex((i) => (i + 1) % mentionCandidates.length);
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        setMentionIndex((i) =>
          (i - 1 + mentionCandidates.length) % mentionCandidates.length);
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        chooseMention(mentionCandidates[mentionIndex] ?? mentionCandidates[0]);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setMention(null);
        return;
      }
    }
    if (e.key === "Enter") void send();
  };

  return {
    mentionRoles,
    roleTokens,
    displayNameFor,
    mentionCandidates,
    syncMention,
    insertMention,
    chooseMention,
    onComposerKeyDown,
    send,
  };
}
