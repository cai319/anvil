import type { IntentBrief } from "./api/client";

export const BLOCKING_OPEN_PREFIX = "[阻塞]";
export const ACCEPTED_OPEN_PREFIX = "[已接受]";

export type OpenQuestionKind = "blocking" | "accepted" | "legacy";

/** Classify one open-question string; blocking wins if both prefixes appear. */
export function openQuestionKind(value: string | null | undefined): OpenQuestionKind {
  let text = String(value ?? "").trimStart();
  const markers: OpenQuestionKind[] = [];
  while (true) {
    if (text.startsWith(BLOCKING_OPEN_PREFIX)) {
      markers.push("blocking");
      text = text.slice(BLOCKING_OPEN_PREFIX.length).trimStart();
    } else if (text.startsWith(ACCEPTED_OPEN_PREFIX)) {
      markers.push("accepted");
      text = text.slice(ACCEPTED_OPEN_PREFIX.length).trimStart();
    } else {
      break;
    }
  }
  if (markers.includes("blocking")) return "blocking";
  if (markers.includes("accepted")) return "accepted";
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

export interface DraftQuestionGate {
  /** Parsed draft is a JSON object; false means confirm must stay disabled. */
  valid: boolean;
  blocking: string[];
  acceptable: string[];
}

/**
 * Gate the confirm button from the textarea draft while the human is editing.
 * Deleting a `[阻塞]` entry must re-enable confirm without a save/refetch, and
 * malformed JSON must keep it disabled.
 */
export function draftQuestionGate(raw: string): DraftQuestionGate {
  try {
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { valid: false, blocking: [], acceptable: [] };
    }
    const brief = parsed as IntentBrief;
    return {
      valid: true,
      blocking: blockingOpenQuestions(brief),
      acceptable: acceptableOpenQuestions(brief),
    };
  } catch {
    return { valid: false, blocking: [], acceptable: [] };
  }
}
