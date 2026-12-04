import type { IntentBrief } from "./api/client";

export const BLOCKING_OPEN_PREFIX = "[阻塞]";
export const ACCEPTED_OPEN_PREFIX = "[已接受]";

export type OpenQuestionKind = "blocking" | "accepted" | "legacy";

/** Classify one open-question string; blocking wins if both prefixes appear. */
export function openQuestionKind(value: string | null | undefined): OpenQuestionKind {
  const text = String(value ?? "").trimStart();
  if (text.startsWith(BLOCKING_OPEN_PREFIX)) return "blocking";
  if (text.startsWith(ACCEPTED_OPEN_PREFIX)) return "accepted";
  return "legacy";
}

export interface SplitOpenQuestions {
  blocking: string[];
  accepted: string[];
  legacy: string[];
}

export function splitOpenQuestions(brief: IntentBrief | null | undefined): SplitOpenQuestions {
  const out: SplitOpenQuestions = { blocking: [], accepted: [], legacy: [] };
  for (const item of brief?.open_questions ?? []) {
    out[openQuestionKind(item)].push(item);
  }
  return out;
}

/** Questions the human must still resolve before confirming the brief. */
export function blockingOpenQuestions(brief: IntentBrief | null | undefined): string[] {
  return splitOpenQuestions(brief).blocking;
}

/** Accepted/legacy questions that require the explicit acknowledgement checkbox. */
export function acceptableOpenQuestions(brief: IntentBrief | null | undefined): string[] {
  const split = splitOpenQuestions(brief);
  return [...split.accepted, ...split.legacy];
}
